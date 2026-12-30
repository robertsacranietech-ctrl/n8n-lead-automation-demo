# n8n lead automation demo: dedupe, AI call notes, human review

Messy leads come in, duplicates get merged, sales-call transcripts get written up by a small AI model running locally, and anything shaky goes to a person instead of the CRM. I built this in self-hosted n8n (Community Edition) with Ollama running qwen2.5-1.5b on the same machine. No paid API keys, no subscriptions.

Built by [Robert Sacranie Tech](https://sacranietech.com), Monkey Bay, Malawi.

![The workflow on the n8n canvas](screenshots/editor_canvas_workflow.png)

## What happened on the sample data

The sample is 25 deliberately messy leads (same email in different case, phones written three ways, some missing contact details) and 6 short sales-call transcripts. All names, companies, emails and phone numbers are made up.

| Check | Result |
|---|---|
| Leads in | 25 |
| Duplicates merged | 6, leaving 19 unique leads |
| Calls summarised | 6 |
| CRM-ready call notes | 5 |
| Sent to human review | 1 (C004, where the line dropped twice and the prospect said "We'll see. Let me think.") |
| Errors | 0 |
| Evaluation against 6 hand-written answers | 86.7% (26 of 30 checks) |
| Time per run | 36 to 46 seconds on local Ollama qwen2.5-1.5b |
| Rerun | Added 0 new records, updated the existing 19 leads, 5 notes and 1 review item |

I also broke the AI step on purpose by pointing it at a model name that doesn't exist. It retried, the error branch logged all 6 failures, and all 6 calls went to the review queue instead of being lost. That run is saved in [`outputs/error-branch-test/`](outputs/error-branch-test/).

![A webhook run that finished in 36.9 seconds](screenshots/execution_12.png)

## How it flows

![Flow diagram: leads and calls in, clean and dedupe, PII guard, local AI summary, review routing, evaluation, run report, plus the MCP tool](diagram.svg)

The Mermaid source for this diagram is in [diagram.md](diagram.md).

```mermaid
flowchart TD
    A1[Manual run button] --> B["Load leads and call transcripts, sample files, or data posted by a CRM or form"]
    A2["Webhook: CRM or form posts leads"] --> B
    B --> C["Clean and dedupe leads, lowercase emails, one phone format, merge duplicates, flag missing email or phone"]
    C --> D["PII guard, swap emails and phone numbers for placeholders, and log each redaction"]
    D --> E["AI: Basic LLM Chain, local model, Ollama qwen2.5-1.5b, retries up to 3 times"]
    M["Local model: Ollama"] -.-> E
    P["Structured Output Parser, checks the JSON against the schema, auto-fix asks the model to repair bad JSON"] -.-> E
    E -- "ok" --> F[Validate JSON and route]
    E -- "failed after retries" --> X["Error branch, log the failure"] --> F
    F --> G{"Confident, valid, clear next step, lead complete?"}
    G -- "yes" --> R["Ready: simulated CRM update, call notes file keyed by call id"]
    G -- "no" --> H["Needs review queue, a person checks it"]
    R --> V["Evaluation, score AI against 6 hand-written expected answers"]
    H --> V
    V --> S["Save outputs and run report, records in, duplicates merged, review, ready, errors, accuracy, time taken"]
    S --> W[Reply to webhook with the run report]

    T[Another AI agent] -- "MCP" --> T1["MCP Server Trigger, tool: summarise this call"] --> T2["Same PII guard, AI chain, parser and review rules"] --> T
```

The longer notes on why each piece is there are in [diagram.md](diagram.md), and [walkthrough.md](walkthrough.md) explains the build step by step, with the limits I found and five likely interview questions.

## MCP tool

A second workflow exposes the same summarising chain as an MCP tool, so another AI assistant can call it. The tool is listed as `Tool_summarise_this_call` and takes the transcript as `input`. Emails and phone numbers are redacted before the model sees the text. Saved request and response examples are in [`outputs/mcp_tool_call_C005.txt`](outputs/mcp_tool_call_C005.txt) and [`outputs/mcp_tools_list.txt`](outputs/mcp_tools_list.txt).

![MCP server workflow exposing the summarise tool](screenshots/mcp_server_workflow.png)

## Import it into your own n8n

1. Clone this repo:
   ```bash
   git clone https://github.com/robertsacranietech-ctrl/n8n-lead-automation-demo.git
   cd n8n-lead-automation-demo
   ```
2. In n8n, open the workflow menu and choose **Import from File**. Import these three files:
   - [`workflow.json`](workflow.json): the main lead intake, dedupe and call notes workflow
   - [`workflow-mcp-summarise-call.json`](workflow-mcp-summarise-call.json): the sub-workflow that summarises one call
   - [`workflow-mcp-server.json`](workflow-mcp-server.json): the MCP server that exposes the tool
3. Create an **Ollama** credential pointing at your Ollama server (for example `http://127.0.0.1:11434`) and select it on the "Local model: Ollama qwen2.5-1.5b" node in the main workflow and the sub-workflow. Pull the model first with `ollama pull qwen2.5:1.5b`, or pick another model on that node.
4. The Code nodes read and write files with Node's `fs`, so a self-hosted instance needs `NODE_FUNCTION_ALLOW_BUILTIN=fs` (the demo ran with `fs,path,crypto`). Set `DEMO_BASE` to the absolute path of the cloned folder, and make sure n8n may read and write there (`N8N_RESTRICT_FILE_ACCESS_TO` must include it if you set that). If you skip the files and POST your own `{"leads": [...], "calls": [...]}` to the webhook, the leads and calls come from the request, but the evaluation step still reads `sample-data/eval_labels.json`.
5. If the MCP server lost its link to the sub-workflow on import, open the "Tool: summarise_this_call" node and select "Summarise one call (sub-workflow for MCP tool)".
6. Publish the main workflow to make the webhook at `/webhook/lead-intake` live, and publish the MCP server and its sub-workflow to make the MCP tool live. Then click **Execute workflow**, or POST to the webhook:
   ```bash
   curl -X POST http://localhost:5678/webhook/lead-intake -H 'Content-Type: application/json' -d '{}'
   ```

On n8n Cloud the import works the same way, but Cloud can't reach an Ollama server on your own machine or read files from this repo. Use a model provider Cloud can reach, or run it self-hosted.

## Honest limits

- The small local model gave 0.9 or 1.0 confidence on every call, including the vague one. Confidence alone wouldn't have caught C004, so I added a check for hedge words like "not sure" and "we'll see".
- It often lists "budget" as missing even when the call mentioned a budget, so missing_info is recorded but doesn't route a call on its own.
- It sometimes invents a next step when none was agreed. The evaluation caught that on C004.
- Six labelled calls and keyword checks make a smoke test, not a benchmark.
- The "CRM update" is a JSON file standing in for HubSpot or ClickUp.

## Files

- `workflow.json`, `workflow-mcp-server.json`, `workflow-mcp-summarise-call.json`: the n8n workflow exports
- `sample-data/`: leads.csv (25 rows), calls.csv and calls.json (6 transcripts), eval_labels.json (hand-written expected answers)
- `outputs/`: real run results, run reports, the review queue, duplicate and redaction logs, MCP tool calls, and the forced-failure test
- `screenshots/`: the editor canvas, executed runs, and the MCP workflows
- `diagram.md`, `walkthrough.md`

## License

MIT. See [LICENSE](LICENSE).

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


The longer notes on why each piece is there are in [diagram.md](diagram.md), and [walkthrough.md](walkthrough.md) explains the build step by step, with the limits I found and five likely interview questions.

## MCP tool

A second workflow exposes the same summarising chain as an MCP tool, so another AI assistant can call it. The tool is listed as `Tool_summarise_this_call` and takes the transcript as `input`. Emails and phone numbers are redacted before the model sees the text. Saved request and response examples are in [`outputs/mcp_tool_call_C005.txt`](outputs/mcp_tool_call_C005.txt) and [`outputs/mcp_tools_list.txt`](outputs/mcp_tools_list.txt).

![MCP server workflow exposing the summarise tool](screenshots/mcp_server_workflow.png)

## Zoho CRM sync: live Leads, Notes and Tasks

A second step takes the pipeline output and writes it into Zoho CRM through the Zoho CRM v8 REST API. It reads the 5 CRM-ready call notes and the 1 call in the review queue, joins each call to its cleaned lead, and for each of the 6 calls it:

1. Refreshes the OAuth2 access token from a Zoho Self Client refresh token (`POST /oauth/v2/token`, `grant_type=refresh_token`).
2. Upserts the Lead by email, so a rerun updates the same lead instead of adding a copy.
3. Adds a Note on that lead with the call summary, action items, next step and a routing score. Emails and phone numbers are redacted again before anything is sent.
4. Creates a Task linked to the lead.

The governance gate decides the routing:

| Pipeline route | Lead status in Zoho | Task |
|---|---|---|
| Ready (5 calls) | Pre-Qualified | Normal priority, "Follow up" |
| Needs review (C004, prospect undecided) | Not Contacted | High priority, "Human review", due a day earlier |

The routing score is the model's confidence as a percentage, minus 40 when the gate flags the call. It is a plain rule for sorting the queue, not a Zoho score.

Live result, read back from Zoho CRM with `GET /crm/v8/Leads`, `GET /crm/v8/Notes` and `GET /crm/v8/Tasks`: 6 leads, 6 notes and 6 tasks from the demo, each note and task linked to its lead, and 0 notes with an email or phone number left in. A second run updated the same 18 records and added none. The scrubbed read-back is in [`samples/zoho_crm_verification.json`](samples/zoho_crm_verification.json).

To run it yourself:

```bash
cp .env.zoho.example .env.zoho   # fill in your Self Client values
python3 zoho_crm_sync.py --dry-run
python3 zoho_crm_sync.py --verify-out samples/zoho_crm_verification.json
```

The script uses only the Python standard library. [`workflows/zoho-crm-lead-sync.json`](workflows/zoho-crm-lead-sync.json) is the same sync as an n8n workflow with HTTP Request nodes: token refresh, lead upsert, the governance gate as an IF node, then the note and the task. It reads the credentials from the `ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET` and `ZOHO_REFRESH_TOKEN` environment variables of the n8n process, and needs `DEMO_BASE` and `NODE_FUNCTION_ALLOW_BUILTIN=fs` like the main workflow. The live run above was done with the Python script. Unlike the script, the workflow creates a new note and task on every run.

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
- The main workflow still saves its "CRM update" as JSON files. The Zoho CRM sync below reads those files and writes them into a real Zoho CRM.

## Files

- `workflow.json`, `workflow-mcp-server.json`, `workflow-mcp-summarise-call.json`: the n8n workflow exports
- `sample-data/`: leads.csv (25 rows), calls.csv and calls.json (6 transcripts), eval_labels.json (hand-written expected answers)
- `outputs/`: real run results, run reports, the review queue, duplicate and redaction logs, MCP tool calls, and the forced-failure test
- `zoho_crm_sync.py`, `.env.zoho.example`, `workflows/zoho-crm-lead-sync.json`: the Zoho CRM sync
- `samples/zoho_crm_verification.json`: scrubbed read-back of the live Zoho CRM records
- `screenshots/`: the editor canvas, executed runs, and the MCP workflows
- `diagram.md`, `walkthrough.md`

## License

MIT. See [LICENSE](LICENSE).

# Lead intake, dedupe and AI call notes: flow

```mermaid
flowchart TD
    A1[Manual run button] --> B["Load leads and call transcripts, sample files, or data posted by a CRM or form"]
    A2["Webhook: CRM or form posts leads"] --> B
    B --> C["Clean and dedupe leads, lowercase emails, one phone format, merge duplicates, flag missing email or phone"]
    C --> D["PII guard, swap emails and phone numbers for placeholders, and log each redaction"]
    D --> E["AI: Basic LLM Chain, local model on this machine, Ollama qwen2.5-1.5b, retries up to 3 times"]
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

Why each piece is there:

- **Clean and dedupe**: the same person arriving twice means two salespeople calling them, or two quotes going out.
- **PII guard**: contact details are stripped before any model sees the transcript, which matters if the model is ever swapped for a cloud one.
- **Structured Output Parser with auto-fix**: the next step only gets clean JSON, and a malformed answer gets one repair attempt instead of breaking the run.
- **Error branch and retries**: a model hiccup doesn't lose a lead. It lands in the review queue with the error logged.
- **Review routing**: unsure calls go to a person, so nobody acts on a guessed next step.
- **Evaluation**: gives an accuracy number against known answers, so you can tell if a prompt or model change made things better or worse.
- **Idempotent saves**: running twice updates the same records instead of doubling them.
- **MCP tool**: another AI assistant can ask "summarise this call" and get the same checked JSON.

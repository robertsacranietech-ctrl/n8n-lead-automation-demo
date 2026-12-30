# Lead clean-up and AI call notes, built in n8n

I built this as a small working demo of the ops automation agencies keep asking for: messy leads come in, duplicates get merged, call notes get written up by AI, and anything shaky goes to a person. It runs on my own machine with free self-hosted n8n and a small free AI model. No subscriptions, no paid API keys. All names, companies, emails and phone numbers in the sample data are made up.

## What happens, step by step

1. **Input.** A webhook stands in for a CRM or web form. With no data posted, it reads the sample files: 25 leads and 6 short sales-call transcripts. The leads are deliberately messy: the same email in different case or with stray spaces, the same phone written as "+265 999 234 567", "0999 234 567" and "265999234567", and some missing emails or phones.
2. **Clean and dedupe.** Emails are lowercased and trimmed, phones are put in one format, and records that share an email or phone are merged into one. Missing email or phone gets flagged. In the sample, 25 leads became 19, so 6 duplicates were merged, and 1 lead is missing a phone number.
3. **PII guard.** Emails and phone numbers in the transcripts are swapped for [EMAIL REDACTED] or [PHONE REDACTED] before the model sees them. 3 of the 6 calls had contact details removed, and each redaction is logged.
4. **AI summary.** n8n's Basic LLM Chain sends each transcript to a small model running locally (Ollama, qwen2.5-1.5b). A Structured Output Parser checks the answer against a fixed schema: summary, action items, next step, missing info, confidence 0 to 1. If the JSON is bad, auto-fix asks the model to repair it.
5. **Human review.** A call goes to the "needs review" queue if the JSON is invalid, confidence is under 0.7, there's no clear next step, the prospect sounded undecided, or the lead record is missing contact details. Everything else goes to "ready", a file standing in for a CRM update. The Zoho CRM sync then writes these calls into Zoho CRM.
6. **Reliability.** The AI step retries up to 3 times. If it still fails, an error branch logs it and the call goes to review. Saves are keyed by lead or call id, so a second run updates records instead of adding copies.
7. **Evaluation.** The AI output is scored against 6 hand-written expected answers, so the report shows accuracy as well as counts.
8. **Run report.** Records in, duplicates merged, sent to review, ready, errors, accuracy and time taken.

## Real results from the runs

| Run | Leads in | Duplicates merged | Calls | Review | Ready | Errors | Accuracy | Time |
|---|---|---|---|---|---|---|---|---|
| 1 (manual) | 25 | 6 | 6 | 1 | 5 | 0 | 86.7% (26/30 checks) | 43.4 s |
| 2 (manual, rerun) | 25 | 6 | 6 | 1 | 5 | 0 | 86.7% | 45.6 s |
| 3 (webhook) | 25 | 6 | 6 | 1 | 5 | 0 | 86.7% | 36.1 s |

After run 2 there were still 19 leads, 5 ready notes and 1 review item stored. Nothing doubled: run 2 added 0 new records and updated the existing ones. The one call sent to review was C004, where the line dropped twice and the prospect said "We'll see. Let me think."

I also broke the AI step on purpose by pointing it at a model name that doesn't exist. It retried, the error branch logged all 6 failures, and all 6 calls went to review instead of being lost.

## Why a business cares

- **Time.** Six calls were written up, checked and filed in about 40 seconds. Doing that by hand after a day of calls is an hour gone.
- **Errors avoided.** Duplicates get merged before anyone calls the same person twice, and incomplete leads are flagged instead of sitting unnoticed.
- **Safer AI.** The model doesn't get the last word. Bad JSON, low confidence and undecided prospects go to a person, and the accuracy score shows how much to trust it.

## Honest limits

- The small local model gave 0.9 or 1.0 confidence on every call, including the vague one. So confidence alone wouldn't have caught it, and I added a check for hedge words like "not sure" and "we'll see". A bigger model would likely judge confidence better.
- It often lists "budget" as missing even when the call mentioned a budget. That's why missing_info is recorded but not used on its own to route calls.
- It sometimes invents a next step ("Resend the details") when none was agreed. The evaluation caught that on C004.
- The scoring uses 6 labelled calls and keyword checks. It's a smoke test, not a benchmark.
- The main workflow saves its "CRM update" as JSON files. The separate Zoho CRM sync reads those files and writes real Leads, Notes and Tasks into Zoho CRM.

## How to run it

1. Import `workflow.json` into n8n (see the README for the Ollama credential and folder settings).
2. Open "Lead intake, dedupe and AI call notes (demo)" and click Execute, or POST to the `/webhook/lead-intake` webhook.
3. Results land in the `outputs/` folder.

## Five likely interview questions

**1. Why use a local model instead of OpenAI?**
For the demo it meant no cost and no data leaving the machine. The model sits behind n8n's model node, so swapping in OpenAI or another provider is a credential and node change, not a rebuild.

**2. How do you stop AI mistakes reaching the CRM?**
Three layers. The output must match a schema, low confidence or unclear calls go to a review queue, and I score the AI against hand-written answers. In testing the confidence score was useless on its own, so I added a rule that catches undecided prospects.

**3. How do you handle duplicates?**
I normalise first: lowercase and trim emails, put phones in one format. Then records sharing an email or phone are grouped and merged, filling gaps from the duplicates. In the sample, 25 leads became 19.

**4. What happens if the AI service goes down?**
The step retries 3 times. If it still fails, an error branch logs it and the call goes to review, so nothing is dropped. I tested this by pointing it at a model that doesn't exist.

**5. What would you do next for a real client?**
Connect the real CRM and call recorder, use a stronger model if the accuracy score justifies it, grow the labelled set, and agree with the team what "needs review" should mean for their sales process.

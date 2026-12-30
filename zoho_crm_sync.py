#!/usr/bin/env python3
"""
Zoho CRM sync for the n8n lead automation demo.

Reads the demo pipeline output (CRM-ready call notes, the human review queue and
the cleaned leads), then writes each of the 6 synthetic prospect calls into
Zoho CRM as a Lead, with a Note (PII-redacted call summary and routing score)
and a follow-up Task. The governance gate decides the routing:

  route "ready"         -> Lead_Status "Pre-Qualified", normal-priority follow-up task
  route "needs_review"  -> Lead_Status "Not Contacted", high-priority human review task

Auth: OAuth2 Self Client. The refresh token is exchanged for a short-lived
access token at POST {accounts}/oauth/v2/token (grant_type=refresh_token).

Credentials are read from environment variables, or from a local .env.zoho file
next to this script (or the path in ZOHO_ENV_FILE). Never commit that file.

Usage:
  python3 zoho_crm_sync.py              # sync, then verify by reading records back
  python3 zoho_crm_sync.py --dry-run    # build the payloads, call nothing
  python3 zoho_crm_sync.py --verify-out samples/zoho_crm_verification.json

Standard library only (Python 3.8+).
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO_TAG = "[n8n-demo]"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<![\w\[])\+?\d[\d\s().-]{7,}\d(?![\w\]])")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------- credentials
def load_env():
    env = {}
    path = os.environ.get("ZOHO_ENV_FILE") or os.path.join(HERE, ".env.zoho")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("ZOHO_CLIENT_ID", "ZOHO_CLIENT_SECRET", "ZOHO_REFRESH_TOKEN",
              "ZOHO_API_DOMAIN", "ZOHO_ACCOUNTS_DOMAIN"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    env.setdefault("ZOHO_API_DOMAIN", "https://www.zohoapis.com")
    env.setdefault("ZOHO_ACCOUNTS_DOMAIN", "https://accounts.zoho.com")
    missing = [k for k in ("ZOHO_CLIENT_ID", "ZOHO_CLIENT_SECRET", "ZOHO_REFRESH_TOKEN") if not env.get(k)]
    if missing:
        sys.exit("Missing Zoho credentials: " + ", ".join(missing))
    return env


def http(method, url, headers=None, body=None, form=None):
    data = None
    headers = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw) if raw.strip() else {}
        except ValueError:
            return e.code, {"raw": raw[:300]}


class Zoho:
    def __init__(self, env):
        self.env = env
        self.api = env["ZOHO_API_DOMAIN"].rstrip("/")
        self.token = None
        self.calls = []  # (method, path, status) log, no secrets

    def refresh(self):
        status, data = http("POST", self.env["ZOHO_ACCOUNTS_DOMAIN"].rstrip("/") + "/oauth/v2/token", form={
            "refresh_token": self.env["ZOHO_REFRESH_TOKEN"],
            "client_id": self.env["ZOHO_CLIENT_ID"],
            "client_secret": self.env["ZOHO_CLIENT_SECRET"],
            "grant_type": "refresh_token",
        })
        self.calls.append(("POST", "/oauth/v2/token", status))
        if status != 200 or "access_token" not in data:
            sys.exit("Token refresh failed: HTTP %s %s" % (status, data.get("error", "")))
        self.token = data["access_token"]
        if data.get("api_domain"):
            self.api = data["api_domain"].rstrip("/")
        return status

    def call(self, method, path, body=None, query=None):
        url = self.api + path + ("?" + urllib.parse.urlencode(query) if query else "")
        status, data = http(method, url, headers={"Authorization": "Zoho-oauthtoken " + self.token}, body=body)
        if status == 401:  # token expired mid-run: refresh once and retry
            self.refresh()
            status, data = http(method, url, headers={"Authorization": "Zoho-oauthtoken " + self.token}, body=body)
        self.calls.append((method, path.split("?")[0], status))
        return status, data


# ---------------------------------------------------------------- pipeline input
def redact(text):
    if not isinstance(text, str):
        return text
    text = EMAIL_RE.sub("[EMAIL REDACTED]", text)
    def _phone(m):
        v = m.group(0)
        if ISO_DATE_RE.match(v) or sum(ch.isdigit() for ch in v) < 9:
            return v  # a date, not a phone number
        return "[PHONE REDACTED]"
    return PHONE_RE.sub(_phone, text)


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def build_records(outputs_dir):
    ready = load_json(os.path.join(outputs_dir, "crm_ready_call_notes.json"))
    review = load_json(os.path.join(outputs_dir, "needs_review_queue.json"))
    leads = {l["lead_key"]: l for l in load_json(os.path.join(outputs_dir, "clean_leads_latest.json"))}
    calls = list(ready.values()) + list(review.values())
    calls.sort(key=lambda c: c["call_id"])
    records = []
    for c in calls:
        lead = leads.get(c["lead_key"], {})
        flagged = c.get("route") != "ready" or bool(c.get("review_reasons")) or c.get("ai_failed")
        # Transparent routing score: model confidence, minus a penalty when the
        # governance gate flagged the call for a person. Not a Zoho score.
        score = round(float(c.get("confidence") or 0) * 100) - (40 if flagged else 0)
        name = (lead.get("full_name") or c.get("lead_name") or "Unknown").strip()
        parts = name.split(" ", 1)
        first, last = (parts[0], parts[1]) if len(parts) == 2 else ("", parts[0])
        records.append({
            "call_id": c["call_id"],
            "flagged": flagged,
            "score": score,
            "lead": {
                "First_Name": first,
                "Last_Name": last,
                "Company": lead.get("company") or "Unknown (fictional)",
                "Email": lead.get("email") or c["lead_key"],
                "Phone": lead.get("phone") or "",
                "Lead_Source": ", ".join(lead.get("sources") or []) or "n8n demo",
                "Lead_Status": "Not Contacted" if flagged else "Pre-Qualified",
                "Description": "%s Synthetic demo lead %s from call %s. Governance route: %s." % (
                    DEMO_TAG, "+".join(lead.get("lead_ids") or []), c["call_id"],
                    "needs human review" if flagged else "ready for follow-up"),
            },
            "note": {
                "Note_Title": "%s Call %s summary (%s)" % (DEMO_TAG, c["call_id"], "needs human review" if flagged else "ready"),
                "Note_Content": note_text(c, flagged, score),
            },
            "task": {
                "Subject": "%s %s: call %s" % (DEMO_TAG, "Human review" if flagged else "Follow up", c["call_id"]),
                "Priority": "High" if flagged else "Normal",
                "Status": "Not Started",
                "Due_Date": (dt.date.fromisoformat(c["call_date"]) + dt.timedelta(days=2 if flagged else 3)).isoformat(),
                "Description": redact("Next step from call: %s. %s" % (
                    c.get("next_step") or "none recorded",
                    "A person must review this call before any outreach." if flagged
                    else "Qualified by the governance gate; carry out the agreed next step.")),
            },
        })
    return records


def note_text(c, flagged, score):
    lines = [
        "Call %s on %s" % (c["call_id"], c.get("call_date")),
        "Summary: " + (c.get("summary") or ""),
        "Action items: " + ("; ".join(c.get("action_items") or []) or "none"),
        "Next step: " + (c.get("next_step") or "none"),
        "Routing score: %d/100 (model confidence %.2f%s)" % (
            score, float(c.get("confidence") or 0), ", minus 40 because the governance gate flagged it" if flagged else ""),
        "Governance route: " + ("needs human review" if flagged else "ready for CRM follow-up"),
    ]
    if c.get("review_reasons"):
        lines.append("Review reasons: " + "; ".join(c["review_reasons"]))
    lines.append("PII redactions in transcript before the model saw it: %s" % c.get("pii_redactions", 0))
    lines.append("Written by the n8n lead automation demo. Synthetic data.")
    return redact("\n".join(lines))


# ---------------------------------------------------------------- Zoho writes
def find_lead(z, email):
    status, data = z.call("GET", "/crm/v8/Leads/search", query={"email": email, "fields": "id,Email,Lead_Status"})
    if status == 200 and data.get("data"):
        return data["data"][0]["id"]
    return None


def upsert_lead(z, rec):
    existing = find_lead(z, rec["lead"]["Email"])
    if existing:
        status, data = z.call("PUT", "/crm/v8/Leads/" + existing, body={"data": [rec["lead"]]})
        action = "updated"
        lead_id = existing
    else:
        status, data = z.call("POST", "/crm/v8/Leads", body={"data": [rec["lead"]], "trigger": []})
        action = "created"
        lead_id = None
    item = (data.get("data") or [{}])[0]
    if status not in (200, 201) or item.get("code") != "SUCCESS":
        raise RuntimeError("Lead write failed for %s: HTTP %s %s" % (rec["call_id"], status, json.dumps(item)[:300]))
    lead_id = lead_id or item["details"]["id"]
    return lead_id, action, status


def existing_children(z, lead_id, module, field):
    status, data = z.call("GET", "/crm/v8/Leads/%s/%s" % (lead_id, module), query={"fields": "id," + field})
    out = {}
    if status == 200:
        for d in data.get("data", []):
            out[d.get(field)] = d["id"]
    return out


def sync_note(z, lead_id, rec):
    have = existing_children(z, lead_id, "Notes", "Note_Title")
    title = rec["note"]["Note_Title"]
    if title in have:
        status, data = z.call("PUT", "/crm/v8/Notes/" + have[title], body={"data": [rec["note"]]})
        return have[title], "updated", status
    status, data = z.call("POST", "/crm/v8/Leads/%s/Notes" % lead_id, body={"data": [rec["note"]]})
    item = (data.get("data") or [{}])[0]
    if item.get("code") != "SUCCESS":
        raise RuntimeError("Note write failed for %s: HTTP %s %s" % (rec["call_id"], status, json.dumps(item)[:300]))
    return item["details"]["id"], "created", status


def sync_task(z, lead_id, rec):
    have = existing_children(z, lead_id, "Tasks", "Subject")
    subject = rec["task"]["Subject"]
    task = dict(rec["task"], What_Id={"id": lead_id}, **{"$se_module": "Leads"})
    if subject in have:
        status, data = z.call("PUT", "/crm/v8/Tasks/" + have[subject], body={"data": [task]})
        return have[subject], "updated", status
    status, data = z.call("POST", "/crm/v8/Tasks", body={"data": [task], "trigger": []})
    item = (data.get("data") or [{}])[0]
    if item.get("code") != "SUCCESS":
        raise RuntimeError("Task write failed for %s: HTTP %s %s" % (rec["call_id"], status, json.dumps(item)[:300]))
    return item["details"]["id"], "created", status


# ---------------------------------------------------------------- verification
def list_all(z, module, fields):
    rows, page = [], 1
    while True:
        status, data = z.call("GET", "/crm/v8/" + module, query={"fields": fields, "per_page": 200, "page": page})
        if status == 204:
            break
        if status != 200:
            raise RuntimeError("Read-back of %s failed: HTTP %s" % (module, status))
        rows.extend(data.get("data", []))
        if not data.get("info", {}).get("more_records"):
            break
        page += 1
    return status, rows


def verify(z, results):
    _, leads = list_all(z, "Leads", "id,First_Name,Last_Name,Email,Lead_Status,Description")
    _, notes = list_all(z, "Notes", "id,Note_Title,Note_Content,Parent_Id")
    _, tasks = list_all(z, "Tasks", "id,Subject,Status,Priority,What_Id,Due_Date")
    demo_leads = [l for l in leads if (l.get("Description") or "").startswith(DEMO_TAG)]
    demo_notes = [n for n in notes if (n.get("Note_Title") or "").startswith(DEMO_TAG)]
    demo_tasks = [t for t in tasks if (t.get("Subject") or "").startswith(DEMO_TAG)]
    lead_ids = {l["id"] for l in demo_leads}
    notes_linked = [n for n in demo_notes if (n.get("Parent_Id") or {}).get("id") in lead_ids]
    tasks_linked = [t for t in demo_tasks if (t.get("What_Id") or {}).get("id") in lead_ids]
    pii_hits = sum(1 for n in demo_notes for txt in [n.get("Note_Content") or ""]
                   if EMAIL_RE.search(txt) or redact(txt) != txt)
    by_id_lead = {l["id"]: l for l in demo_leads}
    per_call = []
    for r in results:
        lead = by_id_lead.get(r["lead_id"], {})
        note = next((n for n in demo_notes if n["id"] == r["note_id"]), {})
        task = next((t for t in demo_tasks if t["id"] == r["task_id"]), {})
        per_call.append({
            "call_id": r["call_id"],
            "governance_route": "needs_review" if r["flagged"] else "ready",
            "routing_score": r["score"],
            "lead_id": r["lead_id"],
            "lead_status_in_zoho": lead.get("Lead_Status"),
            "note_id": r["note_id"],
            "note_found_on_read_back": bool(note),
            "task_id": r["task_id"],
            "task_priority_in_zoho": task.get("Priority"),
            "task_linked_to_lead": (task.get("What_Id") or {}).get("id") == r["lead_id"],
            "write_http_status": {"lead": r["lead_status_http"], "note": r["note_status_http"], "task": r["task_status_http"]},
            "write_action": {"lead": r["lead_action"], "note": r["note_action"], "task": r["task_action"]},
        })
    statuses = {}
    for m, p, s in z.calls:
        statuses["%s %s" % (m, re.sub(r"/\d{10,}", "/{id}", p))] = s
    return {
        "verified_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "target": "Zoho CRM, REST API v8, OAuth2 Self Client refresh token grant",
        "source": "Demo pipeline output: outputs/crm_ready_call_notes.json (5 ready) + outputs/needs_review_queue.json (1 needs review), joined to outputs/clean_leads_latest.json",
        "demo_records_read_back": {
            "leads": len(demo_leads),
            "notes": len(demo_notes),
            "notes_linked_to_demo_leads": len(notes_linked),
            "tasks": len(demo_tasks),
            "tasks_linked_to_demo_leads": len(tasks_linked),
        },
        "all_records_in_org_including_zoho_sample_data": {"leads": len(leads), "notes": len(notes), "tasks": len(tasks)},
        "notes_with_email_or_phone_left_in": pii_hits,
        "last_http_status_per_endpoint": statuses,
        "per_call": per_call,
        "contains_secrets": False,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--outputs", default=os.path.join(HERE, "outputs"), help="folder with the pipeline output JSON files")
    ap.add_argument("--dry-run", action="store_true", help="print the payloads without calling Zoho")
    ap.add_argument("--verify-out", help="write the scrubbed verification summary to this JSON file")
    args = ap.parse_args()

    records = build_records(args.outputs)
    if args.dry_run:
        print(json.dumps(records, indent=2))
        return

    z = Zoho(load_env())
    z.refresh()
    results = []
    for rec in records:
        lead_id, la, ls = upsert_lead(z, rec)
        note_id, na, ns = sync_note(z, lead_id, rec)
        task_id, ta, ts = sync_task(z, lead_id, rec)
        results.append({
            "call_id": rec["call_id"], "flagged": rec["flagged"], "score": rec["score"],
            "lead_id": lead_id, "lead_action": la, "lead_status_http": ls,
            "note_id": note_id, "note_action": na, "note_status_http": ns,
            "task_id": task_id, "task_action": ta, "task_status_http": ts,
        })
        print("%s lead %s (%s), note %s (%s), task %s (%s)" % (rec["call_id"], lead_id, la, note_id, na, task_id, ta))

    summary = verify(z, results)
    print(json.dumps(summary["demo_records_read_back"]))
    if args.verify_out:
        with open(args.verify_out, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
            fh.write("\n")
        print("verification written to", args.verify_out)


if __name__ == "__main__":
    main()

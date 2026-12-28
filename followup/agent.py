"""The agent: read the report, check every quote, look up the record, and draft a task that a person approves."""
from __future__ import annotations

import base64
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from .extract import problems, read
from .llm import Usage
from .match import decide

MAX_READS = 3


class State(TypedDict, total=False):
    client: Any
    patient: str
    today: date
    report_id: str
    report: str
    exam: date
    items: list
    issues: list
    seen: list
    reads: int
    usage: Usage
    worklist: list


def fetch(s: State) -> dict:
    hit = s["client"].get("/fhir/DiagnosticReport", params={"patient": s["patient"]}).json()["entry"][-1]["resource"]
    return dict(report_id=hit["id"], report=base64.b64decode(hit["presentedForm"][0]["data"]).decode(),
                exam=date.fromisoformat(hit["effectiveDateTime"][:10]), reads=0, issues=[], items=[], seen=[])


def extract(s: State) -> dict:
    note = ""
    if s["issues"]:
        note = ("\n\nYour last answer was:\n" + str(s["items"]) + "\nChecks found:\n- " + "\n- ".join(s["issues"])
                + "\nRead the report again and answer with the full corrected JSON.")
    try:
        items = read(s["report"], s["usage"], note)
    except ValueError as e:
        return dict(issues=[str(e)], reads=s["reads"] + 1)
    found = problems(items, s["report"])
    # The addendum check is a request to look again. If the second reading keeps the item, it stands.
    found = [f for f in found if not ("addendum" in f and s["reads"])]
    return dict(items=items, issues=found, reads=s["reads"] + 1)


def lookup(s: State) -> dict:
    records = [e["resource"] for kind in ("Observation", "ImagingStudy", "Appointment", "ServiceRequest", "Task")
               for e in s["client"].get(f"/fhir/{kind}", params={"patient": s["patient"]}).json()["entry"]]
    out = []
    for i in s["items"]:
        try:
            r = decide(i, s["exam"], records, s["today"])
        except (KeyError, TypeError):
            continue
        r["evidence"] = [f"DiagnosticReport/{s['report_id']}"] + r["evidence"]
        out.append({**i, **r, "needs_review": bool(s["issues"])})
    return dict(worklist=out)


def draft(s: State) -> dict:
    """An overdue follow-up becomes a FHIR Task with status draft. Only approve() can move it on."""
    for n, w in enumerate(w for w in s["worklist"] if w["status"] == "overdue"):
        tid = f"{s['report_id']}-followup{n}"
        s["client"].put(f"/fhir/Task/{tid}", json={
            "resourceType": "Task", "id": tid, "status": "draft", "intent": "proposal", "for": {"reference": f"Patient/{s['patient']}"},
            "code": {"text": "Overdue follow-up imaging"}, "description": f"{w['modality']} {w['region']} was due {w['due']}: \"{w['quote']}\"",
            "focus": {"reference": f"DiagnosticReport/{s['report_id']}"}}).raise_for_status()
    return {}


def approve(client, task_id: str, person: str) -> dict:
    t = client.get(f"/fhir/Task/{task_id}").json()
    if t["status"] != "draft" or not person.strip():
        raise ValueError("only a named person can approve, and only a draft")
    t = {**t, "status": "requested", "intent": "order", "owner": {"display": person}}
    client.put(f"/fhir/Task/{task_id}", json=t).raise_for_status()
    return t


def build():
    g = StateGraph(State)
    for name, fn in dict(fetch=fetch, extract=extract, lookup=lookup, draft=draft).items():
        g.add_node(name, fn)
    g.set_entry_point("fetch")
    g.add_edge("fetch", "extract")
    g.add_conditional_edges("extract", lambda s: "extract" if s["issues"] and s["reads"] < MAX_READS else "lookup", ["extract", "lookup"])
    g.add_edge("lookup", "draft")
    g.add_edge("draft", END)
    return g.compile()


def run(client, patient: str, today: date) -> State:
    return build().invoke(dict(client=client, patient=patient, today=today, usage=Usage()))

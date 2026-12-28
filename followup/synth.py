"""Synthetic patients: a radiology report in free text and the FHIR records that show what happened next.

Every fact is drawn first, then a model writes the report from it. The drawn facts are the answer key.
No real patient data is used anywhere.
"""
from __future__ import annotations

import argparse
import base64
import json
import random
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from dateutil.relativedelta import relativedelta

from .llm import Usage, ask, last_json

TODAY = date(2026, 12, 1)
GRACE = timedelta(days=30)
# finding, region, usual modality, sizes in mm, intervals in months
FINDINGS = [("solid pulmonary nodule in the right upper lobe", "chest", "CT", (5, 9), (3, 6, 12)),
            ("ground-glass nodule in the left lower lobe", "chest", "CT", (6, 14), (6, 12)),
            ("indeterminate left adrenal nodule", "abdomen", "CT", (11, 28), (6, 12)),
            ("cystic lesion in the pancreatic tail", "abdomen", "MR", (8, 24), (6, 12)),
            ("complex right renal cyst", "abdomen", "MR", (12, 35), (6, 12)),
            ("hypodense thyroid nodule", "neck", "US", (11, 24), (3, 6)),
            ("infrarenal aortic aneurysm", "abdomen", "US", (31, 44), (6, 12)),
            ("left adnexal cyst", "pelvis", "US", (31, 60), (3, 6))]
# What makes real reports hard to read: scan and timing in different sentences, old recommendations quoted in the history, addenda that
# withdraw or change the plan, advice that depends on the patient, and two findings with different plans.
KINDS = ["plain", "plain", "split", "split", "range", "conditional", "none", "resolved", "addendum_cancel", "addendum_change", "two", "mixed"]
PHRASES = {3: ["3 months", "three months", "3 mo"], 6: ["6 months", "six months", "half a year"], 12: ["12 months", "one year", "1 yr"]}
EVENTS = ["nothing", "nothing", "nothing", "done", "done", "scheduled", "cancelled", "wrong_region", "wrong_modality", "declined"]
NAMES = {"CT": "CT", "MR": "MRI", "US": "ultrasound", "DX": "X-ray"}
STYLES = ["terse, telegraphic phrases", "full sentences", "long and formal, with several normal organs described first",
          "conversational dictation with the recommendation in the middle of the findings, not in the impression",
          "uses abbreviations such as f/u, mo, w/o, RUL, yr"]


def _status(rec, event, exam, smoker) -> tuple[str, date | None]:
    if rec["needs_smoker"] and not smoker:
        return "not_needed", None
    due = exam + relativedelta(months=rec["months"])
    if event == "done":
        return "done", due
    if event == "scheduled":
        return "scheduled", due
    if event == "declined":
        return "declined", due
    return ("overdue" if due + GRACE < TODAY else "not_due"), due


def draw(i: int, rng: random.Random) -> dict:
    kind, smoker = rng.choice(KINDS), rng.random() < 0.5
    exam = TODAY - timedelta(days=rng.randint(60, 720))
    picks = rng.sample(FINDINGS, 2 if kind in ("two", "mixed") else 1)
    if len(picks) == 2 and picks[0][1] == picks[1][1]:  # two regions, so one follow-up scan cannot settle both
        picks[1] = next(f for f in FINDINGS if f[1] != picks[0][1])
    recs, res, lines = [], [], []
    pid = f"p{i:04d}"
    for n, (name, region, mod, size, months) in enumerate(picks):
        m, mm = rng.choice(months), rng.randint(*size)
        ask_for = f"follow-up {NAMES[mod]} of the {region} in {rng.choice(PHRASES[m])}"
        plan = "none" if kind == "mixed" and n == 1 else "plain" if kind == "mixed" else kind
        text = {"plain": ask_for, "two": ask_for,
                "split": f"{ask_for}, but the report must name the scan type in one sentence and the timing in a different, later sentence", "range": f"follow-up {NAMES[mod]} of the {region} in {m} to {m + 3} months",
                "conditional": f"if the patient smokes or has smoked, {ask_for}; if not, no follow-up is needed",
                "none": "no follow-up imaging is needed because it looks benign",
                "resolved": f"the HISTORY section must say that an earlier report asked for a {ask_for}; today's exam IS that follow-up, the "
                            "finding is stable, nothing more is needed",
                "addendum_cancel": f"the main report recommends a {ask_for}; a later ADDENDUM at the end says an outside comparison shows two years "
                                   "of stability, so no follow-up is needed",
                "addendum_change": f"the main report recommends a {ask_for}; a later ADDENDUM at the end corrects this to {m + 3} months"}[plan]
        lines.append(f"Finding: {mm} mm {name}. Recommendation: {text}.")
        if plan in ("none", "resolved", "addendum_cancel"):
            event, rec = rng.choice(["nothing", "nothing", "wrong_region"]), None
        else:
            months_true = m + 3 if plan in ("range", "addendum_change") else m
            rec, event = dict(region=region, modality=mod, months=months_true, needs_smoker=plan == "conditional"), rng.choice(EVENTS)
            status, due = _status(rec, event, exam, smoker)
            if due and (event == "scheduled" and due < TODAY - timedelta(days=200) or event == "done" and due > TODAY):
                event = "nothing"
                status, due = _status(rec, event, exam, smoker)
            recs.append(dict(rec, status=status, due=due and due.isoformat()))
        res += _events(pid, n, event, region, mod, exam, rec, rng)
    origin = picks[0][2] if kind == "resolved" else "CT" if any(f[1] != "neck" for f in picks) else "US"
    return dict(id=pid, kind=kind, smoker=smoker, exam=exam.isoformat(), facts=lines, truth=recs, resources=res, exam_modality=origin,
                exam_region=picks[0][1] if len(picks) == 1 else "chest, abdomen, neck and pelvis", style=rng.choice(STYLES))


def _events(pid, n, event, region, mod, exam, rec, rng) -> list[dict]:
    ref = {"reference": f"Patient/{pid}"}
    code = lambda m, r: {"text": f"{NAMES[m]} {r}".upper()}
    due = exam + relativedelta(months=rec["months"] if rec else 6)

    def study(m, r, d, k):
        return {"resourceType": "ImagingStudy", "id": f"{pid}-img{n}{k}", "status": "available", "subject": ref, "started": f"{d}T10:00:00Z",
                "modality": [{"system": "http://dicom.nema.org/resources/ontology/DCM", "code": m}], "procedureCode": [code(m, r)]}

    def order(status, d):
        return {"resourceType": "ServiceRequest", "id": f"{pid}-req{n}", "status": status, "intent": "order", "subject": ref,
                "code": code(mod, region), "authoredOn": d.isoformat()}
    near = min(due + timedelta(days=rng.randint(-20, 20)), TODAY - timedelta(days=1))
    if event == "done":
        return [order("completed", exam + timedelta(days=10)), study(mod, region, near, "a")]
    if event == "scheduled":
        when = TODAY + timedelta(days=rng.randint(5, 45))
        return [order("active", exam + timedelta(days=10)),
                {"resourceType": "Appointment", "id": f"{pid}-apt{n}", "status": "booked", "serviceType": [code(mod, region)],
                 "start": f"{when}T09:00:00Z", "end": f"{when}T09:30:00Z", "participant": [{"actor": ref, "status": "accepted"}]}]
    if event == "cancelled":
        return [order("revoked", exam + timedelta(days=10))]
    if event == "wrong_region":
        return [study(mod, "head" if region != "neck" else "abdomen", near, "b")]
    if event == "wrong_modality":
        return [study("DX" if region == "chest" else "CT" if mod == "US" else "US", region, near, "c")]
    if event == "declined":
        return [order("revoked", exam + timedelta(days=10)),
                {"resourceType": "Task", "id": f"{pid}-task{n}", "status": "rejected", "intent": "order", "for": ref, "code": code(mod, region),
                 "statusReason": {"text": "Patient declined after discussion"}, "authoredOn": due.isoformat()}]
    return []


WRITER = """You write realistic radiology reports for software testing. Use exactly the facts given and keep every recommendation's
meaning, scan type, body region and timing. Do not add other findings that need follow-up, other recommendations or patient names.
If a fact says the main report recommends one thing and an ADDENDUM changes or withdraws it, the main report must state the ORIGINAL
recommendation as if nothing were wrong, and the report must then end with a separate paragraph that starts with "ADDENDUM" and makes the
change. Mention some normal organs. Output only the report text, with no markdown and no comments."""


CHECKER = """You check a synthetic radiology report against the facts it was written from. Answer only JSON:
{"items": [], "ok": true or false, "why": "..."}. ok is false if any recommendation in the facts is missing, has another scan type, body
region or timing, if the report adds a recommendation that the facts do not have, or if the facts mention an ADDENDUM and the report does
not have a main recommendation followed by a separate addendum at the end."""


def write_report(c: dict) -> str:
    """Write, then have a stronger model check the text against the answer key, so a bad report cannot make a wrong label."""
    for _ in range(5):
        text = _draft(c)
        try:
            ok = last_json(ask(CHECKER, "Facts:\n- " + "\n- ".join(c["facts"]) + f"\n\nReport:\n{text}", Usage(), model="claude-sonnet-5-6"))["ok"]
        except ValueError:
            continue
        if ok:
            return text
        c["rewrites"] = c.get("rewrites", 0) + 1
    return ""  # left out of the set and counted


def _draft(c: dict) -> str:
    prompt = (f"Exam: {NAMES[c['exam_modality']]} of the {c['exam_region']}. Exam date: {c['exam']}.\nFacts:\n- " + "\n- ".join(c["facts"])
              + f"\nWriting style: {c['style']}.\nVary the wording of the recommendation; do not copy the fact sentence.")
    return ask(WRITER, prompt, Usage()).strip()


def bundle(c: dict) -> list[dict]:
    """The patient's FHIR R4 resources."""
    pid, ref = c["id"], {"reference": f"Patient/{c['id']}"}
    return [{"resourceType": "Patient", "id": pid, "gender": "unknown"},
            {"resourceType": "Observation", "id": f"{pid}-smoke", "status": "final", "subject": ref,
             "code": {"coding": [{"system": "http://loinc.org", "code": "72166-2", "display": "Tobacco smoking status"}]},
             "valueCodeableConcept": {"text": "Former smoker" if c["smoker"] else "Never smoker"}},
            {"resourceType": "DiagnosticReport", "id": f"{pid}-report", "status": "final", "subject": ref,
             "code": {"text": f"{NAMES[c['exam_modality']]} {c['exam_region']}".upper()}, "effectiveDateTime": c["exam"],
             "presentedForm": [{"contentType": "text/plain", "data": base64.b64encode(c["report"].encode()).decode()}]}] + c["resources"]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=200)
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--out", default="results/test_cases.jsonl")
    a = p.parse_args()
    rng = random.Random(a.seed)
    cases = [draw(i, rng) for i in range(a.n)]
    with ThreadPoolExecutor(12) as ex:
        for c, t in zip(cases, ex.map(write_report, cases)):
            c["report"] = t
    kept = [c for c in cases if c["report"]]
    Path(a.out).parent.mkdir(exist_ok=True)
    Path(a.out).write_text("".join(json.dumps(c) + "\n" for c in kept))
    print(len(kept), "cases,", len(cases) - len(kept), "left out,", sum(c.get("rewrites", 0) for c in cases), "rewrites")


if __name__ == "__main__":
    main()

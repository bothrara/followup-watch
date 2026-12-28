"""Score each method against the answer key.

patterns  regular expressions, then the same record lookup
one call  one model call sees the report, all records and today's date, and answers with the status itself
reader    one model call reads the report, code decides the status
agent     the reader plus quote checks and a second reading when a check fails
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from .agent import run
from .extract import by_patterns, read
from .llm import Usage, ask, last_json
from .match import decide
from .store import Store, app_for
from .synth import TODAY, bundle

ONE_CALL = """You find overdue follow-up imaging. You get a radiology report, the patient's FHIR records and today's date.
List every follow-up scan that is still recommended after reading the whole report, including any addendum, and give its status:
- not_needed: it applies only to people who smoke or have smoked, and the patient never smoked
- done: a scan of the same type and body region was performed near the due time
- scheduled: a future appointment is booked for it
- declined: a rejected task shows that the patient declined
- not_due: none of these, and today is at most 30 days after the due date (exam date plus the interval; for a range use the later end)
- overdue: none of these, and today is more than 30 days after the due date
Leave out findings that need no follow-up. A cancelled order is not a scan. Answer with JSON only:
{"items": [{"region": "chest|abdomen|neck|pelvis", "modality": "CT|MR|US", "months": 6, "status": "..."}]}"""


def answer(method: str, c: dict) -> tuple[list[dict], Usage]:
    u, res = Usage(), bundle(c)
    records, exam = [r for r in res if r["resourceType"] != "DiagnosticReport"], date.fromisoformat(c["exam"])
    try:
        if method == "patterns":
            return [{**i, **decide(i, exam, records, TODAY)} for i in by_patterns(c["report"])], u
        if method == "one call":
            p = f"Today: {TODAY}\nExam date: {exam}\nReport:\n{c['report']}\n\nRecords:\n{json.dumps(records)}"
            return last_json(ask(ONE_CALL, p, u))["items"], u
        if method == "reader":
            return [{**i, **decide(i, exam, records, TODAY)} for i in read(c["report"], u)], u
        store = Store()
        for r in res:
            store.put(r)
        out = run(TestClient(app_for(store)), c["id"], TODAY)
        return out["worklist"], out["usage"]
    except (ValueError, KeyError, TypeError) as e:
        return [dict(region="error", modality=str(e)[:80], months=0, status="error")], u


def score(cases: list[dict], answers: list[list[dict]]) -> dict:
    t, by = Counter(), {}
    for c, got in zip(cases, answers):
        key = lambda r: (r.get("region"), r.get("modality"))
        true, mine = {key(r): r["status"] for r in c["truth"]}, {key(r): r.get("status") for r in got}
        od_t, od_m = {k for k, v in true.items() if v == "overdue"}, {k for k, v in mine.items() if v == "overdue"}
        t["tp"] += len(od_t & od_m)
        t["missed"] += len(od_t - od_m)
        t["false"] += len(od_m - od_t)
        # "Not needed" and "not listed" lead to the same action, so they count as the same answer.
        clean = lambda d: {k: v for k, v in d.items() if v != "not_needed"}
        right = clean(true) == clean(mine)
        t["right"] += right
        by.setdefault(c["kind"], Counter()).update(right=right, n=1)
    return dict(cases=len(cases), patients_right=t["right"], overdue_true=t["tp"] + t["missed"], found=t["tp"], missed=t["missed"], false_alarms=t["false"],
                recall=round(t["tp"] / max(1, t["tp"] + t["missed"]), 3), precision=round(t["tp"] / max(1, t["tp"] + t["false"]), 3),
                by_kind={k: f"{v['right']}/{v['n']}" for k, v in sorted(by.items())})


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", default="results/test_cases.jsonl")
    p.add_argument("--methods", nargs="*", default=["patterns", "one call", "reader", "agent"])
    p.add_argument("--out", default="results/scores.json")
    p.add_argument("--workers", type=int, default=12)
    a = p.parse_args()
    cases = [json.loads(line) for line in Path(a.cases).open()]
    out = json.loads(Path(a.out).read_text()) if Path(a.out).exists() else {}
    for m in a.methods:
        with ThreadPoolExecutor(a.workers) as ex:
            got = list(ex.map(lambda c: answer(m, c), cases))
        s = score(cases, [g[0] for g in got])
        s["calls_per_patient"] = round(sum(g[1].get("calls", 0) for g in got) / len(cases), 2)
        out[m] = s
        Path(a.out).write_text(json.dumps(out, indent=1))
        Path(a.out).with_name(Path(a.out).stem + f"_{m.replace(' ', '_')}.jsonl").write_text(
            "".join(json.dumps(dict(id=c["id"], kind=c["kind"], truth=c["truth"], got=g[0])) + "\n" for c, g in zip(cases, got)))
        print(m, s, flush=True)


if __name__ == "__main__":
    main()

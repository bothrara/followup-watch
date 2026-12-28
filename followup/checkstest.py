"""How good are the checks? Take correct readings, damage them in ways a model could, and count how many the checks catch."""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from .extract import problems


def damage(i: dict, report: str, kind: str, rng: random.Random) -> dict:
    if kind == "wrong interval":
        return {**i, "months": rng.choice([m for m in (3, 6, 9, 12, 15, 18, 24) if m != i["months"]])}
    if kind == "wrong scan type":
        return {**i, "modality": rng.choice([m for m in ("CT", "MR", "US") if m != i["modality"]])}
    if kind == "invented quote":
        return {**i, "quote": f"Recommend follow-up {i['modality']} of the {i['region']} in {i['months']} months to confirm stability."}
    others = [s for s in report.replace("\n", ". ").split(". ") if len(s) > 25 and s not in i["quote"] and i["quote"] not in s]
    return {**i, "quote": rng.choice(others)}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", default="results/test_cases.jsonl")
    p.add_argument("--answers", default="results/scores_reader.jsonl")
    p.add_argument("--out", default="results/checks.json")
    a = p.parse_args()
    reports = {c["id"]: c["report"] for c in map(json.loads, Path(a.cases).open())}
    rng, out = random.Random(1), {"false alarms on correct readings": [0, 0]}
    for r in map(json.loads, Path(a.answers).open()):
        text, plan = reports[r["id"]], {(t["region"], t["modality"], t["months"]) for t in r["truth"]}
        for i in r["got"]:
            if (i["region"], i["modality"], i["months"]) not in plan:
                continue
            tally = lambda k, x: out.setdefault(k, [0, 0]).__setitem__(slice(None), [out[k][0] + bool(problems([x], text)), out[k][1] + 1])
            tally("false alarms on correct readings", i)
            for kind in ("wrong interval", "wrong scan type", "invented quote", "quote from another sentence"):
                out.setdefault(kind, [0, 0])
                tally(kind, damage(i, text, kind, rng))
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(out)


if __name__ == "__main__":
    main()

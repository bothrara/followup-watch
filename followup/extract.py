"""Three ways to read follow-up recommendations out of a report: patterns, one model call, and a checked agent."""
from __future__ import annotations

import re

from .llm import Usage, ask, last_json

REGIONS = ["chest", "abdomen", "neck", "pelvis"]
WORDS = {"CT": r"\bCT\b|computed tomograph", "MR": r"\bMRI?\b|magnetic resonance", "US": r"\bUS\b|ultraso|sonogra"}
NUMBERS = dict(one=1, two=2, three=3, six=6, nine=9, twelve=12, fifteen=15, eighteen=18)
AREA = {"chest": r"chest|thora|lung|pulmon", "abdomen": r"abdom|adrenal|pancrea|renal|kidney|aort", "neck": r"neck|thyroid", "pelvis": r"pelvi|adnex|ovar"}
TIME = re.compile(r"(\d+|one|two|three|six|nine|twelve|fifteen|eighteen)\s*(?:-|to|–)?\s*(\d+|nine|fifteen)?\s*-?\s*(months?|mos?\b|years?|yrs?\b)", re.I)


def months_in(text: str) -> list[int]:
    """Every interval named in the text, in months. For a range, the later end."""
    out = [6] if re.search(r"half a year", text, re.I) else [12] if re.search(r"annual|yearly|in a year", text, re.I) else []
    for a, b, unit in TIME.findall(text):
        n = (b or a).lower()
        n = NUMBERS.get(n) or int(n)
        out.append(n * 12 if unit.lower().startswith("y") else n)
    return out


def by_patterns(report: str) -> list[dict]:
    """Baseline: a sentence that asks for a scan at a time is a recommendation unless it is negated."""
    out = {}
    for s in re.split(r"(?<=[.;])\s+|\n", report):
        if not re.search(r"recommend|follow|f/u|repeat|surveil|should|suggest|advis|obtain", s, re.I) or re.search(r"\bno\b|not |without", s, re.I):
            continue
        mod = next((m for m, p in WORDS.items() if re.search(p, s, 0 if m != "US" else re.I)), None)
        region, months = next((r for r, p in AREA.items() if re.search(p, s, re.I)), None), months_in(s)
        if mod and region and months:
            out[(region, mod)] = dict(region=region, modality=mod, months=months[-1], needs_smoker=bool(re.search("smok|tobacco", s, re.I)), quote=s)
    return list(out.values())


READER = """You read radiology reports and list the follow-up imaging that is STILL recommended after reading the whole report.
Rules:
- An addendum replaces what it corrects. If it withdraws a recommendation, do not list it.
- Leave out findings that need no follow-up, and follow-up that this exam already completed.
- If a recommendation applies only to people who smoke or have smoked, list it with needs_smoker true.
- For a range such as 6 to 9 months, give the later end. Convert years to months.
- quote must be copied exactly from the report, one passage that states the scan and the timing you rely on. If an addendum changed it,
  quote the addendum.
Answer with JSON only:
{"items": [{"finding": "...", "region": "chest|abdomen|neck|pelvis", "modality": "CT|MR|US", "months": 6, "needs_smoker": false, "quote": "..."}]}"""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def problems(items: list[dict], report: str) -> list[str]:
    """Checks that need no model: is the quote real, and does it say what the item says?"""
    out, text = [], _norm(report)
    for n, i in enumerate(items, 1):
        q = str(i.get("quote", ""))
        if i.get("region") not in REGIONS or i.get("modality") not in WORDS or not isinstance(i.get("months"), int):
            out.append(f"item {n}: region, modality or months is missing or not one of the allowed values")
        elif len(q) < 12 or _norm(q) not in text:
            out.append(f"item {n}: the quote is not in the report word for word")
        else:
            if i["months"] not in months_in(q):
                out.append(f"item {n}: the quote does not say {i['months']} months (it says {months_in(q) or 'no interval'})")
            if not re.search(WORDS[i["modality"]], q, re.I):
                out.append(f"item {n}: the quote does not name the scan type {i['modality']}")
    withdrawn = re.search(r"addend", report, re.I)
    if withdrawn and items:
        tail = _norm(report[[m.start() for m in re.finditer(r"addend", report, re.I)][-1]:])
        for n, i in enumerate(items, 1):
            if _norm(str(i.get("quote", ""))) not in tail:
                out.append(f"item {n}: the report has an addendum and the quote comes from before it; read the addendum again and "
                           "keep this item only if the addendum leaves it unchanged")
    return out


def read(report: str, usage: Usage, feedback: str = "") -> list[dict]:
    return last_json(ask(READER, f"Report:\n{report}{feedback}", usage))["items"]

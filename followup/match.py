"""Decide what happened to each recommendation, from the FHIR records only. No model is used here."""
from __future__ import annotations

import re
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from .extract import AREA, WORDS

GRACE = timedelta(days=30)
EARLY = 0.5  # a scan before half the interval is not the follow-up


def _is(text: str, item: dict) -> bool:
    return bool(re.search(WORDS[item["modality"]], text, re.I) and re.search(AREA[item["region"]], text, re.I))


def _text(r: dict) -> str:
    codes = r.get("procedureCode") or r.get("serviceType") or [r.get("code", {})]
    return " ".join(c.get("text", "") for c in codes)


def decide(item: dict, exam: date, records: list[dict], today: date) -> dict:
    """Return status, due date and the ids of the records that prove it."""
    of = lambda kind: [r for r in records if r["resourceType"] == kind]
    ids = lambda rs: [f"{r['resourceType']}/{r['id']}" for r in rs]
    due = exam + relativedelta(months=item["months"])
    if item["needs_smoker"]:
        smoke = [r for r in of("Observation") if any(c["code"] == "72166-2" for c in r["code"]["coding"])]
        if smoke and "never" in smoke[-1]["valueCodeableConcept"]["text"].lower():
            return dict(status="not_needed", due=None, evidence=ids(smoke))
    first = exam + (due - exam) * EARLY
    scans = [r for r in of("ImagingStudy") if _is(_text(r), item) and first <= date.fromisoformat(r["started"][:10]) <= today]
    if scans:
        return dict(status="done", due=due.isoformat(), evidence=ids(scans))
    booked = [r for r in of("Appointment") if r["status"] in ("booked", "pending") and _is(_text(r), item) and date.fromisoformat(r["start"][:10]) >= today]
    if booked:
        return dict(status="scheduled", due=due.isoformat(), evidence=ids(booked))
    refused = [r for r in of("Task") if r["status"] == "rejected" and _is(_text(r), item)]
    if refused:
        return dict(status="declined", due=due.isoformat(), evidence=ids(refused))
    lost = [r for r in of("ServiceRequest") if r["status"] in ("revoked", "active") and _is(_text(r), item)]
    return dict(status="overdue" if due + GRACE < today else "not_due", due=due.isoformat(), evidence=ids(lost))

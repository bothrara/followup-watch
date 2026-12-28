"""A small FHIR R4 server: read, search by patient, and create tasks. Every resource is validated on the way in."""
from __future__ import annotations

from importlib import import_module

from fastapi import FastAPI, HTTPException, Request
from fhir.resources.R4B.bundle import Bundle
from pydantic import ValidationError

TYPES = ["Patient", "Observation", "DiagnosticReport", "ImagingStudy", "ServiceRequest", "Appointment", "Task"]
MODELS = {t: getattr(import_module(f"fhir.resources.R4B.{t.lower()}"), t) for t in TYPES}


def patient_of(r: dict) -> str:
    if r["resourceType"] == "Patient":
        return r["id"]
    ref = r.get("subject") or r.get("for") or next(p["actor"] for p in r["participant"] if "actor" in p)
    return ref["reference"].split("/")[-1]


class Store:
    def __init__(self):
        self.data: dict[str, dict[str, dict]] = {t: {} for t in TYPES}

    def put(self, r: dict) -> dict:
        MODELS[r["resourceType"]].model_validate(r)
        self.data[r["resourceType"]][r["id"]] = r
        return r

    def search(self, kind: str, patient: str | None = None, status: str | None = None) -> list[dict]:
        return [r for r in self.data[kind].values()
                if (patient is None or patient_of(r) == patient) and (status is None or r.get("status") == status)]


def app_for(store: Store) -> FastAPI:
    app = FastAPI(title="followup-watch FHIR store")

    def known(kind):
        if kind not in TYPES:
            raise HTTPException(404, f"{kind} is not supported")

    @app.get("/fhir/{kind}")
    def search(kind: str, patient: str | None = None, status: str | None = None):
        known(kind)
        hits = store.search(kind, patient.split("/")[-1] if patient else None, status)
        out = dict(resourceType="Bundle", type="searchset", total=len(hits), entry=[{"resource": r} for r in hits])
        Bundle.model_validate(out)
        return out

    @app.get("/fhir/{kind}/{rid}")
    def read(kind: str, rid: str):
        known(kind)
        if rid not in store.data[kind]:
            raise HTTPException(404, "not found")
        return store.data[kind][rid]

    @app.put("/fhir/{kind}/{rid}")
    async def write(kind: str, rid: str, request: Request):
        known(kind)
        r = await request.json()
        if r.get("resourceType") != kind or r.get("id") != rid:
            raise HTTPException(400, "resource type and id must match the address")
        try:
            return store.put(r)
        except ValidationError as e:
            raise HTTPException(422, f"not a valid {kind}: {e.error_count()} problems") from e
    return app

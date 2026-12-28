"""No model is called here: the reader is replaced, everything around it is real."""
import random
from datetime import date

import pytest
from fastapi.testclient import TestClient

from followup import agent
from followup.extract import by_patterns, months_in, problems
from followup.match import decide
from followup.store import Store, app_for
from followup.synth import TODAY, bundle, draw

REPORT = ("FINDINGS: 6 mm nodule in the right upper lobe. Liver is normal.\n"
          "RECOMMENDATION: Follow-up CT of the chest in 6 months.")
GOOD = dict(region="chest", modality="CT", months=6, needs_smoker=False, quote="Follow-up CT of the chest in 6 months.")


@pytest.mark.parametrize("text,want", [("in 6 months", [6]), ("in 6 to 9 months", [9]), ("one year", [12]), ("12-15 mo", [15]),
                                       ("half a year", [6]), ("2 yrs", [24]), ("6 mm nodule", [])])
def test_months(text, want):
    assert months_in(text) == want


def test_good_reading_passes():
    assert problems([GOOD], REPORT) == []


@pytest.mark.parametrize("change,word", [({"months": 12}, "does not say 12"), ({"modality": "MR"}, "scan type"),
                                         ({"quote": "Repeat CT of the chest in 6 months."}, "word for word"), ({"region": "leg"}, "allowed")])
def test_bad_readings_are_caught(change, word):
    assert word in problems([{**GOOD, **change}], REPORT)[0]


def test_quote_from_before_an_addendum_is_questioned():
    assert "addendum" in problems([GOOD], REPORT + "\nADDENDUM: Stable for two years. No follow-up is needed.")[0]


def test_status_matches_the_answer_key_for_300_random_patients():
    rng = random.Random(99)
    for i in range(300):
        c = draw(i, rng)
        c["report"] = "x"
        records = [r for r in bundle(c) if r["resourceType"] != "DiagnosticReport"]
        for t in c["truth"]:
            got = decide(t, date.fromisoformat(c["exam"]), records, TODAY)
            assert (got["status"], got["due"]) == (t["status"], t["due"]), (c["id"], c["resources"])


def patient(**over):
    store = Store()
    c = dict(id="p1", smoker=False, exam="2026-01-10", exam_modality="CT", exam_region="chest", report=REPORT, resources=[], **over)
    for r in bundle(c):
        store.put(r)
    return TestClient(app_for(store))


def test_agent_reads_again_after_a_failed_check_and_drafts_a_task(monkeypatch):
    answers, notes = [[{**GOOD, "months": 12}], [GOOD]], []
    monkeypatch.setattr(agent, "read", lambda report, usage, note: notes.append(note) or answers.pop(0))
    client = patient()
    out = agent.run(client, "p1", TODAY)
    assert "does not say 12 months" in notes[1]
    assert [w["status"] for w in out["worklist"]] == ["overdue"] and not out["worklist"][0]["needs_review"]
    assert out["worklist"][0]["evidence"] == ["DiagnosticReport/p1-report"]
    task = client.get("/fhir/Task/p1-report-followup0").json()
    assert task["status"] == "draft"
    with pytest.raises(ValueError):
        agent.approve(client, task["id"], " ")
    assert agent.approve(client, task["id"], "R. Reviewer")["status"] == "requested"
    with pytest.raises(ValueError):
        agent.approve(client, task["id"], "R. Reviewer")


def test_agent_flags_what_it_cannot_prove(monkeypatch):
    monkeypatch.setattr(agent, "read", lambda *a: [{**GOOD, "months": 12}])
    out = agent.run(patient(), "p1", TODAY)
    assert out["reads"] == agent.MAX_READS and all(w["needs_review"] for w in out["worklist"])


def test_store_rejects_invalid_fhir():
    client = patient()
    assert client.put("/fhir/Task/t", json={"resourceType": "Task", "id": "t", "status": "nonsense" * 9, "intent": 5}).status_code == 422
    assert client.put("/fhir/Task/t", json={"resourceType": "Task", "id": "other"}).status_code == 400
    assert client.get("/fhir/Nothing").status_code == 404
    assert client.get("/fhir/ImagingStudy", params={"patient": "p1"}).json()["total"] == 0


def test_patterns_miss_a_split_recommendation():
    assert by_patterns(REPORT)[0]["months"] == 6
    assert by_patterns("Follow-up CT of the chest is recommended. This should be done in 6 months.") == []

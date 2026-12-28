# followup-watch

Finds follow-up scans that a radiologist asked for and nobody did.

A chest CT shows a small nodule. The report says "repeat CT in 6 months". The report is filed, the order is cancelled or never placed, and
nobody notices. This agent reads the report, looks in the patient's FHIR records for the scan, a booking or a refusal, and drafts a task when the
follow-up is overdue. A person has to approve every task.

**All patients and reports here are synthetic. This is a software project, not a medical device.**

## Results

299 synthetic patients with 94 overdue follow-ups, model `claude-haiku-4-5` with hidden reasoning turned off. A patient counts as right only if every
recommendation and its status are right.

| Method | Patients right | Overdue found | False alarms |
|---|---|---|---|
| Text patterns, then code decides the status | 164/299 (55%) | 60/94 | 48 |
| One model call reads the report and records and decides the status | 254/299 (85%) | 92/94 | 40 |
| **Model reads the report, code decides the status** | **299/299** | **94/94** | **0** |
| The same, with quote checks and a second reading (the agent) | 299/299 | 94/94 | 0 |

The useful finding is where to put the line between the model and the code. The same model reads the reports well, but when it also has to add
months to dates and compare records it raises 40 false alarms. Patterns fail for the opposite reason: they cannot tell a new recommendation from
an old one quoted in the history, or from one that an addendum withdrew.

The perfect score does **not** mean the problem is solved. A language model wrote these reports, so they are cleaner than real dictation. I also
wrote both the answer key and the matching rules, so they agree on what "overdue" means. Real reports would be harder.

**The quote checks** add no accuracy on this set, because the reader made no mistakes for them to catch. To test them anyway, I damaged correct
readings on purpose (`followup/checkstest.py`):

| Damage | Caught |
|---|---|
| Wrong interval | 228/231 |
| Wrong scan type | 231/231 |
| Invented quote | 231/231 |
| Real quote from an unrelated sentence | 231/231 |
| No damage (each hit is an unnecessary second reading) | 12/231 |

## How it works

```mermaid
flowchart LR
  A[fetch report from FHIR] --> B[model lists open recommendations, each with a quote]
  B --> C{is the quote real, and does it say this scan and interval?}
  C -->|no, up to 3 readings| B
  C -->|yes| D[code checks scans, bookings, refusals and dates]
  D --> E[draft Task with evidence]
  E --> F[a named person approves]
```

* **Reading** (`extract.py`): the model returns each open recommendation with the exact words it relies on. Code checks that the quote is in the
  report and that it names the same scan and interval. An item that still fails after three readings is marked for review.
* **Matching** (`match.py`): plain rules over FHIR resources. A scan counts only if type and body region match and it was done after half the
  interval. A cancelled order does not count. Every decision lists the resource ids behind it.
* **Record store** (`store.py`): a small FHIR R4 server in FastAPI. Every write is validated with `fhir.resources`.
* **Approval** (`agent.py`): the agent can only write a Task with status `draft`. `approve()` needs a person's name and works once.

## The test data

`synth.py` draws the facts first, then a model writes the report in one of five styles. A stronger model compares each report with its facts, and
reports that do not match are written again (44 rewrites, and 1 patient left out). The hard cases are deliberate: scan and timing in different
sentences, old recommendations in the history, addenda that change or withdraw the plan, advice that depends on smoking, and two findings with
different plans. I developed on another random set and ran this one at the end.

## Run it

```bash
pip install -e ".[dev]"
pytest -q                                          # no model needed
python -m followup.synth --n 20 --out /tmp/c.jsonl # needs the Claude Code command line, signed in
python -m followup.bench --cases /tmp/c.jsonl --out /tmp/s.json
```

## Limits

* Eight kinds of finding, three scan types, four body regions. Real codes and exam names vary much more than the text matching here allows.
* The one-call method had hidden reasoning off, like the others. With it on, it might make fewer date mistakes.
* The store has no login or audit log, so it must not hold real patient data.
* Nothing here was reviewed by a clinician. The 30-day grace period and the half-interval rule are my own choices.

Built with Claude Code.

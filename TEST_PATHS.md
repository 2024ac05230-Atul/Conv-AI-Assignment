# ServiceMate V11 test path matrix

The original 39-case plan in data/test_plan.json remains fixed for model comparisons. The supplementary tests use isolated synthetic SQLite databases and deterministic provider or tool outcomes. Reproduce them with python -m unittest discover -s tests -v.

| Area | Normal and alternate paths | Negative or boundary cases and expected result | Evidence |
|---|---|---|---|
| Turn dispatch | Help, plan, clarification, pending confirmation, consent and queue drain | Blank input asks for a request. Unrelated input is refused. Ambiguous confirmation changes nothing. Text such as "don't forget" leaves pending work intact. | T01, T08, T27, T33 and corner suite |
| Availability and booking | Read availability, fill missing fields, request confirmation, commit, or decline. For conflicts, check a later slot. | Unknown and unbookable facility, impossible date, noncanonical date or time, timezone suffix, invalid minute, opening and closing bounds, half-hour overlap, failed alternative lookup, no alternatives after closing, and a race between availability and confirmation. Invalid requests leave bookings unchanged. | T02-T04, T17-T21, T36, Q1-Q6 and corner suite |
| Cancellation | Ask for ID, verify active ownership, request confirmation, decline or commit | Unknown and cross-account IDs, unavailable ownership check and a record disappearing before write. A terminal failure clears pending state and does not report success. | T15, T16 and corner suite |
| Complaints | Fill issue and facility, request confirmation, persist, deduplicate | Unknown facility, missing or blank issue, overlong issue, and repeated complaint with case or outer whitespace variation. | T05-T07, T34 and corner suite |
| Dues and retry | Seeded amount, exact dues router, successful bounded retry | Unknown account, three consecutive failures, and a combined request that must stay on the model path. | T29, T32, T33, T37 and corner suite |
| Restart and idempotency | Resume confirmed intent after fresh process start. Keep subsequent queued work when a pending write moves to a new session. Return the same write ID for a same-account retry. | Reject a cross-account session or request key. A malformed payload or unknown saved action is discarded without reporting success. A failed write leaves zero new records. | T22-T23, T28, restart evidence and corner suite |
| Memory and privacy | Empty read, consent, save, update, separate accounts, recall historical event, forget one or all | Missing or oversized facts, refusal or ambiguous consent, no matching preference, queued preference purged by forget, forget while booking is pending, and another account retaining its own preference. | T09-T14, T24-T25, T30-T31, T39 and corner suite |
| Prompt budget | Normal allocation, dropping optional context, priority and history-first comparison | Exact 2,600-unit input boundary, UTF-8 multibyte overflow, oversized mandatory request, and provider usage beyond the reserved completion budget. Rejected requests produce no tool call. | T35, T38, restart evidence and adapter/corner suites |
| Model transport | Valid JSON plan and exact dues bypass | API permission error, invalid JSON, malformed envelope or action, zero or excessive actions, missing/non-string/overlong slots, truncation, missing usage and provider budget violation. Use measured usage when available and a labelled fallback. | Adapter and corner suites, mocked transport |
| Browser handlers | Page, status, session, dues, traced booking and recall | Unknown route, origin/content-type rejection, invalid body, invalid account/session, oversized or invalid messages, application error, missing live key and failed preflight. | Web route suite, in-process dispatch |
| Quality | Six offline replies scored for grounding, next step and safe writes | A single failed criterion fails the evidence runner. | Q1-Q6 and checks.jsonl |

The suite checks functional paths and selected failure branches. A complete branch-coverage claim would require additional cases such as injected SQLite I/O faults, external SDK failures and real provider/network integration. The HTTP handlers are tested in-process, with real SQLite state. Course-platform screenshots, distinct calendar-day runs and live Groq reruns require team access.

The independent review fixtures add six adaptive workflow scenarios, three verified-offer references with account isolation, four targeted retrieval-order cases, three mocked model boundary measurements, 24 hard requests, and eight paraphrases. Run servicemate.review_checks and the per-plan evaluate commands in README.md.

### Confirmation replay after a committed write

Run `python -m unittest discover -s tests -p test_interrupted_booking.py -v`. The injected interruption occurs after SQLite assigns the booking ID. Reopening the database and confirming the pending action must return the original ID, leave one booking and clear the pending action.


### Booking contention test (Ashish Gupta)

File: tests/test_booking_contention.py (PR #1)

What it checks: This test simulates two booking requests hitting the database at exactly the same time, with each request using its own SQLite connection. A Barrier ensures both threads start simultaneously, creating a genuine race condition rather than processing one request after the other.

1. **Overlapping slots** -  One resident books the Hall at 10:00 AM. Another resident attempts to book the Hall at 10:30 AM on the same day. Since the time slots overlap, only one booking should be successful. The other request should receive a "no longer available" response.
2. **Duplicate confirmation request** - The same resident submits the confirmation for the same booking twice at the same time. Both requests should return the same booking ID. The system must create only one booking record and one memory event, thanks to the UNIQUE request_key constraint and transaction protection.

These tests ensure the booking system behaves correctly when multiple requests arrive simultaneously. Without this protection, users could accidentally reserve the same hall twice, or a resident could end up with two bookings because of a slow internet connection or a double-click on the confirmation button.

How I ran it (BITS Prayogshala, 9 Dec 2026):

```
python -m unittest discover -s tests -p test_booking_contention.py -v   -> 2 tests OK
python -m unittest discover -s tests                                    -> 45 tests OK
```


### T26 - Handling Invalid Booking Dates (Shaifali Garg)

**Files:** `servicemate/planner.py` (PR #2), `tests/test_invalid_booking_date.py` (uploaded in PR #6)

**Issue:**
During hosted testing, GPT-OSS 20B consistently failed test case T26. When a resident entered an invalid date such as 2026-13-55, the model incorrectly marked the request as out of scope instead of asking the user to provide a valid date.

**Solution:**
I added a validation step before the request reaches the model. If the system detects a simple booking request in the format `book <facility> on <date> at <time>` and the date is not a valid calendar date, it bypasses the model and sends the request directly to the rule-based planner. The planner keeps the facility and time details, leaves out the invalid date, and prompts the resident to provide a correct date.

**Test coverage:**
- For the input `Book Clubhouse facility on 2026-13-55 at 10:00`, the model is skipped and the system creates a booking plan with:
  - Facility: Clubhouse
  - Time: 10:00
  - Date: missing (the user is asked to provide a valid date)
  - Requests with a valid leap-year date (`Book Hall on 2028-02-29 at 10:00`) or mixed requests such as `Book Hall on 2026-02-30 at 10:00 and check my dues` continue to be handled by the model as usual.

**Known limitation (highlighted during Ashish's review):**
The validation currently works only for this specific English booking pattern. Different wording or multi-intent requests are still routed to the model.

**Validation run (BITS Prayogshala, 10 Dec 2026):**

```
python -m unittest discover -s tests -p test_invalid_booking_date.py -v   -> 2 tests passed
python -m unittest discover -s tests                                      -> 45 tests passed
```

**Outcome:**
This change prevents simple booking requests with invalid dates from being incorrectly classified as out of scope, and ensures users are asked to correct the date while keeping the rest of their booking details.


### Audit of real hosted runs (Vivek Sharma)

**Tool:** `servicemate/audit_run.py` and `tests/test_run_audit.py` (uploaded in PR #6). It compares a saved run log with the test plan and lists missing, unexpected and duplicate cases, and which passes came from the model versus the rule-based fallback.

**Why:** Shaifali's review suggested running it on a real incomplete run. Our hosted runs 2 and 3 hit Groq's free daily token limit, so some results looked complete even though the model had stopped answering.

**What I found (BITS Prayogshala, 11 Dec 2026):**

| Log | Pass count | Passed without fallback | Passed with fallback |
|---|---|---|---|
| Run 3, temperature 0.3 (8 Dec) | 39/39 | 17 (T01-T15, T19, T35) | 22 (T16 onwards) |
| Run 1, prompt v3 (7 Dec) | 38/39 | 36 | 2 (T18, T22) |

Run 3 looks like 39/39, but from T16 onwards the model was no longer answering and the rule fallback did the work. That is why the report excludes it. Run 1 is a genuine model result; T26 appears in neither list because it failed in that run (fixed later by the T26 change above).

**Limitation:** the tool still exits with "OK" when many passes needed the fallback (Shaifali's review point), so someone still has to read the fallback list.

**Commands:**

```
python -m unittest discover -s tests -p test_run_audit.py -v                      -> 1 test OK
python -m servicemate.audit_run artifacts/hosted_20261208_r3/fixed_v3_temp03.jsonl -> 17 model / 22 fallback
python -m servicemate.audit_run artifacts/hosted_20261207_r1/fixed_v3.jsonl        -> 36 model / 2 fallback
```

# Architecture notes

Source of truth: *Polling-Station Results Verification & Tally System, Draft v1*.
This file records how the code maps to it and the choices made where the draft left room.

## Record lifecycle
RECEIVED -> PROCESSED -> IN_ENTRY -> MATCHED | DISPUTED -> ADJUDICATED -> VERIFIED, with side flags
FAILED_VALIDATION, SOURCE_CONFLICT, ILLEGIBLE, DUPLICATE, SUPERSEDED. Only VERIFIED records with
no open flag are counted (`tally._countable`).

## Choices made
- **Two facts per form.** "Matches the form" (two agreeing entries or an adjudication) and "form is
  internally consistent" (`station_result.internally_consistent`) are recorded separately. A matched
  but inconsistent form gets a FAILED_VALIDATION flag and is not counted until a QA lead or
  adjudicator resolves the flag with a reason, which is audited.
- **Blind entry.** Clerk endpoints never return another clerk's entry. Only adjudicators see both.
- **Adjudicator independence.** An adjudicator who entered the form cannot adjudicate it.
- **Corrections.** `correct_verified` writes a new `station_result_version` row with reason and author.
- **Incremental tally.** `LiveTally` keeps each station's contribution so a station can be added,
  replaced or removed in O(1). Snapshots are built from a full rebuild, and `check_recompute`
  compares live to rebuilt.
- **Public safety.** Unverified or flagged values are never returned by the public API.
- **Reconciliation is report-only.** `station_vs_aggregate` never writes to the tally.
- **Storage.** Evidence files are created with `O_EXCL` and mode 0444 under a hash-sharded path.
  This is not object lock; use S3 object lock in production.

## Known limits of this build
- OCR is an interface with a null engine. Plug in Tesseract or PaddleOCR via `services.ocr.set_engine`.
- Agent upload keys are shared secrets with no rate limiting; add a WAF or gateway limits.
- Rate limiting, CSRF-style protections beyond bearer tokens, and secret rotation are not built.
- Tested on SQLite and PostgreSQL 16. The Dockerfile was not built in this environment.
- Single process only: run one replica (in-memory live tally, in-process snapshot loop).

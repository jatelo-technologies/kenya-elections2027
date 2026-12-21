# Kenya 2027 polling-station results verification and tally

A tool that collects the result recorded at each polling station, verifies it
against the signed result form with two independent human entries, and tallies verified
results upward (ward, constituency, county, national). It shows verified progress against the constitutional thresholds but does not declare a winner.

Built from *Architecture and MVP scope, Draft v1 (December 20, 2026)*. Election date in the plan: August 10, 2027.

## What is implemented (MVP scope, section 11)

| Area | Where |
|---|---|
| Station registry import and hierarchy | `app/cli.py import-registry` |
| Ingestion: portal poller, bulk import, agent PWA with offline queue | `app/services/portal.py`, `cli bulk-import`, `app/web/agent.html` |
| Evidence store: SHA-256, perceptual-hash duplicates, write-once files | `app/services/evidence.py` |
| OCR behind an interface (default: none), illegible queue | `app/services/ocr.py`, quality gate in `evidence.py` |
| Double-blind entry, adjudication with required reason | `app/services/workflow.py`, `app/routers/staff.py` |
| Validation rules (5.5) and flags | `app/services/validation.py` |
| Tally engine: incremental rollup and from-scratch recompute check | `app/services/tally.py` |
| Versioned static JSON snapshots, open CSV/JSON export | `tally.build_snapshot`, `/api/public/export.*` |
| Public dashboard with coverage meter, drill-down, station page | `app/web/dashboard.html` |
| Hero bar under the top bar: election countdown (polls open 10 Aug 2027, 06:00 EAT) and registered voters | `dashboard.html`, `KE_ELECTION_OPENS_AT` / `KE_ELECTION_CLOSES_AT` |
| Site-wide search (counties, constituencies, wards, polling stations by name or code, presidential candidates, topics) with suggestions in the top bar | `GET /api/public/search`, `dashboard.html` |
| Presidential results section: candidates, Article 138 threshold tracker, county map | `dashboard.html` |
| Browse 47 counties, 290 constituencies, 1,450 wards, 40,883 polling stations | `app/routers/geo.py`, `dashboard.html` |
| Bundled IEBC register, auto-loaded into an empty database | `app/reference/iebc_registry_2017.csv`, `app/services/registry.py` |
| Registered voters as at 8 Dec 2026: 47 counties and 290 constituencies (IEBC), wards (IEBC ward file, where loaded) | `app/reference/iebc_*_2026.csv`, `app/services/reference2026.py`, `tools/import_wards_2026.py` |
| Reconciliation: source vs source, station totals vs official aggregates (report only) | `app/services/reconcile.py` |
| Hash-chained audit log and daily digest | `app/services/audit.py` |
| Roles, per-user accounts, optional TOTP 2FA | `app/services/auth.py` |
| Mock election night | `python -m app.cli simulate` |

Out of scope, as in the plan: other races, automatic OCR acceptance, native apps, SMS/USSD,
projections, public disputes. Section 15 (IEBC data partnership) is not implemented and nothing
here touches IEBC's biometric register or KIEMS.

## Quick start (local, SQLite)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
python -m pytest -q
python -m app.cli simulate --stations 300               # full mock election night
uvicorn app.main:app --reload
```

Open `/` (public dashboard), `/admin` (workbench), `/agent` (agent upload), `/docs` (API).

## Real setup

```bash
cp .env.example .env            # set KE_SECRET_KEY and KE_AGENT_KEYS
docker compose up --build
python -m app.cli import-registry registry.csv          # gazetted IEBC register
python -m app.cli import-candidates candidates.csv      # gazetted candidate list
python -m app.cli create-user clerk1 '<password>' clerk --totp
python -m app.cli create-user adj1 '<password>' adjudicator --totp
python -m app.cli create-user qa1 '<password>' qa_lead --totp
python -m app.cli bulk-import ./form-images             # files named <STATIONCODE>_*.png
python -m app.cli snapshot                              # run every 15 to 30 s (cron or loop), upload data/snapshots/latest.json to the CDN
python -m app.cli recompute-check                       # exits non-zero if live != rebuilt
python -m app.cli verify-audit
python -m app.cli digest                                # publish the daily digest
```

Roles: `clerk`, `adjudicator`, `qa_lead`, `admin`, `auditor`. Agents upload with an `X-Agent-Key`
from `KE_AGENT_KEYS`.

## Deploy on Railway

1. New project -> **Deploy from GitHub repo** -> pick this repo. Railway reads `railway.json` and builds the `Dockerfile`.
2. In the project, **+ New -> Database -> PostgreSQL**.
3. On the app service -> **Variables**, add:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |
| `KE_SECRET_KEY` | a long random string |
| `KE_AGENT_KEYS` | comma-separated upload keys for agents |
| `KE_BOOTSTRAP_ADMIN_USER` / `KE_BOOTSTRAP_ADMIN_PASSWORD` | first admin (only used when there are no users; delete the password variable afterwards) |
| `KE_SNAPSHOT_INTERVAL` | `30` |
| `KE_EVIDENCE_DIR` / `KE_SNAPSHOT_DIR` / `KE_DIGEST_DIR` | `/data/evidence`, `/data/snapshots`, `/data/digests` |

4. App service -> **Settings -> Volumes** -> add a volume mounted at `/data`. Without it, form images are lost on every redeploy.
5. **Settings -> Networking -> Generate Domain** (or add a custom domain, then a CNAME at your DNS provider).
6. Open `/admin`, sign in as the bootstrap admin, and use the **Admin** tab to import the station register and candidates and to create staff users.

Keep the service at **one replica**: the live tally and the snapshot loop run in-process.

## Candidates, running mates and who can edit

Sign in at `/admin` and open the **Admin** tab. **Presidential candidates** lets you add each ticket as it is printed on the ballot paper:
ballot number (1 to 20), candidate, running mate (deputy), party, coalition, and three optional images (candidate photo, running mate
photo, party symbol). Images are re-encoded on upload (JPG, PNG or WebP only, 8 MB max), so SVG and scripts can never be served.
The public page then shows each ticket, and search finds a ticket by candidate, running mate, party or coalition.
Once forms start arriving the ballot is locked: tickets can no longer be added or removed, but names and images can still be corrected.

**Only the super admin can change content.** That is the account named in `KE_SUPER_ADMIN` (default `eokoth2019@gmail.com`).
Every other account, including other admins, is view-only for candidates, images, the station register and users.
The check is made on the server, not just hidden in the page. Every change is written to the audit log.

## The app

Three installable web apps (PWA) share this one deployment. Open each in Chrome or Safari and choose **Install app** / **Add to Home Screen**:

- `/` public dashboard
- `/admin` verification workbench (clerks, adjudicators, QA, admin)
- `/agent` agent form upload (works offline, uploads when the network returns)

Native iOS/Android apps are out of the MVP scope in the plan.

## Candidates and the polling-station register

- **Candidate names.** Until a list is loaded the results section shows four placeholder candidates. Load the gazetted list
  from the `/admin` Admin tab, or `python -m app.cli import-candidates candidates.csv` (columns `name,party,ballot_order`).
  The list locks once the first form arrives.
- **Register.** On first start with an empty database the app loads the IEBC **2017** register of voters per polling station
  (47 counties, 290 constituencies, 1,450 wards, 40,883 stations, plus the Diaspora and Prisons voting areas; names normalised
  by `tools/build_registry.py`). It is reference data. When the 2027 register is published, swap it in before any form arrives:
  `python -m app.cli import-registry register2027.csv --replace --label "IEBC 2027 register"` (or the Admin tab with `replace=true`).
  Set `KE_AUTOLOAD_REGISTRY=0` to turn auto-load off.
- Ward names repeat across constituencies, so ward-level tallies are keyed `Ward (Constituency)`.

## Before this is used on a real election

These are decisions and checks the plan itself lists. Code cannot settle them:

1. Confirm 2027 form names and layouts once IEBC gazettes them (`settings.form_name`).
2. Get written advice from an election-law lawyer on publishing unofficial results and the portal's terms. `poll-portal` is only a polite fetcher; its `parse_index` must be adapted to the real portal format and run only if the terms allow it.
3. Replace the default `secret_key`, enable 2FA for all staff, run the security review and a penetration test.
4. Put snapshots on a CDN with DDoS protection, use S3-compatible object storage with object lock instead of local files, and test restores.
5. Register under the Data Protection Act, 2019 for clerk and agent accounts.
6. The suite (33 tests) passes on SQLite and on PostgreSQL 16. Load-test for 5,000 concurrent users before election day.

## Layout

```
app/            FastAPI app, models, services, web pages
tests/          pytest suite (workflow, API, simulation)
docs/           architecture notes
sample/         tiny example CSVs for the importers
```

## Current IEBC figures and candidate photos

- **Headline numbers** (registered voters, polling stations, constituencies, counties) come from the IEBC interim
  register as at 8 December 2026: 25,442,749 voters (IEBC national total), 46,096 polling stations, 290
  constituencies, 47 counties. County rows live in `app/reference/iebc_counties_2026.csv`; replace that file when
  IEBC publishes a newer register. IEBC's 47 county figures add up to 25,425,975, which is 16,774 below its
  national total (the release does not explain the gap), so the page headlines the national total and the county
  table shows the county figures.
- Constituency, ward and station detail still comes from the 2017 station register until the 2027 station list
  is imported (`python -m app.cli import-registry <csv> --replace`). The page labels those columns "(2017)".
- **Candidate photos:** on the landing page choose *Manage photos*, sign in as an administrator, then upload per
  candidate (JPG, PNG or WebP up to 8 MB; stored as a 480x600 JPEG). Photos are keyed to ballot position, so they
  can be added before the gazetted list is loaded. They are cleared whenever the candidate list is imported, so
  upload them after the final list is loaded. API: `POST/DELETE /api/admin/candidates/photo/{slot}` (admin only),
  `GET /api/public/candidates/photo/{slot}`.


## Registered-voter figures (IEBC register as at 8 December 2026)

* **Counties (47) and constituencies (290):** IEBC's published figures, in `app/reference/iebc_counties_2026.csv` and
  `iebc_constituencies_2026.csv`. They add up to 25,425,975; with 9,943 diaspora and 6,831 prison voters that is IEBC's national 25,442,749.
* **Wards:** IEBC published ward totals on 16-17 December 2026 (<https://bit.ly/IEBCVR-Disaggregated>). `iebc_wards_2026.csv`
  holds the wards loaded so far (Laikipia and Bomet; each constituency's wards add up exactly to IEBC's constituency total).
  A ward IEBC's file has not been loaded for shows **no number** ("-" on the public page); nothing is estimated. To fill them in,
  download IEBC's ward file and run `python tools/import_wards_2026.py <file>.csv`. It only accepts constituencies whose wards
  reconcile with IEBC's constituency total.
* **Polling stations:** the station list and per-station voter counts come from the 2017 register. They are used internally (for the
  turnout check and the votes-cast-cannot-exceed-registered rule) and are **not shown publicly**. IEBC has not published a 2027 station-level register.

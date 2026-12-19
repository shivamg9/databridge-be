# databridge-be

The CCT DataBridge backend: Python 3.12, Django 5.2, Django REST Framework, PostgreSQL.

It owns users, roles, sources, destinations, mappings, batches, approvals, settings and the audit log, and publishes the API used by the console (`/api/v1/`, JWT) and the jobs engine (`/internal/v1/`, service token). See [docs/architecture.md](docs/architecture.md) and [CLAUDE.md](CLAUDE.md).

## The three repositories together

CCT DataBridge is three repositories that talk only through documented APIs ([docs/architecture.md](docs/architecture.md), "Contracts between repos"):

| Repository | What it is | Stack |
| --- | --- | --- |
| [databridge-be](https://github.com/shivamg9/databridge-be) | Users, roles, sources, destinations, mappings, batches, approvals, settings, audit; the API (`/api/v1/` for the console, `/internal/v1/` for the jobs engine) | Python 3.12, Django 5.2, DRF, PostgreSQL, MinIO (S3) |
| [databridge-jobs](https://github.com/shivamg9/databridge-jobs) | Running work: land, transform, load, reconcile, retries, retention, every schedule, resume after failure | Apache Airflow 3.4 (Python DAGs), its own metadata database |
| [databridge-fe](https://github.com/shivamg9/databridge-fe) | The console | React 19, TypeScript, Vite |

Run them locally side by side (Docker Desktop or Docker Engine with Compose v2), in this order:

```sh
git clone https://github.com/shivamg9/databridge-be.git
git clone https://github.com/shivamg9/databridge-jobs.git
git clone https://github.com/shivamg9/databridge-fe.git

cd databridge-be   && cp .env.example .env && docker compose up -d --build && cd ..   # creates the `databridge` network
cd databridge-jobs && cp .env.example .env && docker compose up -d --build && cd ..   # shared tokens and passwords: as in databridge-be/.env
cd databridge-fe   && docker compose up -d --build && cd ..
```

Fill in every value marked REQUIRED in each `.env` first (`.env.example` documents each one and its default). The backend starts Airflow runs through the Airflow REST API; the jobs engine calls the backend's internal API with a service token; the console calls only `/api/v1`.

| Port (host) | Service | Repository | Setting |
| --- | --- | --- | --- |
| 3000 | Console (nginx; `/api` proxied to the backend) | databridge-fe | `FE_HOST_PORT` |
| 5173 | Console dev server (`npm run dev`) | databridge-fe | |
| 8000 | Backend API (`/api/v1/health/`) | databridge-be | `BACKEND_HOST_PORT` |
| 5433 | DataBridge PostgreSQL | databridge-be | `POSTGRES_HOST_PORT` |
| 9000 / 9001 | MinIO S3 API / console | databridge-be | `MINIO_HOST_PORT`, `MINIO_CONSOLE_HOST_PORT` |
| 8080 | Airflow UI and REST API | databridge-jobs | `AIRFLOW_HOST_PORT` |
| 8090 | NSIPA Registry stub (`--profile stub`, tests only) | databridge-jobs | `NSIPA_STUB_HOST_PORT` |
| 5555 | Celery Flower (`--profile flower`, optional) | databridge-jobs | |

## Run locally

```sh
cp .env.example .env          # fill in every REQUIRED value
docker compose up -d --build  # PostgreSQL + backend; creates the shared `databridge` network
```

Start this stack first, then `databridge-jobs`, then `databridge-fe`. On every start the backend runs `migrate`, `grant_jobs_role` and `seed` (all safe to run twice), then serves on http://localhost:8000.

- Health: `GET /api/v1/health/`
- Seed users (passwords from `.env`): `readonly@`, `operator@`, `admin@databridge.local`
- File store: MinIO (http://localhost:9001 console), bucket `databridge-uploads` created on start. MinIO stopped publishing images in October 2025 and its repositories are archived, so compose builds the last official release from source (`docker/minio/Dockerfile`, first build takes a few minutes). Set `MINIO_IMAGE` to use another image; production should use a maintained S3-compatible store (the backend only speaks S3).

## Test

```sh
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt   # bin/ on Linux/macOS
docker compose up -d postgres
.venv/Scripts/python -m pytest
```

Tests read the database settings from the environment or `.env` (`config/settings_test.py`); test secrets are fixed there, so the tests never need real ones. The same checks as CI:

```sh
.venv/Scripts/python -m ruff check .
.venv/Scripts/python -m pytest
DJANGO_SETTINGS_MODULE=config.settings_test .venv/Scripts/python manage.py spectacular --file openapi.yaml --validate   # regenerate the API description
```

## Layout

| Path | What |
| --- | --- |
| `config/` | Settings (environment only), URLs, `settings_test.py` |
| `apps/accounts/` | User model, the three roles and the permission matrix (`roles.py`), JWT sign-in |
| `apps/sources/` | Sources, destinations, versioned mappings; `seed_data/nassco_mapping.json` |
| `apps/batches/` | Batch, timeline, checkpoints; `status.py` is the only transition table |
| `apps/records/` | `landing`, `staging`, `rejects`, `loaded` models |
| `apps/audit/` | Append-only audit log (model guard + database trigger) |
| `apps/settings/` | Business settings: `catalogue.py` holds every key and its documented default |
| `apps/orchestration/` | `job_run`, internal API and service-token auth |
| `apps/common/` | Schemas migration, pagination, errors, `seed` and `grant_jobs_role` commands |
| `openapi.yaml` | Generated contract: `python manage.py spectacular --file openapi.yaml` |

## Database

All business data is in one PostgreSQL database, in five schemas. Django's own tables and the control models live in `control` (search_path `control,public`); the record models name their schema in `db_table`.

| Schema | Tables |
| --- | --- |
| `control` | `app_user`, `source`, `destination`, `mapping`, `batch`, `batch_event`, `batch_checkpoint`, `job_run`, `app_setting`, `audit_log` |
| `landing` | `raw_row` (write-once: UPDATE refused by a trigger) |
| `staging` | `household`, `member` |
| `rejects` | `household`, `row` |
| `loaded` | `household` |

The jobs engine connects as `JOBS_DB_ROLE` (default `jobs_rw`), which can use `landing`, `staging`, `rejects` and `loaded` and nothing in `control`.

## Batch statuses

`apps/batches/status.py` holds the one transition table. Every change is checked against it, saved under a row lock in one transaction with a timeline event and an audit entry, and refused with 409 when not allowed. Asking for the status a batch already has is a no-op (`changed: false`), so a retried task is safe. Only a person can approve or reject, never the submitter (also a database constraint).

```
RECEIVED → LANDED | STOPPED          LANDED → TRANSFORMED | STOPPED       TRANSFORMED → PENDING_APPROVAL
PENDING_APPROVAL → APPROVED | REJECTED                                    APPROVED → LOADING
LOADING → ACKNOWLEDGED | PARTIALLY_LOADED | STOPPED                       ACKNOWLEDGED → LOADED | PARTIALLY_LOADED | RECONCILED
LOADED → RECONCILED                  PARTIALLY_LOADED → RECONCILED        REJECTED, RECONCILED, STOPPED: final
```

## Uploads and ingest

`POST /api/v1/uploads/` (multipart with `source` and `file`; Operator or Platform Admin) is handled in [apps/batches/ingest.py](apps/batches/ingest.py):

1. The size is checked against the `max_upload_mb` setting; a file that is too large gets 413 and no batch. Then come the upload checks ported from cct-databridge ([apps/batches/upload.py](apps/batches/upload.py)): sanitised name, the source's extension allow-list (`csv`, `xlsx`; `xlsm`, `xls` and `xlsb` refused), a signature that matches the extension, and the MIME type.
2. The file is streamed to the file store (`FILE_STORE_*`, S3 API) while its SHA-256 is computed.
3. A batch is created as RECEIVED. It is stopped at once, with the reason and the stored copy removed, if the checks failed or if the checksum matches an earlier upload that was not stopped.
4. Otherwise the backend asks Airflow for run `cct_ingest__<batch_id>` with `conf={batch_id}` ([apps/orchestration/airflow.py](apps/orchestration/airflow.py)). It gets a JWT from `POST /auth/token`, then calls `/api/v2`, with timeouts and retries from `AIRFLOW_*`. A 409 means the run already exists, so a batch is never started twice. If Airflow cannot be reached, the batch stays RECEIVED and `POST /api/v1/batches/<id>/start/` tries again.

Other endpoints:

- `GET /api/v1/batches/<id>/`: stage counts, a stage timeline, and reject reasons grouped by rule.
- `GET /api/v1/batches/<id>/rejects.xlsx`: the held rows in the template layout, with row, outcome and reason. Text cells never become formulas.
- `GET /api/v1/sources/<code>/samples/<kind>.xlsx`: template, valid, duplicates, schema-mismatch or malicious, built from synthetic people in the mapping's `samples` block.
- `/internal/v1/batches/<id>/mapping/`: the batch's own mapping version, read by the jobs engine.

The file store has two users, both created by `minio-init` ([docker/minio-init.sh](docker/minio-init.sh)): `FILE_STORE_ACCESS_KEY` reads and writes (the backend), and `FILE_STORE_JOBS_ACCESS_KEY` only reads (databridge-jobs).

## Approval

Handled in [apps/batches/approval.py](apps/batches/approval.py). None of these rules can be configured.

- **Batch hash** ([apps/batches/batch_hash.py](apps/batches/batch_hash.py)): one SHA-256 over the staged households (serial, member count, content hash) and their people (row, serial, content hash, record as canonical JSON), read in a fixed order. It is stored when the jobs engine reports TRANSFORMED and computed again at decision time. If it is missing or differs, approval is refused with 409 `batch_changed`. A batch with no staged household gives 409 `nothing_to_load`.
- **Decision**: `POST /api/v1/approvals/<id>/` with `{decision: APPROVE | RETURN, route, reason}`, Platform Admin only. The person who sent the batch gets 403 `same_person` (a database check enforces it too). A batch no longer awaiting approval gets 409 `already_decided`, so a second click does nothing. Every refusal is written to the audit log as `BATCH_APPROVAL_DENIED`.
- **Return for correction** needs a route (`WRONG_FILE` or `BAD_VALUES`) and a reason. The batch becomes REJECTED, which is final for that batch.
- **Approve** sets APPROVED, writes the audit entry and records the `cct_load__<batch_id>` job_run as REQUESTED, all in one transaction. After the commit the backend asks Airflow for that run. If Airflow cannot be reached, the batch stays APPROVED and the job_run is TRIGGER_FAILED with the error. `POST /api/v1/batches/<id>/start-load/` (Operator or Platform Admin, the **Start Transfer Again** button) retries it. So does the jobs engine's `cct_trigger_reconciler`, every 5 minutes, through `POST /internal/v1/load-triggers/reconcile/`. The reconciler also picks up a REQUESTED row older than `AIRFLOW_LOAD_TRIGGER_GRACE_SECONDS`, which covers a backend stopped between the approval and the trigger. The job_run row is locked while Airflow is asked, and Airflow refuses a second run with the same ID (a 409 counts as started), so `cct_load` never starts twice.
- **Approver view**: `GET /api/v1/approvals/` lists the batches awaiting approval. `GET /api/v1/approvals/<id>/` returns the counts, the reject reasons (without `HOUSEHOLD_HELD`), and `approver_sample_size` people spread evenly over the batch, along with the file details and whether the current user sent the batch. Values are masked in [apps/batches/review.py](apps/batches/review.py) using the mapping's `masking` block: NIN, tracking number, phone, account number and BVN show their last 4 characters, other personal fields show their first character (dates show the year), and sensitive personal fields are left out.
- **Corrections**: an upload may carry `parent_batch_id`. The parent must exist (422 `parent_not_found`) and come from the same source (422 `parent_other_source`). The batch page's `corrections` block is counted against the first batch of the chain. It lists the households to correct (the held ones, or all of them if that batch was returned), how many each correction brings back, and how many are still open ([apps/batches/corrections.py](apps/batches/corrections.py)).
- `GET /internal/v1/batches/<id>/batch-hash/` returns `{stored, current, matches}`. `cct_load` checks it before it sends anything.

## Load and reconcile

`cct_load` (databridge-jobs) does the sending. The backend holds every delivery record and every rule about what happens to it ([apps/batches/deliveries.py](apps/batches/deliveries.py)).

- **Destination**: the batch's `destination` is set at upload: the source's `config.destination` code, or else the only enabled destination. If the upload left it empty, approval sets it, and gives 409 `no_destination` when none is configured. Its `connector_type` picks the connector in databridge-jobs.
  The seeded "NSIPA Registry" takes every setting from `NSIPA_REGISTRY_*` (see `.env.example`): endpoint, ids, format, households and bytes per message, timeouts, keep-alive, rate limit, retries, backoff, the Idempotency-Key header (`NSIPA_REGISTRY_SEND_IDEMPOTENCY_HEADER`) and the client headers (`NSIPA_REGISTRY_SEND_CLIENT_HEADERS`: Content-Type, Accept and User-Agent as the cct-databridge client sends them, or Content-Type only). Its signature (the `signature` field of the JSON body, never a header) is not stored here: it is the password of the jobs engine's Airflow connection named in `config.auth.connection_id`.
- **Deliveries** (`control.nsr_delivery`, `control.nsr_delivery_household`): `PUT /internal/v1/batches/<id>/deliveries/` stores packed messages, one page per call (pack streams the batch and checkpoints after each page). Each one has an idempotency key (batch ID plus a hash of the household content hashes), a message ID and timestamp, a format and a size. Each household has its own key (batch ID plus its content hash). A delivery is keyed by (batch, seq): sent again with the same idempotency key it is left as stored (200); with another key the call gives 409 `deliveries_differ`. `GET .../deliveries/?light=true&status=` lists them without households, and `GET .../deliveries/summary/` gives the counts reconcile needs (deliveries and people by status, the first 200 not received), so the jobs engine never loads a whole batch.
- **Attempts**: `attempt-start` sets SENDING before the request leaves. It gives 409 `in_flight` if an attempt is already open and 409 `not_sendable` unless the delivery is PENDING or RESEND_REQUESTED. `attempt-result` records the connector's classification:

  | Result | Delivery | Households |
  | --- | --- | --- |
  | ACCEPTED | ACCEPTED | ACCEPTED |
  | REJECTED | REJECTED | REFUSED, with the reason |
  | UNCERTAIN | CONFIRMATION_PENDING | CONFIRMATION_PENDING |
  | FAILED | DELIVERY_FAILED | NOT_SENT |
  | RETRY | back to PENDING; with `final`, DELIVERY_FAILED | PENDING; with `final`, NOT_SENT |

  `close` runs when the send step ends: a delivery still SENDING becomes CONFIRMATION_PENDING, and one never attempted becomes DELIVERY_FAILED.
- **A person decides** (Operator or Platform Admin, `send.start`; both actions are audited):
  - `POST /api/v1/deliveries/<id>/send-again/` with `{confirm_not_received: true, note}` is "Send again manually". It applies to CONFIRMATION_PENDING or DELIVERY_FAILED, sets RESEND_REQUESTED (`NSR_SEND_AGAIN`) and starts `cct_retry__<id>__<n>`.
  - `POST /api/v1/deliveries/<id>/mark-received/` with `{note, correlation_id}` is "Mark as received". It applies to CONFIRMATION_PENDING, sets ACCEPTED (`NSR_MARKED_RECEIVED`) and starts `cct_retry__<id>__received`, which writes `loaded.record` and reconciles.
  - Notes are at least 10 characters. If Airflow is down, the job_run is TRIGGER_FAILED and the load-trigger reconciler starts it later.
- **Send History**: `GET /api/v1/deliveries/` (`?batch`, `?status`; newest first, 8 per page) and `GET /api/v1/deliveries/<id>/` with every attempt.
- **Reconcile report**: the jobs engine saves it as the batch's `stage_counts.reconcile`: received = loaded + rejected + refused + pending + not sent, with `balanced` and the reasons. The batch then becomes RECONCILED (everything loaded) or PARTIALLY_LOADED. After a manual action, a PARTIALLY_LOADED batch becomes RECONCILED once everything is loaded.

## Operations

The scheduled jobs in databridge-jobs ask; the backend decides and records ([apps/batches/operations.py](apps/batches/operations.py)):

- **Retention**: `GET /internal/v1/retention/due/?limit=` lists, per store (landing, staging, rejects), the ended batches (RECONCILED, REJECTED, STOPPED; test batches excluded) whose status changed more than `landing_retention_days`, `staging_retention_days` or `rejects_retention_days` ago and that are not purged yet. `POST /internal/v1/batches/<id>/purged/` `{what, rows}` records the purge once (batch `purged`, a batch event, audit `RETENTION_PURGED`); a batch that has not ended gives 409 `not_due`. `POST /internal/v1/retention/files/` `{limit}` deletes the uploaded files past `file_retention_days` from the file store and records them the same way. `control` and `loaded` are never purged.
- **Automatic resend**: `POST /internal/v1/deliveries/auto-retry/` `{max_rounds, limit}` picks DELIVERY_FAILED deliveries of PARTIALLY_LOADED batches that certainly never reached the registry (never attempted, or the last attempt was classified RETRY: connect error, 408, 429, 502, 503), sent automatically fewer than `max_rounds` times. Each becomes RESEND_REQUESTED with a fresh retry budget (audit `NSR_AUTO_RETRY`). CONFIRMATION_PENDING is never picked: only a person may send those again.
- **Load trigger reconciler**: `POST /internal/v1/load-triggers/reconcile/` starts `cct_load__<batch_id>` for approved batches whose trigger did not reach Airflow, after `AIRFLOW_LOAD_TRIGGER_GRACE_SECONDS`. `AIRFLOW_TRIGGER_DELAY_SECONDS` (test only, default 0) pauses between a committed approval and the trigger, for chaos test 3.

## Roles

| Role | Permissions |
| --- | --- |
| Read Only | `view` |
| Operator | `view`, `batch.upload`, `send.start` |
| Platform Admin | all, including `batch.approve`, `source.edit`, `destination.edit`, `mapping.edit`, `settings.edit`, `audit.view` |

Every public view declares the permission each method needs (`required_permissions`); anything undeclared is refused. A test walks every `/api/v1/` route to check this.

## Configuration

Infrastructure settings: environment variables, all listed with defaults in [.env.example](.env.example). Business settings: `control.app_setting`, with defaults in `apps/settings/catalogue.py`:

| Key | Default |
| --- | --- |
| `hold_threshold_pct` | 20 |
| `chunk_rows` | 1000 |
| `transform_parallelism` | 4 |
| `max_upload_mb` | 50 |
| `max_upload_rows` | 1000000 |
| `approver_sample_size` | 10 |
| `landing_retention_days` / `rejects_retention_days` / `file_retention_days` | 90 |
| `staging_retention_days` | 30 |

## CI

[.github/workflows/ci.yml](.github/workflows/ci.yml) runs on every push to `main` and every pull request, with no secrets: lint (ruff), tests (pytest) on a PostgreSQL 16 service container, a check that `openapi.yaml` matches `manage.py spectacular`, Docker image build.

## Known gaps

- Geography fields are not derived yet.
- The MinIO image is dev-only: it is built from the archived October 2025 release. Production needs a maintained S3-compatible store.
- Published mappings must be frozen and versioned.
- The Airflow user that databridge-be starts runs with could have a narrower role than User.
- The real NSIPA Registry test is pending (Monday): everything is prepared, nothing has been sent to the registry yet ([databridge-jobs/docs/nsipa-test-run.md](https://github.com/shivamg9/databridge-jobs/blob/main/docs/nsipa-test-run.md)).

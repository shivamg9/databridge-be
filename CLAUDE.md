# CLAUDE.md: databridge-be

## Role

`databridge-be` is the system of record for CCT DataBridge, written in Python 3.12 with Django, Django REST Framework, the Django ORM and PostgreSQL. Every business rule and every decision lives here.

It owns:

- Authentication and the three roles: Read Only, Operator, Platform Admin.
- Sources, destinations, mappings and business settings, all edited by admins and audited.
- Batches and their statuses (the status machine), approvals with maker-checker and batch-hash checks, rejects and corrections.
- The append-only audit log.
- Uploads: it stores the file in the file store, records it, checks the repeat-file checksum, then asks Airflow to start the ingest DAG.
- The database schema, through Django migrations, for the `control`, `landing`, `staging`, `rejects` and `loaded` schemas.
- `openapi.yaml`, the contract the frontend and the jobs engine use.

## Boundaries

- Public REST API `/api/v1/...` (JWT session) for the frontend; push API `POST /api/v1/records` (API key) for source systems; internal API `/internal/v1/...` (service token) for the jobs engine.
- Starts Airflow runs only through the Airflow REST API, with `conf = {batch_id}` and a deterministic run ID such as `cct_ingest__<batch_id>`, so a repeated call never starts a second run. `cct_load` is started only after approval.
- Does no heavy row processing: landing, transforming, loading and reconciling run in `databridge-jobs`.
- Batch status, approvals and audit entries change only here. The jobs engine asks for changes through the internal API; it never writes those tables.
- Uses the Django ORM and migrations; no raw SQL for the schema.

## Planned layout

```
config/               Django settings and URLs
apps/accounts/        users, roles, permissions
apps/sources/         sources, destinations, mappings
apps/batches/         batches, status machine, approvals, rejects, corrections
apps/records/         landing, staging, rejects, loaded models
apps/audit/           append-only audit log
apps/settings/        business settings editable in the console
apps/orchestration/   Airflow REST client, internal job API
openapi.yaml          the contract the frontend and jobs engine use
```

## The three repositories

| Repository | Owns | Stack |
| --- | --- | --- |
| `databridge-fe` | The console screens, the same look and flow as the cct-databridge console | React + TypeScript, Vite |
| `databridge-be` | Users, roles, sources, destinations, mappings, batches, approvals, settings, audit, the API | Python 3.12, Django + DRF, Django ORM, PostgreSQL |
| `databridge-jobs` | Running work: land, transform, load, reconcile, retries, every schedule, resume after failure | Apache Airflow 3 (Python DAGs), its own metadata database |

The repos depend on each other only through documented APIs (see `docs/architecture.md`, "Contracts between repos"). The full design is in `docs/architecture.md`; read it before any change.

## The reference repository: cct-databridge

`registry/cct-databridge` is a READ-ONLY reference: never edit, checkout, commit, stash or run git write commands in it. Read it only with file reads or `git -C cct-databridge show feature/server-etl-pipeline:<path>`. At the end of every task, run `git -C cct-databridge status --porcelain` and confirm it is unchanged.

## Ground rules (same in all three repos)

- cct-databridge is reference only (see above). Reuse its ideas, wording and rules; never import or copy its Node code as-is.
- Approval before any load, maker-checker, write-once landing rows and the append-only audit log are not configurable.
- Duplicates are checked within one file only, never against earlier batches or loaded records. The duplicate key is configured per source mapping. A file whose checksum matches an earlier upload is stopped.
- Every number, size, interval, retry count, pool size and retention period comes from configuration, with a documented default. Nothing is hardcoded.
- Secrets live only in `.env` files that are git-ignored, with `.env.example` committed. Never print secrets in logs.
- Every task must be safe to run twice (idempotent), and every long step saves a checkpoint so a retry continues where it stopped.
- The UI says "NSIPA Registry", never "NSR". Roles are Read Only, Operator and Platform Admin. Tables show 8 rows per page, newest first.
- Every phase ends with tests passing, a short report of what changed, and the cct-databridge status check.

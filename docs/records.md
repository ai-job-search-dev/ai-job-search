# Records database: operations and harness setup

The dashboard keeps its records in Cloudflare D1, its artifacts in R2, and its code and configuration in Git. This
page is the operator's guide: how a harness authenticates, which assumptions were verified and which still need a
runtime check, how to deploy the `stg` environment, and how to run the spikes and a restore drill.

Examples use placeholder values only (`dashboard.example.com`, `team.cloudflareaccess.com`, `acct`, `<vault>`). Real
records, hostnames, account ids and secrets never belong in this repository.

## What stores what

| Layer | Holds | Owner |
| --- | --- | --- |
| D1 (`job-search-data-<env>`) | Structured records: jobs, roles, the append-only events log, the artifact index, small key/value documents | OpenTofu creates it; migrations in `app/migrations/` shape it |
| R2 (`job-search-files-<env>`) | Artifact bytes (PDFs, documents); D1's `files` table is only the index | OpenTofu creates it; the Worker writes through the `FILES` binding |
| R2 (`job-search-backups-prd`) | Daily D1 SQL dumps (`backups/YYYY-MM-DD.sql`), 30-day lifecycle; the NAS copy is the long-lived history | The scheduled backup Workflow writes through the `BACKUPS` binding; TrueNAS Cloud Sync pulls a copy |
| Git | Code, schema, configuration, examples and documentation | This repository; real records stay in a private repository |

The Worker is the only writer. Access is the front door, and the Worker additionally accepts writes only from the
configured Access service token.

## Resolved platform constraints

| Constraint | Resolution | Confirmed |
| --- | --- | --- |
| Cloudflare plan | Free: 7-day D1 Time Travel, 100,000 Worker requests/day, 10 ms CPU/request, Workflows Free, unlimited static assets | 2026-12-08 |
| 1Password plan | Families: 1,000 service-account reads/day across the account; read once per session, never per tool call | 2026-12-08 |
| Zero Trust organization | Shared organization; `manage_org` stays `false` by default and organization-level settings are not modified | Design |

## Harness setup

A harness needs three things: the records URL, an Access credential, and the habit of not logging the credential.

### Plain environment

```bash
export RECORDS_URL=https://dashboard.example.com
export CF_ACCESS_CLIENT_ID=<client-id>
export CF_ACCESS_CLIENT_SECRET=<client-secret>
```

Keep these in the harness's secret store or a local, git-ignored file. Never commit them, and never echo them.

### 1Password Families

Keep the consumer credentials in their own vault, never in the deploy vault (`OP_VAULT_BOOTSTRAP`, default
`ai-job-search-bootstrap`), so an agent can never read the Cloudflare deploy token. `OP_VAULT_APP` names it
(default `ai-job-search`). After each apply, `cd app && mise run records-credentials` writes its one API Credential
item, `ai-job-search-records`, from the OpenTofu outputs and Cloudflare (creating the vault if it is missing):

| Field | Value | Exported as |
| --- | --- | --- |
| `hostname` | the dashboard hostname | `RECORDS_URL` (`https://` added) |
| `username` | the Access service token client ID | `CF_ACCESS_CLIENT_ID` |
| `credential` | the Access service token client secret | `CF_ACCESS_CLIENT_SECRET` |
| `valid from`, `expires` | the service token's dates | not exported |

Give the harness a read-only service account scoped to that vault only
(`op service-account create <name> --vault <vault>:read_items --raw`), then resolve once per session:

```bash
export OP_VAULT_APP=<vault>   # optional; default ai-job-search
export OP_SERVICE_ACCOUNT_TOKEN=<read-only service-account-token>
bash scripts/records-env.sh   # writes .session/records-env (git-ignored, mode 600)
. .session/records-env        # exports RECORDS_URL, CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET
```

`scripts/session-setup.sh` runs `scripts/records-env.sh` for you. A repository with its own session setup sources it
instead: `. scripts/records-env.sh && resolve_records_env "$root"`. It reads the item once. Never call `op read` per tool call: the Families plan allows 1,000
service-account reads per day across the whole account, and a busy agent can exhaust that.

### Remote and cloud harnesses

A remote harness cannot read your local vault. Two options:

1. **Allowlist the hostname** in the harness's network settings, then inject the Access headers as a network secret.
2. **Use a single `Authorization` header** when the proxy only supports one header:

```text
Authorization: {"cf-access-client-id":"<client-id>","cf-access-client-secret":"<client-secret>"}
```

The JSON keys are lowercase. This is exactly what `--single-header` in `scripts/spike_verify.mjs` sends. When a proxy
injects the headers for you (for example a cloud network secret), use `--no-auth-headers` so the script does not add a
second copy.

## Assumption register

`Verified` means checked against a primary source or confirmed platform constraint. `Unverified` / `Low risk` /
`Design rule` assumptions must be settled before exiting the named gate phase.

| ID | Assumption | Status | Evidence or test | Gate | Fallback if false |
| --- | --- | --- | --- | --- | --- |
| A1 | Workflows and Workflow `schedules` run on Workers Free | Verified | Workflows pricing FAQ, changelog 2026-06-02, limits page | - | A Worker Cron Trigger that calls the export |
| A2 | D1 `batch()` is one transaction | Verified | D1 `batch()` worker API docs | - | - |
| A3 | An append can check `expect_head_seq` and write events and the `roles` projection in one batch | Unverified | Spike S1 on `stg`: two writers race 100 times, and no invalid log results | Phase 0 exit | A `meta` row updated with `UPDATE ... WHERE head_seq = ?`, or a Durable Object that serializes writes |
| A4 | Each API request stays under 10 ms CPU on Workers Free, including JWT verification | Unverified | Spike S2: CPU metrics on `stg` for `/api/health`, a 100-row `GET /api/jobs` page, and a 50-row `POST /api/events` | Phase 0 exit | Smaller pages, or Workers Paid (owner decision) |
| A5 | Static assets do not count toward Worker requests | Verified | Workers static-assets billing docs | - | - |
| A6 | Polling fits the 100,000 requests a day | Design rule | Visible tab only, 10s interval backing off to 60s after 5 min unchanged | Phase 1 | A longer interval |
| A7 | Service-token JWT carries `common_name`; single-header mode exists; certificates rotate every 6 weeks | Verified | Cloudflare Access docs | - | - |
| A8 | OpenTofu provider 5.29.0 has every resource the design needs (D1, R2 lifecycle, Workflow with `schedules`, cron trigger, account token, `read_service_tokens_from_header`, `same_site_cookie_attribute`, `run_worker_first`) | Verified | Cloudflare provider 5.29.0 schema | - | - |
| A9 | OpenTofu can upload the bundled Worker code, including the Workflow class | Unverified | Spike S3: bundle with Wrangler, upload with OpenTofu, run on `stg` | Phase 0 exit | Wrangler deploys the code; OpenTofu keeps the resources |
| A10 | A 1Password service account can read one vault, read-only, on the owner's plan | Verified (1Password Families, 1,000 SA reads/day across account, 2026-12-08) | 1Password service-account rate limits; resolved once per session in `scripts/session-setup.sh` | Phase 0 | - |
| A11 | A Claude cloud session reaches the API through an allowlisted domain and a network secret in single-header mode | Unverified | Spike S4 from one cloud session | Phase 0 exit | Cloud sessions use the Remote Control fallback |
| A12 | The TrueNAS S3 credential works with a token for one bucket (`no_check_bucket`) | Unverified | Owner test on TrueNAS SCALE Cloud Sync | Phase 2 | A read-only token for all buckets, with the reason recorded |
| A13 | A new PDF shows within seconds of being written | Unverified | Measure compile time and PDF-written-to-shown in Phase 1 | Phase 1 exit | Record the real time and tune the upload |
| A14 | The git `post-commit` hook runs under every harness on Windows | Unverified, low risk | Commit from Claude Code and from OpenCode | Phase 1 | `docs:watch` and `records.py publish --all` |
| A15 | Upstream `report_data.load()` runs on a temporary root built from the API | Low risk | `build_report.py` already does this from the events log | Phase 5 | Show the upstream HTML in a sandboxed frame |
| A16 | The account is on Workers Free | Verified (Cloudflare Free, confirmed 2026-12-08) | 7-day Time Travel, 100,000 requests/day, 10 ms CPU/request | Phase 0 | Nothing: the design fits Free, and Paid only raises limits |

### Runtime spikes

| Spike | Assumption | Question | Command / check | Gate | Fallback |
| --- | --- | --- | --- | --- | --- |
| S1 | A3, A4 | Do two concurrent writes with the same `expect_head_seq` ever both win? | `node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s1 --iterations 100` | One 2xx + one 409 per pair; final head exact; no 5xx | `meta` row updated with `WHERE head_seq = ?`, or Durable Object |
| S2 | A4, A16 | What are the latency and Workers CPU profile under Free limits? | `node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s2 --iterations 20`, then check Workers dashboard CPU | Worker CPU < 10 ms per request | Smaller pages, pagination, or Workers Paid |
| S3 | A9 | Can OpenTofu upload the Wrangler bundle, including the Workflow class? | `mise run plan-stg && mise run apply-stg --confirm-apply` (with Workflow binding in Phase 2) | Worker serves `/api/health` and scheduled Workflow runs | Wrangler deploys code; OpenTofu keeps resources |
| S4 | A7, A11 | Does a remote/cloud session in single-header `Authorization` JSON mode behave identically? | `node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s1 --iterations 5 --single-header` (and `--no-auth-headers` via proxy) | Same invariants as S1 | Inject two headers separately or use Remote Control |

## Backup & recovery

In `prd` the dashboard Worker runs a scheduled Cloudflare Workflow (`job-search-d1-backup-prd`, cron `0 4 * * *` —
04:00 UTC daily) that exports the D1 database through the Cloudflare API and stores the SQL dump in the separate
`job-search-backups-prd` R2 bucket at `backups/YYYY-MM-DD.sql`, with the dump's SHA-256 in the object metadata. Each
run records `{key, date, completed_at, sha256, size, bookmark}` in D1 (`kv` namespace `system`, key `last_backup`),
which `GET /api/backup-status` reports; a backup older than 48 hours is stale. OpenTofu applies a 30-day lifecycle
to `backups/` objects in that bucket, so the R2 copy is a rolling month of dumps — the long-lived history is the
off-site copy below. `python3 tools/records.py status` prints a warning when the last backup is stale.

The pack bucket (`job-search-files-prd`) is deliberately excluded from backups: its contents are rebuildable from
git with `records.py publish --all`, so backing it up would copy data that is already safe elsewhere.

### TrueNAS SCALE Cloud Sync (off-site copy of the dumps)

Copy `job-search-backups-prd` to a NAS with TrueNAS SCALE Cloud Sync (rclone under the hood):

- **S3 credential**: create a dedicated credential for the task. Turn region detection off and use the endpoint
  `https://<account-id>.r2.cloudflarestorage.com` (the account id is a placeholder here — read the real one from
  your Cloudflare account, never commit it). Use an **R2 Object Read-only** API token scoped to the single bucket
  `job-search-backups-prd`. Never use a token that can write to R2 for a pull-only task.
- **Assumption A12 caveat**: rclone needs `no_check_bucket = true` for single-bucket object-level tokens (the
  register's A12 row). If the TrueNAS SCALE Cloud Sync form does not expose `no_check_bucket`, set up the
  credential with a read-only token across all buckets instead, and record that fallback in the assumption
  register with the reason — do not quietly widen the token without noting why.
- **Task**: direction `PULL`, transfer mode `COPY` (never `SYNC`, so the 30-day R2 lifecycle deletion can never
  delete historical dumps from the NAS), source path `backups/`, scheduled daily about 2 hours after the 04:00 UTC
  Workflow (around 06:00 UTC, after that day's dump has landed). Point it at a dedicated dataset and give that
  dataset periodic ZFS snapshots, so a bad copy can be rolled back on the NAS itself.
- Check the task after the first run: the day's `backups/YYYY-MM-DD.sql` should appear in the destination dataset
  with the same size as in R2. `python3 tools/records.py status` (which warns on a stale backup) is the quick
  health check on the Cloudflare side; the NAS copy is verified by the restore drill below.

## Phase 0 deployment and spike runbook

### 1. Deploy `stg` (optional)

`prd` is the default environment for day-to-day use. Nothing for `stg` is created unless `--env stg` is run; `stg`
isolates concurrency spikes, D1 restore drills, schema migrations, and dummy-data-seeded CI previews from production records.

```bash
cd app
mise install
mise run preflight              # names every missing setting or token permission
mise run plan-stg               # read-only plan, separate stg state key
mise run apply-stg --confirm-apply
```

`stg` and `prd` have separate state keys and plan files (`ai-job-search/stg.tfstate`, `infra/dashboard-stg.tfplan`).
Resource names carry the environment (`job-search-data-stg`, `job-search-files-stg`, `ai-job-search-records-stg`).

### 2. Apply the schema

```bash
# Local first, then the deployed database:
npx wrangler d1 migrations apply job-search-data-stg --local
npx wrangler d1 migrations apply job-search-data-stg --remote
```

### 2b. Seed dummy data into `stg` (optional)

After applying the `stg` migrations, populate a dummy-data `stg` environment from the fictional example events so the dashboard shows populated jobs, roles, events, and `global/report.json`:

```bash
# Point the CLI at the stg dashboard (with its Access service token), then seed:
export RECORDS_URL=https://<stg-dashboard-host>
cd app && mise run seed-demo
```

`seed-demo` is idempotent for events (it imports only into an empty log) and always regenerates and publishes the report. Never run it against `prd`.

### 3. Store the service token for consumers

```bash
cd app && mise run records-credentials-stg   # prd: mise run records-credentials
```

It reads the service token from the encrypted OpenTofu state and writes the API Credential item `ai-job-search-records`
to the app vault `OP_VAULT_APP` (see "1Password Families" above). Harnesses then get `CF_ACCESS_CLIENT_SECRET` from
`scripts/records-env.sh`. Never paste the secret into a chat, a log or a tracked file.

### 4. Check health

```bash
curl -sS -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" \
  "$RECORDS_URL/api/health"
```

Expect `{"ok":true,"schema_version":1,...}`. Anonymous requests to both `/` and `/api/health` must be blocked by Access.

### 5. Run the spikes

```bash
node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s2 --iterations 20
node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s1 --iterations 100
node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s1 --iterations 5 --single-header
node scripts/spike_verify.mjs --url "$RECORDS_URL" --mode s1 --iterations 5 --no-auth-headers   # proxy injection
```

S1 needs `/api/events`, which arrives with the records API (Phase 4); until then it exits with a clear 404 message.
S2 measures `/api/health` now and marks `/api/jobs` and `POST /api/events` as not available yet.

### 6. Restore drill (S3)

```bash
# Save a bookmark and an export before changing anything.
npx wrangler d1 time-travel info job-search-data-stg --remote
npx wrangler d1 export job-search-data-stg --remote --output d1-backup.sql

# Restore into a scratch database (preferred) or the stg database:
npx wrangler d1 create job-search-data-restore
npx wrangler d1 execute job-search-data-restore --remote --file d1-backup.sql
# Or, from Time Travel:
npx wrangler d1 time-travel restore job-search-data-stg --remote --bookmark=<bookmark>
```

### S3 restore drill into `job-search-data-stg`

Quarterly (see the checklist below), prove the off-site copy restores by replaying a NAS/R2 dump into the `stg`
database — never over `prd` — and comparing the two environments:

```bash
# 1. Fetch the latest dump from the backups bucket / NAS copy and apply it to stg:
npx wrangler d1 execute job-search-data-stg --remote --file backups/YYYY-MM-DD.sql

# 2. Point the CLI at prd as primary and compare against the restored stg API:
export RECORDS_URL=https://<prd-dashboard-host>
export STG_URL=https://<stg-dashboard-host>
python3 tools/records.py status --compare "$STG_URL"
```

Expect exit code 0 and `compare: match` (same schema version, files count and per-file digests, and the same
events/jobs/roles counts where those endpoints exist). A mismatch exits 1 and prints each diff; investigate before
treating the backup as trustworthy. Record the date, duration and result below.

## Phase 1 latency measurement table (template)

Fill one row per operation per run. `Compile time` and `PDF written to shown` are user-facing measures from the report
build; the rest come from the API probes. CPU time comes from the Cloudflare Workers dashboard, not from the client.

| Date | Operation | Samples | p50 (ms) | p95 (ms) | max (ms) | Worker CPU (ms) | Compile time (ms) | PDF written to shown (ms) | Gate | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| | GET /api/health | | | | | | n/a | n/a | CPU < 10 ms | |
| | GET /api/jobs?limit=100 | | | | | | n/a | n/a | CPU < 10 ms | |
| | POST /api/events | | | | | | n/a | n/a | CPU < 10 ms | |
| | Report build | | | | | n/a | | | Compile time recorded | |
| | PDF render | | | | | n/a | | | Time to "PDF written to" recorded | |

## Restore drill checklist

- [ ] Record the current Time Travel bookmark and take an export.
- [ ] Restore into a scratch D1 database, never over `prd`.
- [ ] Compare table row counts with the source.
- [ ] Confirm `/api/health` reports the expected `schema_version`.
- [ ] Spot-check artifact hashes in R2 against the `files` index.
- [ ] Record date, duration and result in this file.
- [ ] Delete the scratch database and any local export.
- [ ] Repeat at least once a quarter.

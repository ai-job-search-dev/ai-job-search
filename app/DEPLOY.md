# Deploying the dashboard

Design: [Secrets Management](docs/design/secrets-management.md) (environment variables or 1Password) and [Dashboard data pipeline](docs/design/data-pipeline.md).

Everything runs in GitHub Actions (`.github/workflows/deploy-dashboard.yml`); you press nothing after setup. **Deploys are off until the repository variable `DASHBOARD_DEPLOY` is `true`.** Without it (a public fork, or a repo with no Cloudflare account yet) the workflow only validates: `tofu fmt`/`validate`, the node tests, and a build of the site from the sample data. It reads no secret.

| When | What runs | Changes anything? |
| --- | --- | --- |
| `DASHBOARD_DEPLOY` not `true`, or no deploy settings at all | tests, `tofu fmt`/`validate`, a site build from sample data; the job summary says how to turn deploys on | No, and the check stays green |
| Pull request (same repo, deploys on) | the same, a site build from the real data, preflight, **`tofu plan`** posted as a PR comment for every commit that changes `app/`, `tools/build_report.py`, `tracker/` or the workflow | No. Creates nothing, not even the state bucket |
| Fork or Dependabot PR | tests, `tofu fmt`/`validate` only (GitHub withholds secrets from them) | No |
| Push to `master` (deploys on) | the same, then **apply** if the repository variable `DEPLOY_AUTO_APPLY` is `true`; otherwise plan only | Only with auto-apply on |
| Manual run (Actions, *Dashboard*) | mode `plan` or `apply` (plans, then applies that plan) | Only in `apply` |

Safeguards: apply refuses any plan that deletes or replaces a resource, the deployed page and `/api/health` are probed afterwards and the run fails unless Access blocks anonymous requests to both, and the hostname and emails are replaced in the PR comment and summary. GitHub Free private repositories have no required-reviewer gate for environments, so the approval step is: read the PR comment, merge, and keep `DEPLOY_AUTO_APPLY` off until you trust it.

## Set up (any starting point)

1. **Token.** Open [this pre-filled link](https://dash.cloudflare.com/profile/api-tokens?permissionGroupKeys=%5B%7B%22key%22%3A%22workers_scripts%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22workers_r2%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22d1%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22access%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22access_acct%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22workers_routes%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22dns%22%2C%22type%22%3A%22edit%22%7D%2C%7B%22key%22%3A%22zone%22%2C%22type%22%3A%22read%22%7D%5D&accountId=%2A&zoneId=all&name=ai-job-search-dashboard-deploy). It fills eight of the nine permissions in the table below; add **Account, Access: Service Tokens, Edit** by hand (no link key for it is documented, and Cloudflare silently drops keys it does not recognize). Check all nine are listed, Continue, Create Token, copy it.
2. **Settings (once per deployment).** `cd app && mise install && mise run setup` (flags: `--source env|1password --vault V --hostname H --emails E`; anything missing is asked, secrets hidden). `env` stores the settings as GitHub secrets; `1password` stores them in a vault and sets `OP_VAULT_BOOTSTRAP`. Either way setup also generates the OpenTofu state encryption key, and switching later with another run removes the old source. Details: [Secrets Management](docs/design/secrets-management.md).

   Setup also adds a guest sign-in alias `job-search-guest@<your zone>` (zone looked up from the hostname; change the part before the `@` with `--guest-local`, or pass an empty value to skip). Access emails a one-time PIN to allowed addresses, so add a Cloudflare Email Routing route (domain, Email, Email Routing, Routes) forwarding the alias to your inbox; you pass the PIN on.
3. **Turn deploys on.** Set the repository variable `DASHBOARD_DEPLOY` to `true`, then open a PR (or run *Dashboard* manually, mode `plan`). If anything is missing or the token lacks a permission, the run fails with a list naming each item and a link to where to set it; fix and re-run. When it is green, read the plan, then merge (with auto-apply on) or run mode `apply`.

Only if the preflight says so: enable **R2** (Dashboard, R2 Object Storage, free plan) or **Zero Trust** (Dashboard, Zero Trust, Free plan). Both are dashboard-only sign-ups and may ask for a payment method; neither is charged within free limits. Other things that cannot be automated: minting the first token and moving a domain's nameservers to Cloudflare.

## Deploying from a repository that holds the records

The public fork never sees real records. A private repository that has them calls the composite action `.github/actions/dashboard` from a small workflow of its own (path-filtered to the records, plus a manual run), so the logs, the data and the settings stay private while all of the build and deploy logic stays here:

```yaml
jobs:
  dashboard:
    runs-on: ubuntu-26.04
    steps:
      - uses: actions/checkout@<sha> # records, no credentials kept
        with: { persist-credentials: false }
      - uses: dbensmith/ai-job-search-dashboard/.github/actions/dashboard@<sha> # master
        with:
          data-dir: .
          cloud: ${{ vars.DASHBOARD_DEPLOY == 'true' }}
          mode: plan
          # op-vault / cloudflare-api-token / tf-encryption / hostname / allowed-emails, as in deploy-dashboard.yml
```

The action reads `tracker/events.csv` and `documents/applications/` under `data-dir` (the root `job_search_tracker.csv` that upstream's report reads is derived from the log), builds `site/` and runs the same preflight, plan and apply as this repo's own workflow. Without `data-dir` it builds the demo from `tracker/examples/events.csv`. It fails if `data-dir` is set and the calling repository is not private.

## Local development (mise)

CI runs the same `mise` tasks you can run on a dev box, in a container, or in an agent sandbox such as Claude Code, so they cannot drift. Tools are pinned in `app/mise.toml` (Node, OpenTofu, the 1Password CLI; checksums in `mise.lock`; wrangler is pinned by `package-lock.json`).

```
# one time: install mise (https://mise.jdx.dev), then
cd app
mise trust && mise install
mise run check                    # tofu fmt + validate + unit tests: no credentials, no Cloudflare
```

The tasks that talk to Cloudflare read the settings from `app/.env` (or the environment), or from 1Password when `OP_VAULT_BOOTSTRAP` is set; see [Secrets Management](docs/design/secrets-management.md). Values are never printed. The plan and apply tasks build `dist/entry.js` themselves with `npm run bundle` (wrangler dry run), so no site build is needed first; `mise run site` still builds the static report used by the public demo.

| Task | Same as CI step | Needs | Changes anything? |
| --- | --- | --- | --- |
| `mise run check` (`fmt`, `validate`, `test`) | tofu fmt/validate, unit tests | nothing; first `install`/`validate` download packages once | No |
| `mise run bundle` | Build the Worker bundle | nothing | Writes `dist/` |
| `mise run site` | Build the static site | Python | Writes `site/` |
| `mise run settings` | | nothing | No: shows the source and which names are set |
| `mise run preflight` (`preflight-names`, `preflight-token`) | Preflight | the three settings; the token step calls Cloudflare | No, read-only |
| `mise run plan` | PR dry run | the three settings, Cloudflare reachable | No: nothing created, not even the state bucket |
| `mise run plan-save` | manual `plan` | same | Creates only the empty state bucket, saves the plan |
| `mise run apply --confirm-apply` | manual `apply` / auto-apply | same | **Yes.** Refuses without the flag. Plan, then apply |
| `mise run plan-stg` / `plan-save-stg` / `apply-stg --confirm-apply` | same, for the `stg` environment | same | Same as their `prd` counterparts, in separate state |

Agent sandbox note: `mise run check` works with no secrets and no Cloudflare access, so an agent can verify any change. Everything else needs the token and outbound HTTPS to `api.cloudflare.com` (and the R2 endpoint for state). Do not hand an agent the token if it should not be able to apply, because the token itself can change Cloudflare; the `--confirm-apply` flag is a guard against accidents, not a permission boundary. In 1Password mode, give the sandbox `OP_VAULT_BOOTSTRAP` and its own read-only service account token as `OP_SERVICE_ACCOUNT_TOKEN`.

Updating tools: Renovate bumps the tool versions in `mise.toml` and their checksums in `mise.lock` (via its mise manager), and the mise binary version in the root `.mise-version` (via a custom manager). Both mise-action steps and `scripts/session-setup.sh` read that one file, so a bump never has to edit a workflow. By hand: change a tool version in `mise.toml` and run `mise lock`, or edit `.mise-version`.

## Environments and records operations

`--env stg` (or `prd`, the default) selects a separate OpenTofu state key (`ai-job-search/stg.tfstate`), plan file (`infra/dashboard-stg.tfplan`), Worker script name (`ai-job-search-dashboard-stg`), and resource names (`job-search-data-stg`, `job-search-files-stg`, `ai-job-search-records-stg`). Both environments can share one account and one Zero Trust team.

```bash
cd app
mise run plan-stg                       # read-only plan
mise run apply-stg --confirm-apply       # plan, then apply that plan

# Apply the records schema to the stg D1 database (needs a D1-capable token):
npx wrangler d1 migrations apply job-search-data-stg --remote

# Store the records API consumer credentials (service token, hostname, dates) in the app vault OP_VAULT_APP:
mise run records-credentials-stg
```

`records-credentials` (prd) and `records-credentials-stg` read the service token from the encrypted state and write the API Credential item `ai-job-search-records` to the 1Password vault `OP_VAULT_APP` (default `ai-job-search`, created if missing; it must differ from `OP_VAULT_BOOTSTRAP`). The secret never prints. Remember that 1Password Families allows 1,000 service-account reads per day across the account (read once per session, never per tool call). Setup for harnesses, spikes S1-S4, D1 restore drills and the assumption register: [docs/records.md](../docs/records.md).

### Daily D1 backups (prd)

In `prd` (or wherever `enable_backups` is true) OpenTofu also creates the `job-search-backups-prd` R2 bucket with a 30-day lifecycle on `backups/` objects, and the scheduled Workflow `job-search-d1-backup-prd` (cron `0 4 * * *`, 04:00 UTC). Each run exports the D1 database through the Cloudflare API, stores the SQL dump at `backups/YYYY-MM-DD.sql` with its SHA-256 in the object metadata, and records the result where `GET /api/backup-status` reads it.

The Workflow needs an **export-only** Cloudflare API token (D1 database export/read for the account; no edit, no other products). Store it as the optional secret `CLOUDFLARE_D1_EXPORT_TOKEN` (a GitHub secret in CI, or a field of the 1Password item in `OP_VAULT_BOOTSTRAP` mode); `deploy.mjs` forwards it to OpenTofu as `TF_VAR_d1_export_token` and never logs it. When it is unset the bucket, lifecycle and Workflow are still created, but the Worker has no `CF_D1_EXPORT_TOKEN` binding and each scheduled run fails loudly until the token is set and the stack is re-applied. Off-site copying of the dumps (TrueNAS Cloud Sync) is documented in [docs/records.md](../docs/records.md).

## Which scenario am I in?

| You have | What happens |
| --- | --- |
| New GitHub repo, new Cloudflare account (domain added) | Creates the state bucket, Zero Trust team (named after the zone, or `CLOUDFLARE_ACCESS_TEAM_NAME`), Access policy and application, Worker and custom domain |
| Zero Trust team already exists | Reused as is, never modified |
| A DNS record already exists for the hostname | Preflight warns. Delete that record (or pick another hostname) before applying, or the custom-domain step fails |
| Token missing a permission, R2 or Zero Trust not enabled | Preflight fails before anything runs and names the permission |
| Keeping all settings in 1Password | See [Secrets Management](docs/design/secrets-management.md). Only `OP_SERVICE_ACCOUNT_TOKEN` is stored in GitHub |
| Not using Actions | Run the same tasks locally with mise, see *Local development* |

Optional repository variables: `CLOUDFLARE_ACCOUNT_ID` (default: the account that owns the zone), `CLOUDFLARE_ACCESS_TEAM_NAME` (only used when the account has no Zero Trust team; must be unused across Cloudflare), `CLOUDFLARE_D1_EXPORT_TOKEN` (optional secret; see *Daily D1 backups* below).

## State encryption

State and plans are always encrypted client-side (OpenTofu reads `TF_ENCRYPTION`: PBKDF2 passphrase, AES-GCM, enforced), since R2 has no customer-managed keys. Setup generates the key once and keeps it on re-runs and when switching methods. Losing it loses the state; re-import the resources with `tofu import`.

### Token permissions to confirm in step 1

The link pre-fills eight; add Access: Service Tokens by hand. Workflows has no permission of its own: its API accepts Workers Scripts: Edit.

| # | Scope | Permission |
| --- | --- | --- |
| 1 | Account | Workers Scripts: Edit (also covers Workflows) |
| 2 | Account | Workers R2 Storage: Edit |
| 3 | Account | D1: Edit |
| 4 | Account | Access: Apps and Policies: Edit |
| 5 | Account | Access: Service Tokens: Edit |
| 6 | Account | Access: Organizations, Identity Providers, and Groups: Edit |
| 7 | Zone | Workers Routes: Edit |
| 8 | Zone | DNS: Edit |
| 9 | Zone | Zone: Read |

You may narrow the token to your one account and the one zone on the same screen.

### What the deploy creates for you

| Thing | Created by |
| --- | --- |
| Cloudflare account id, Zero Trust team name | read from the hostname's zone (no setting needed) |
| R2 bucket for OpenTofu state | OpenTofu bootstrap stack (`infra/bootstrap`), applied only when the bucket is missing; its state then moves into that bucket, and state is locked with a lock file (`use_lockfile`) |
| The bucket's S3 credentials | derived from the token |
| D1 records database, R2 files bucket, Access service token | OpenTofu (`infra/main.tf`, provider pinned) |
| R2 backups bucket (`job-search-backups-prd`), its 30-day lifecycle, and the scheduled daily D1 backup Workflow (`job-search-d1-backup-prd`) | OpenTofu (`infra/main.tf`, prd by default; `enable_backups` overrides) |
| Zero Trust team (if none), Access policies and application, the Worker with `app/web` assets, its custom domain | OpenTofu (`infra/main.tf`, provider pinned) |
| `site/` (the public demo and PR preview) | `python tools/build_report.py` |

## Free plan notes

Everything fits the Cloudflare free tier: Workers static assets (free and unlimited requests), Access (up to 50 users), a custom domain on a free zone, R2 (10 GB).

## Rollback

Revert the commit and apply; OpenTofu owns the Worker, so a dashboard change is undone by the next apply. The data lives in the tracker CSV files, never in Cloudflare.

## What was and wasn't tested

`deploy.mjs` (preflight, bootstrap, dry run, destroy guard, redaction, the missing-page guard, the dual page/API Access probe, `--env stg`, and the spike helpers) is unit-tested with a fake Cloudflare API, `tofu` and `wrangler`. `infra/main.tf` and `infra/bootstrap/main.tf` pass `tofu fmt` and `tofu validate`, with and without `dist/entry.js`. Not tested, because nothing here has Cloudflare credentials: the workflow against a real account, the PR comment step, the token link, the R2 backend and the bootstrap's state migration, the Zero Trust organization against a live account, the Worker upload, the D1/R2/Access resources against a live account, and the `op` calls. The first PR run is the real check; failures name the step and the setting.

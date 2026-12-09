# Every Cloudflare resource of the dashboard: the D1 records database, the R2 files bucket, Access (allowed people and
# the service token the record writers use), the Worker that serves app/web as assets plus the records API, and its
# custom domain. Authenticate with CLOUDFLARE_API_TOKEN in the environment; it is never stored in state.
terraform {
  required_version = ">= 1.10"
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "5.29.0"
    }
  }
}

# State lives in an R2 bucket (S3-compatible) so any runner can plan and apply. The bucket comes from
# -backend-config=bucket=..., the endpoint from AWS_ENDPOINT_URL_S3 and the credentials from AWS_ACCESS_KEY_ID /
# AWS_SECRET_ACCESS_KEY; deploy.mjs creates the bucket and derives the credentials from the Cloudflare API token.
# It holds resource ids (the state is still encrypted client-side, see TF_ENCRYPTION).
terraform {
  backend "s3" {
    key                         = "ai-job-search/terraform.tfstate"
    region                      = "auto"
    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true
    use_path_style              = true
    # Locking: a lock file next to the state, written with a conditional PUT (If-None-Match), which R2 supports.
    use_lockfile = true
  }
}

provider "cloudflare" {}

variable "env" {
  type        = string
  default     = "prd"
  description = "Deployment environment; selects resource names and the Worker script name"

  validation {
    condition     = contains(["stg", "prd"], var.env)
    error_message = "env must be stg or prd."
  }
}

variable "account_id" {
  type = string
}

variable "hostname" {
  type        = string
  description = "Public hostname of the app, for example dashboard.example.com"
}

variable "manage_org" {
  type        = bool
  default     = false
  description = "Create the Zero Trust organization (only when the account has none)"
}

variable "team_name" {
  type    = string
  default = ""
}

variable "team_domain" {
  type        = string
  default     = ""
  description = "Existing team domain when this configuration does not manage the organization"
}

variable "allowed_emails" {
  type        = list(string)
  description = "People Access lets through"
}

variable "zone_id" {
  type        = string
  description = "Zone that holds the hostname (deploy.mjs finds it)"
}

variable "web_dir" {
  type        = string
  default     = "../web"
  description = "The dashboard page served as Worker assets (app/web), relative to infra/"
}

variable "worker_bundle" {
  type        = string
  default     = "../dist/entry.js"
  description = "The Worker bundle built by `npm run bundle` (app/dist/entry.js), relative to infra/"
}

variable "enable_backups" {
  type        = bool
  default     = null
  description = "Create the daily D1 backup bucket, lifecycle and scheduled Workflow (default: prd only)"
}

variable "d1_export_token" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Export-only Cloudflare API token for the daily D1 backup Workflow"
}

variable "compatibility_date" {
  type        = string
  description = "Workers runtime date; deploy.mjs reads it from wrangler.toml so local dev and production match"
}

locals {
  is_prd          = var.env == "prd"
  backups_enabled = var.enable_backups != null ? var.enable_backups : local.is_prd
  script_name     = local.is_prd ? "ai-job-search-dashboard" : "ai-job-search-dashboard-${var.env}"
  label           = local.is_prd ? "" : " (${var.env})"
  team_domain     = var.manage_org ? cloudflare_zero_trust_organization.org[0].auth_domain : var.team_domain
}

# The records live in D1; artifacts live in R2. Both are named <purpose>-<env> and protected from deletion: a
# mistaken apply must not drop the records.
resource "cloudflare_d1_database" "data" {
  account_id = var.account_id
  name       = "job-search-data-${var.env}"

  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_r2_bucket" "files" {
  account_id = var.account_id
  name       = "job-search-files-${var.env}"

  lifecycle {
    prevent_destroy = true
  }
}

# Daily D1 SQL dumps land here (prd by default). Kept separate from the pack
# bucket so an off-site copy (TrueNAS Cloud Sync, docs/records.md) can use a
# read-only token scoped to dumps only; the pack bucket is rebuildable from git.
resource "cloudflare_r2_bucket" "backups" {
  count      = local.backups_enabled ? 1 : 0
  account_id = var.account_id
  name       = "job-search-backups-${var.env}"

  lifecycle {
    prevent_destroy = true
  }
}

# Dumps expire after 30 days in R2; the archival copy on the NAS is the
# long-lived history. Abandoned multipart uploads are cleaned up after 7 days.
resource "cloudflare_r2_bucket_lifecycle" "backups" {
  count       = local.backups_enabled ? 1 : 0
  account_id  = var.account_id
  bucket_name = cloudflare_r2_bucket.backups[0].name

  rules = [{
    id      = "expire-daily-d1-dumps-30d"
    enabled = true
    conditions = {
      prefix = "backups/"
    }
    delete_objects_transition = {
      condition = { type = "Age", max_age = 2592000 }
    }
    abort_multipart_uploads_transition = {
      condition = { type = "Age", max_age = 604800 }
    }
  }]
}

# The service token that record writers (harnesses, the CLI) use. Access verifies it like any other login; the
# Worker additionally checks that writes come from this token's client id.
resource "cloudflare_zero_trust_access_service_token" "records" {
  account_id = var.account_id
  name       = "ai-job-search-records-${var.env}"
  duration   = "8760h"
}

# Zero Trust must exist before Access applications. Created here only when the account has no team yet; once
# created it stays managed (deploy.mjs keeps manage_org true while it is in state) and cannot be destroyed by accident.
resource "cloudflare_zero_trust_organization" "org" {
  count       = var.manage_org ? 1 : 0
  account_id  = var.account_id
  name        = var.team_name
  auth_domain = "${var.team_name}.cloudflareaccess.com"

  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_zero_trust_access_policy" "allow" {
  account_id = var.account_id
  name       = "AI job search dashboard: allowed people${local.label}"
  decision   = "allow"
  include = [for e in var.allowed_emails : {
    email = { email = e }
  }]
}

resource "cloudflare_zero_trust_access_policy" "service_token" {
  account_id = var.account_id
  name       = "AI job search dashboard: service token${local.label}"
  decision   = "non_identity"
  include = [{
    service_token = { token_id = cloudflare_zero_trust_access_service_token.records.id }
  }]
}

resource "cloudflare_zero_trust_access_application" "dashboard" {
  account_id                      = var.account_id
  name                            = "AI job search dashboard${local.label}"
  domain                          = var.hostname
  type                            = "self_hosted"
  session_duration                = "24h"
  same_site_cookie_attribute      = "lax"
  read_service_tokens_from_header = "Authorization"
  policies = [{
    id         = cloudflare_zero_trust_access_policy.allow.id
    precedence = 1
    }, {
    id         = cloudflare_zero_trust_access_policy.service_token.id
    precedence = 2
  }]
  depends_on = [cloudflare_zero_trust_organization.org]
}

# The Worker serves app/web as assets and answers /api/* itself. The bundle is built by `npm run bundle`; when it has not
# been built yet (CI runs `tofu validate` without bundling) a 503 stub is used so validate still succeeds.
resource "cloudflare_workers_script" "dashboard" {
  account_id         = var.account_id
  script_name        = local.script_name
  main_module        = "entry.js"
  content            = fileexists("${path.module}/${var.worker_bundle}") ? file("${path.module}/${var.worker_bundle}") : "export default { fetch: () => new Response('Not bundled', { status: 503 }) };"
  compatibility_date = var.compatibility_date

  assets = {
    directory = "${path.module}/${var.web_dir}"
    config = {
      run_worker_first = ["/api/*"]
    }
  }

  # Backup bindings are conditional (concat) so stg without backups, and a prd
  # deploy before the export-only token is minted, still validate and apply.
  # The Workflow binding passes the workflow name as a plain string: referring
  # to cloudflare_workflow.d1_backup.workflow_name here would be circular,
  # because that resource's script_name depends on this script.
  bindings = concat(
    [
      { type = "assets", name = "ASSETS" },
      { type = "d1", name = "DB", id = cloudflare_d1_database.data.id },
      { type = "r2_bucket", name = "FILES", bucket_name = cloudflare_r2_bucket.files.name },
      { type = "plain_text", name = "CF_ACCESS_TEAM_DOMAIN", text = local.team_domain },
      { type = "plain_text", name = "CF_ACCESS_AUD", text = cloudflare_zero_trust_access_application.dashboard.aud },
      { type = "plain_text", name = "CF_ACCESS_SERVICE_TOKEN_CLIENT_ID", text = cloudflare_zero_trust_access_service_token.records.client_id },
    ],
    local.backups_enabled ? [
      { type = "r2_bucket", name = "BACKUPS", bucket_name = cloudflare_r2_bucket.backups[0].name },
      { type = "workflow", name = "D1_BACKUP_WORKFLOW", workflow_name = "job-search-d1-backup-${var.env}", class_name = "D1BackupWorkflow" },
      { type = "plain_text", name = "CF_ACCOUNT_ID", text = var.account_id },
      { type = "plain_text", name = "CF_D1_DATABASE_ID", text = cloudflare_d1_database.data.id },
    ] : [],
    local.backups_enabled && var.d1_export_token != "" ? [
      { type = "secret_text", name = "CF_D1_EXPORT_TOKEN", text = var.d1_export_token },
    ] : [],
  )
}

# The daily backup Workflow (04:00 UTC). Runs the D1BackupWorkflow class from
# the dashboard script; the class exports a SQL dump to the backups bucket.
resource "cloudflare_workflow" "d1_backup" {
  count         = local.backups_enabled ? 1 : 0
  account_id    = var.account_id
  workflow_name = "job-search-d1-backup-${var.env}"
  script_name   = cloudflare_workers_script.dashboard.script_name
  class_name    = "D1BackupWorkflow"

  schedules = [{
    cron = "0 4 * * *"
  }]
}

# Only reachable on the custom domain, which sits behind Access: no workers.dev URL and no preview URLs.
resource "cloudflare_workers_script_subdomain" "dashboard" {
  account_id       = var.account_id
  script_name      = cloudflare_workers_script.dashboard.script_name
  enabled          = false
  previews_enabled = false
}

resource "cloudflare_workers_custom_domain" "dashboard" {
  account_id = var.account_id
  zone_id    = var.zone_id
  hostname   = var.hostname
  service    = cloudflare_workers_script.dashboard.script_name
  # Access protects the hostname before the Worker answers on it.
  depends_on = [cloudflare_zero_trust_access_application.dashboard]
}

output "team_domain" {
  value = local.team_domain
}

output "access_aud" {
  value = cloudflare_zero_trust_access_application.dashboard.aud
}

output "d1_database_id" {
  value = cloudflare_d1_database.data.id
}

output "d1_database_name" {
  value = cloudflare_d1_database.data.name
}

output "files_bucket_name" {
  value = cloudflare_r2_bucket.files.name
}

output "backups_bucket_name" {
  value = local.backups_enabled ? cloudflare_r2_bucket.backups[0].name : null
}

output "backup_workflow_name" {
  value = local.backups_enabled ? cloudflare_workflow.d1_backup[0].workflow_name : null
}

output "service_token_client_id" {
  value = cloudflare_zero_trust_access_service_token.records.client_id
}

output "service_token_client_secret" {
  value     = cloudflare_zero_trust_access_service_token.records.client_secret
  sensitive = true
}

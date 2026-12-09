#!/usr/bin/env bash
# Records API consumer credentials, resolved once per session from 1Password (docs/records.md, "1Password").
#   bash scripts/records-env.sh          # writes .session/records-env (mode 600), then: . .session/records-env
#   . scripts/records-env.sh && resolve_records_env "$root"   # from another setup script
# Reads the API Credential item ai-job-search-records in the vault OP_VAULT_APP (default ai-job-search), which is
# kept apart from the deploy vault OP_VAULT_BOOTSTRAP so an agent never sees the deploy token:
#   hostname -> RECORDS_URL (https:// added), username -> CF_ACCESS_CLIENT_ID, credential -> CF_ACCESS_CLIENT_SECRET.
# Runs only with OP_SERVICE_ACCOUNT_TOKEN set (a read-only service account scoped to that vault), and only when
# CF_ACCESS_CLIENT_ID is not already set. One `op item get` per session: never call op per tool call (Families
# plans allow 1,000 service-account reads a day). Never prints secret values, and never fails the caller when
# offline or when the item does not exist yet. `mise run records-credentials` (app/) writes the item.
resolve_records_env() {
  local root="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
  [ -n "${OP_SERVICE_ACCOUNT_TOKEN:-}" ] || return 0
  local vault="${OP_VAULT_APP:-ai-job-search}"
  command -v op >/dev/null 2>&1 || return 0
  [ -z "${CF_ACCESS_CLIENT_ID:-}" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  mkdir -p "$root/.session" 2>/dev/null || return 0
  local item_json tmp_env
  item_json=$(op item get "ai-job-search-records" --vault "$vault" --format json 2>/dev/null) || return 0
  [ -n "$item_json" ] || return 0
  tmp_env="$root/.session/records-env.tmp.$$"
  (
    umask 077
    printf '%s' "$item_json" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
mapping = {"hostname": "RECORDS_URL", "username": "CF_ACCESS_CLIENT_ID", "credential": "CF_ACCESS_CLIENT_SECRET"}
found = {}
def scan(fields):
    if not isinstance(fields, list):
        return
    for field in fields:
        if not isinstance(field, dict):
            continue
        for key in ("label", "id", "name"):
            value = field.get(key)
            if isinstance(value, str) and value.lower() in mapping and field.get("value"):
                env_name = mapping[value.lower()]
                if env_name not in found:
                    v = str(field["value"]).strip()
                    if env_name == "RECORDS_URL" and "://" not in v:
                        v = "https://" + v
                    found[env_name] = v
        if isinstance(field.get("fields"), list):
            scan(field["fields"])
if isinstance(data, dict):
    scan(data.get("fields"))
    for section in data.get("sections") or []:
        if isinstance(section, dict):
            scan(section.get("fields"))
sq = chr(39)
for env_name in ("RECORDS_URL", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET"):
    if env_name in found:
        escaped = found[env_name].replace(sq, sq + "\\" + sq + sq)
        sys.stdout.write("export " + env_name + "=" + sq + escaped + sq + "\n")
' > "$tmp_env" 2>/dev/null
  ) || return 0
  if [ -s "$tmp_env" ]; then
    chmod 600 "$tmp_env" 2>/dev/null || return 0
    mv "$tmp_env" "$root/.session/records-env" 2>/dev/null || return 0
  else
    rm -f "$tmp_env"
  fi
  return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -uo pipefail
  resolve_records_env "$(cd "$(dirname "$0")/.." && pwd)"
fi

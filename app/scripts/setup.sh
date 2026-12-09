#!/usr/bin/env bash
# Bootstrap for a fresh deployment, and the clean way to switch sources. Run it through mise: `mise run setup` (flags in
# app/mise.toml, anything missing is asked; secrets are prompted for, hidden; values never print; re-running is safe).
# Both: the OpenTofu state encryption key (TF_ENCRYPTION) is generated once and kept, also across a switch.
#   env:       the three settings and TF_ENCRYPTION become GitHub secrets; TF_ENCRYPTION also goes in app/.env (add the
#              three settings there yourself for local tasks). Removes OP_VAULT_BOOTSTRAP (repository variable and app/.env).
#   1password: creates the vault (if missing) and the three items app/1password.env references: the API Credential
#              ai-job-search-cloudflare-api-token (token, valid-from and expiry dates read from Cloudflare), the
#              Secure Note ai-job-search-deploy-settings (hostname, allowed_emails) and the Password item
#              ai-job-search-tf-encryption (state key JSON, concealed, created once). --token-item adopts an existing API Credential
#              item (name or ID) by renaming it. Creates the CI service account (read and write on that vault
#              only) and stores its token as the secret OP_SERVICE_ACCOUNT_TOKEN, and records OP_VAULT_BOOTSTRAP (repository
#              variable and app/.env). Removes the three Cloudflare GitHub secrets, so both sources never coexist.
# Needs gh (signed in, admin on the repo), jq, curl, and for 1password a signed-in op (desktop app integration).
# The Cloudflare token is minted by hand first (DEPLOY.md, step 1).
set -euo pipefail
cd "$(dirname "$0")/.."
SOURCE="${usage_source:-${SOURCE:-}}"; HOST="${usage_hostname:-${CLOUDFLARE_HOSTNAME:-}}"
EMAILS="${usage_emails:-${EMAILS:-}}"; REPO="${usage_repo:-${REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}}"
GUEST_LOCAL="${usage_guest_local-${GUEST_LOCAL-job-search-guest}}"; ADOPT="${usage_token_item:-}"
ITEM=ai-job-search  # pre-split single item: only read, for a tf_encryption field that must carry over
TOKEN_ITEM=ai-job-search-cloudflare-api-token; SETTINGS_ITEM=ai-job-search-deploy-settings; TFE_ITEM=ai-job-search-tf-encryption
NAMES=(CLOUDFLARE_API_TOKEN CLOUDFLARE_HOSTNAME CLOUDFLARE_ACCESS_ALLOWED_EMAILS)
ask() { local v; read -rp "$1: " v; echo "$v"; }
setenv() { touch .env; grep -v "^$1=" .env > .env.tmp || true; [ -z "${2-}" ] || echo "$1=$2" >> .env.tmp; mv .env.tmp .env; }  # empty value: remove
[ -n "$SOURCE" ] || SOURCE=$(ask "Where should the settings live? (env / 1password)")
case "$SOURCE" in env|1password) ;; *) echo "source must be env or 1password" >&2; exit 1 ;; esac
# 1Password mode: the vault, and whatever earlier runs stored, so a re-run asks only for what is missing.
TOKEN_FROM_ITEM=""
if [ "$SOURCE" = 1password ]; then
  VAULT="${usage_vault:-${OP_VAULT_BOOTSTRAP:-ai-job-search-bootstrap}}"
  op vault get "$VAULT" >/dev/null 2>&1 || op vault create "$VAULT" >/dev/null
  if [ -n "$ADOPT" ] && [ "$ADOPT" != "$TOKEN_ITEM" ]; then
    if op item get "$TOKEN_ITEM" --vault "$VAULT" >/dev/null 2>&1; then
      echo "$TOKEN_ITEM already exists in $VAULT: archive it first, or drop --token-item" >&2; exit 1
    fi
    [ "$(op item get "$ADOPT" --vault "$VAULT" --format json | jq -r .category)" = API_CREDENTIAL ] \
      || { echo "--token-item $ADOPT is not an API Credential item" >&2; exit 1; }
    op item edit "$ADOPT" --vault "$VAULT" --title "$TOKEN_ITEM" >/dev/null
    echo "adopted $ADOPT as $TOKEN_ITEM"
  fi
  [ -n "$HOST" ] || HOST=$(op read "op://$VAULT/$SETTINGS_ITEM/hostname" 2>/dev/null || true)
  [ -n "$EMAILS" ] || EMAILS=$(op read "op://$VAULT/$SETTINGS_ITEM/allowed_emails" 2>/dev/null || true)
  if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then
    CLOUDFLARE_API_TOKEN=$(op read "op://$VAULT/$TOKEN_ITEM/credential" 2>/dev/null || true)
    [ -z "$CLOUDFLARE_API_TOKEN" ] || TOKEN_FROM_ITEM=1
  fi
fi
[ -n "$HOST" ] || HOST=$(ask "Dashboard hostname on a zone in your Cloudflare account")
[ -n "$EMAILS" ] || EMAILS=$(ask "Sign-in email(s), comma-separated")
if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then read -rsp "Cloudflare API token: " CLOUDFLARE_API_TOKEN; echo; fi

cf() { curl -fsS -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" "https://api.cloudflare.com/client/v4$1"; }
# The hostname's zone (and its account), found via the API; nothing hardcoded. Also proves the token has Zone: Read.
zone=""; zone_account=""; cand="$HOST"
while [[ "$cand" == *.* ]]; do
  found=$(cf "/zones?name=$cand" | jq -c '.result[0] // empty')
  if [ -n "$found" ]; then zone=$(jq -r .name <<<"$found"); zone_account=$(jq -r .account.id <<<"$found"); break; fi
  cand="${cand#*.}"
done
[ -n "$zone" ] || { echo "no Cloudflare zone found for $HOST (token needs Zone: Read)" >&2; exit 1; }

# Optional guest alias <GUEST_LOCAL>@<zone>, added once. GUEST_LOCAL="" skips it.
# Create the matching Email Routing route to your inbox in Cloudflare (DEPLOY.md).
if [ -n "$GUEST_LOCAL" ]; then
  case ",$EMAILS," in *",$GUEST_LOCAL@$zone,"*) ;; *) EMAILS="$EMAILS,$GUEST_LOCAL@$zone"; echo "guest alias added: $GUEST_LOCAL@$zone" ;; esac
fi

# The token's validity window, from Cloudflare's own record (user tokens, then account-owned tokens). Prints
# "<valid from> <expires>" as YYYY-MM-DD; valid from is today when the token has no start date, expires is "-" when
# it never expires.
token_dates() {
  local v
  v=$(cf /user/tokens/verify 2>/dev/null) || v=$(cf "/accounts/$zone_account/tokens/verify")
  [ "$(jq -r .result.status <<<"$v")" = active ] || { echo "the Cloudflare token is not active" >&2; exit 1; }
  jq -r --arg today "$(date -u +%F)" '.result | "\((.not_before // $today)[0:10]) \((.expires_on // "-")[0:10])"' <<<"$v"
}

# OpenTofu state and plan encryption (TF_ENCRYPTION), in both modes: R2 has no customer-managed keys and no
# object versioning. One-line JSON, so it fits app/.env and a GitHub secret. An existing key is always kept, from
# whichever source has it (switching modes carries it over): a new one would make the encrypted state unreadable.
new_tfe() {
  jq -cn --arg p "$(openssl rand -base64 48 | tr -d '\n')" '{key_provider:{pbkdf2:{main:{passphrase:$p}}},
    method:{aes_gcm:{main:{keys:"key_provider.pbkdf2.main"}}},
    state:{method:"method.aes_gcm.main",enforced:true}, plan:{method:"method.aes_gcm.main",enforced:true}}'
}
env_tfe() { [ -f .env ] && sed -n 's/^TF_ENCRYPTION=//p' .env | tail -n 1 | sed "s/^'//; s/'$//"; true; }
# 1Password keeps the key in its own Password item (the one-line JSON is the concealed password). The tf_encryption field on a pre-split
# ai-job-search item is the old location, still read so an existing key carries over.
op_tfe() {
  [ -n "${1:-}" ] && command -v op >/dev/null || return 0
  op read "op://$1/$TFE_ITEM/password" 2>/dev/null || op read "op://$1/$ITEM/tf_encryption" 2>/dev/null || true
}

if [ "$SOURCE" = 1password ]; then
  TFE=$(op_tfe "$VAULT"); [ -n "$TFE" ] || TFE=$(env_tfe); [ -n "$TFE" ] || TFE=$(new_tfe)
  # Secrets go to op on stdin, never on a command line.
  # 1. State key: its own Password item (concealed), created once and never replaced.
  if ! op item get "$TFE_ITEM" --vault "$VAULT" >/dev/null 2>&1; then
    jq -n --arg x "$TFE" --arg title "$TFE_ITEM" '{title: $title, category: "PASSWORD", fields: [
      {id:"password", type:"CONCEALED", purpose:"PASSWORD", label:"password", value:$x},
      {id:"notesPlain", type:"STRING", purpose:"NOTES", label:"notesPlain",
       value:"OpenTofu state and plan encryption (TF_ENCRYPTION) for the dashboard deploy. Generated by mise run setup. Never edit or delete it: without it the encrypted state in R2 is unreadable."}]}'       | op item create --vault "$VAULT" - >/dev/null
  fi
  # 2. Cloudflare token: an API Credential item with its valid-from and expiry dates. A token read from the item keeps
  #    the item (only the dates are refreshed); a new token replaces it (the old one is archived).
  read -r VALID_FROM EXPIRES < <(token_dates)
  if [ -n "$TOKEN_FROM_ITEM" ]; then
    dates=("validFrom=$VALID_FROM"); [ "$EXPIRES" = - ] || dates+=("expires=$EXPIRES")
    op item edit "$TOKEN_ITEM" --vault "$VAULT" "${dates[@]}" >/dev/null
  else
    if op item get "$TOKEN_ITEM" --vault "$VAULT" >/dev/null 2>&1; then op item delete "$TOKEN_ITEM" --vault "$VAULT" --archive; fi
    jq -n --arg t "$CLOUDFLARE_API_TOKEN" --arg f "$VALID_FROM" --arg x "$EXPIRES" --arg title "$TOKEN_ITEM" '{
      title: $title, category: "API_CREDENTIAL", fields: ([
        {id:"credential", label:"credential", type:"CONCEALED", value:$t},
        {id:"hostname", label:"hostname", type:"STRING", value:"api.cloudflare.com"},
        {id:"validFrom", label:"valid from", type:"DATE", value:$f}]
        + (if $x == "-" then [] else [{id:"expires", label:"expires", type:"DATE", value:$x}] end))}' \
      | op item create --vault "$VAULT" - >/dev/null
  fi
  [ "$EXPIRES" != - ] || echo "note: the Cloudflare token never expires; consider a token with an expiry date."
  # 3. Deployment settings: a Secure Note with two concealed fields (op masks them in logs). Replaced on every run.
  if op item get "$SETTINGS_ITEM" --vault "$VAULT" >/dev/null 2>&1; then op item delete "$SETTINGS_ITEM" --vault "$VAULT" --archive; fi
  jq -n --arg h "$HOST" --arg e "$EMAILS" --arg title "$SETTINGS_ITEM" '{title: $title, category: "SECURE_NOTE", fields: [
      {id:"hostname", label:"hostname", type:"CONCEALED", value:$h},
      {id:"allowed_emails", label:"allowed_emails", type:"CONCEALED", value:$e}]}' | op item create --vault "$VAULT" - >/dev/null
  if [ -z "${usage_keep_service_account:-}" ]; then
    op service-account create "$ITEM-ci-$(date +%Y%m%d)" --vault "$VAULT:read_items,write_items" --raw | gh secret set OP_SERVICE_ACCOUNT_TOKEN -R "$REPO"
  fi
  gh variable set OP_VAULT_BOOTSTRAP -R "$REPO" --body "$VAULT"; setenv OP_VAULT_BOOTSTRAP "$VAULT"
  gh variable delete OP_VAULT -R "$REPO" >/dev/null 2>&1 || true; setenv OP_VAULT  # pre-rename name
  for n in "${NAMES[@]}" TF_ENCRYPTION; do gh secret delete "$n" -R "$REPO" >/dev/null 2>&1 || true; setenv "$n"; done
  echo "1Password mode: OP_VAULT_BOOTSTRAP=$VAULT (repository variable and app/.env); Cloudflare GitHub secrets and app/.env entries removed."
else
  TFE=$(env_tfe); [ -n "$TFE" ] || TFE=$(op_tfe "${OP_VAULT_BOOTSTRAP:-}")
  if [ -z "$TFE" ] && gh secret list -R "$REPO" --json name --jq '.[].name' | grep -qx TF_ENCRYPTION; then
    echo "Keeping the GitHub secret TF_ENCRYPTION (no local copy found, so it is not replaced)."
  else
    [ -n "$TFE" ] || TFE=$(new_tfe)
    printf %s "$TFE" | gh secret set TF_ENCRYPTION -R "$REPO"; setenv TF_ENCRYPTION "'$TFE'"
  fi
  printf %s "$CLOUDFLARE_API_TOKEN" | gh secret set CLOUDFLARE_API_TOKEN -R "$REPO"
  printf %s "$HOST" | gh secret set CLOUDFLARE_HOSTNAME -R "$REPO"
  printf %s "$EMAILS" | gh secret set CLOUDFLARE_ACCESS_ALLOWED_EMAILS -R "$REPO"
  gh variable delete OP_VAULT_BOOTSTRAP -R "$REPO" >/dev/null 2>&1 || true; setenv OP_VAULT_BOOTSTRAP
  gh variable delete OP_VAULT -R "$REPO" >/dev/null 2>&1 || true; setenv OP_VAULT  # pre-rename name
  gh secret delete OP_SERVICE_ACCOUNT_TOKEN -R "$REPO" >/dev/null 2>&1 || true
  echo "env mode: GitHub secrets set (the three settings and TF_ENCRYPTION); OP_VAULT_BOOTSTRAP removed. TF_ENCRYPTION is also in app/.env: keep a copy, since losing it makes the state unreadable. For local tasks, put the three settings in app/.env too."
fi
echo "Check: mise run settings, then mise run preflight. Then open a PR or run the Dashboard workflow (plan)."

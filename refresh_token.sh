#!/bin/bash
# TeslaMate Fleet API token refresh
#
# Refreshes Tesla OAuth tokens against auth.tesla.com with YOUR Fleet API
# client_id, injects them into TeslaMate's encrypted token store, then
# restarts TeslaMate so it picks them up.
#
# Why: TeslaMate v4.x built-in refresh sends client_id="ownerapi", which
# Fleet API accounts reject -> tokens go stale -> everything 401s.
#
# Setup:
#   1. Put your initial refresh token in $TOKEN_FILE (single line, no newline)
#   2. Set TESLA_CLIENT_ID below or via environment
#   3. Cron it every 6 hours (Tesla access tokens live 8h):
#        0 */6 * * * /path/to/refresh_token.sh
#   4. If you stop/start the TeslaMate container on a schedule, run this
#      script ~5 minutes AFTER the container starts as well. If it runs in
#      the same minute as container boot, the inject step can fail silently
#      and TeslaMate will sit on stale tokens (we learned this the hard way).
#
# The inject step retries once after 60s to survive races with a booting
# container.

set -euo pipefail

BASE_DIR="${TESLAMATE_DIR:-$(cd "$(dirname "$0")" && pwd)}"
LOG="${REFRESH_LOG:-$BASE_DIR/refresh.log}"
TOKEN_FILE="${TOKEN_FILE:-$BASE_DIR/.refresh_token}"
CLIENT_ID="${TESLA_CLIENT_ID:?TESLA_CLIENT_ID env var required (your Fleet API app client id)}"

log() { echo "$(date '+%F %T') $1" >> "$LOG"; }

if [ ! -f "$TOKEN_FILE" ]; then
  log "ERROR: No refresh token file found at $TOKEN_FILE"
  exit 1
fi

REFRESH_TOKEN=$(cat "$TOKEN_FILE")
log "Refreshing token (first 10 chars: ${REFRESH_TOKEN:0:10}...)"

RESPONSE=$(curl -s -X POST "https://auth.tesla.com/oauth2/v3/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=refresh_token" \
  -d "client_id=${CLIENT_ID}" \
  -d "refresh_token=${REFRESH_TOKEN}" 2>&1)

NEW_ACCESS=$(echo "$RESPONSE" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d[\"access_token\"])" 2>/dev/null)
NEW_REFRESH=$(echo "$RESPONSE" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d[\"refresh_token\"])" 2>/dev/null)

if [ -z "$NEW_ACCESS" ] || [ -z "$NEW_REFRESH" ]; then
  log "ERROR: Token refresh failed. Response: $(echo "$RESPONSE" | head -c 200)"
  exit 1
fi

EXPIRES_IN=$(echo "$RESPONSE" | python3 -c "import json,sys; print(json.load(sys.stdin).get(\"expires_in\",\"?\"))" 2>/dev/null)
log "Got new tokens (expires in ${EXPIRES_IN}s)"

echo -n "$NEW_REFRESH" > "$TOKEN_FILE"

inject() {
  cd "$BASE_DIR"
  docker compose exec -T teslamate bin/teslamate rpc "
{:ok, enc_a} = TeslaMate.Vault.encrypt(\"${NEW_ACCESS}\")
{:ok, enc_r} = TeslaMate.Vault.encrypt(\"${NEW_REFRESH}\")
now = NaiveDateTime.utc_now() |> NaiveDateTime.truncate(:second)
{:ok, %{num_rows: n}} = TeslaMate.Repo.query(
  \"UPDATE private.tokens SET access = \\\$1, refresh = \\\$2, updated_at = \\\$3 WHERE id = 1\",
  [enc_a, enc_r, now]
)
IO.puts(\"ok #{n}\")
" 2>&1
}

INJECT_RESULT=$(inject) || true
if ! echo "$INJECT_RESULT" | grep -q "ok 1"; then
  log "WARN: Inject attempt 1 failed (container booting?), retrying in 60s"
  sleep 60
  INJECT_RESULT=$(inject) || true
fi

if echo "$INJECT_RESULT" | grep -q "ok 1"; then
  log "SUCCESS: Tokens injected, restarting TeslaMate..."
  cd "$BASE_DIR" && docker compose restart teslamate >> "$LOG" 2>&1
  log "SUCCESS: TeslaMate restarted with fresh tokens"
else
  log "ERROR: Injection failed: $INJECT_RESULT"
  exit 1
fi

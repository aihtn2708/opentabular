#!/bin/sh
# Check a running OpenTabular server from outside: health, sign-in, a query.
#
#   OTAB_URL=https://bi.example.com OTAB_USER=otab OTAB_PASSWORD=... sh deploy/smoke-test.sh
set -eu
url=${OTAB_URL:-http://127.0.0.1:7979}
auth="${OTAB_USER:-otab}:${OTAB_PASSWORD:?set OTAB_PASSWORD}"
curl_opts=${CURL_OPTS:-}

fail() { echo "FAIL: $*" >&2; exit 1; }

# shellcheck disable=SC2086
code=$(curl -s $curl_opts -o /dev/null -w '%{http_code}' "$url/healthz") || fail "cannot reach $url"
[ "$code" = 200 ] || fail "/healthz answered $code"
echo "ok   health"

# shellcheck disable=SC2086
code=$(curl -s $curl_opts -o /dev/null -w '%{http_code}' "$url/api/model")
[ "$code" = 401 ] || fail "/api/model without sign-in answered $code, expected 401"
echo "ok   sign-in required"

# shellcheck disable=SC2086
model=$(curl -sf $curl_opts -u "$auth" "$url/api/model") || fail "sign-in as ${OTAB_USER:-otab} refused"
measure=$(printf '%s' "$model" | python3 -c 'import json, sys; m = json.load(sys.stdin)["measures"]; print(m[0]["name"] if m else "")')
echo "ok   signed in; first measure: ${measure:-none}"

if [ -n "$measure" ]; then
  body=$(python3 -c 'import json, sys; print(json.dumps({"measures": [sys.argv[1]]}))' "$measure")
  # shellcheck disable=SC2086
  curl -sf $curl_opts -u "$auth" -H 'Content-Type: application/json' -d "$body" "$url/api/query" \
    | python3 -c 'import json, sys; r = json.load(sys.stdin); print("ok   query:", r["columns"][0]["name"], "=", r["rows"][0][0])' \
    || fail "query failed"
fi

#!/usr/bin/env bash
# Deploy SignalDesk to a host behind an existing cloudflared tunnel (nginx container, basic auth).
#   deploy/deploy.sh            # first-time: container + htpasswd + tunnel ingress + DNS
#   deploy/deploy.sh --site     # refresh: just push site/ (nginx serves it live, no restart)
# Credentials: DESK_USER / DESK_PASS env vars (first-time only).
set -euo pipefail
HOST="${HOST:?set HOST (ssh alias)}"; REMOTE="fireworks-desk"; FQDN="${FQDN:?set FQDN}"
TUNNEL="${TUNNEL:-}"  # cloudflared tunnel id (first-time only)
cd "$(dirname "$0")/.."
RP='export PATH=/usr/local/bin:/opt/homebrew/bin:$PATH;'

# Run from a staged checkout on the existing host when the caller already has
# an authenticated SSH connection. This mode can only refresh static assets.
if [[ "${DEPLOY_ON_HOST:-0}" == "1" ]]; then
  [[ "${1:-}" == "--site" ]] || { echo "DEPLOY_ON_HOST requires --site" >&2; exit 2; }
  [[ -f "$HOME/$REMOTE/nginx.conf" && -d "$HOME/$REMOTE/site" ]] || { echo "Existing site host required" >&2; exit 2; }
  rsync -az --delete --delete-excluded --include=index.html --include=scores_list.json --include=scores_detail.json --include=d/ --include='d/*.json' --exclude='*' site/ "$HOME/$REMOTE/site/"
  echo "site refreshed: https://$FQDN"
  exit 0
fi

echo "== push site"
ssh "$HOST" "mkdir -p $REMOTE/site"
# Serve only what the page loads. The pipeline's working files in site/ (app.json, data.json, exports/...) stay local:
# they hold internals the page never shows, and --delete-excluded removes any copy already on the server.
SERVE=(--include=index.html --include=scores_list.json --include=scores_detail.json --include=d/ --include='d/*.json' --exclude='*')
rsync -az --delete --delete-excluded "${SERVE[@]}" site/ "$HOST:$REMOTE/site/"
[[ "${1:-}" == "--site" ]] && { echo "site refreshed: https://$FQDN"; exit 0; }

: "${DESK_USER:?set DESK_USER}"; : "${DESK_PASS:?set DESK_PASS}"
echo "== container + htpasswd"
rsync -az deploy/docker-compose.yml deploy/nginx.conf "$HOST:$REMOTE/"
printf '%s:%s\n' "$DESK_USER" "$(openssl passwd -apr1 "$DESK_PASS")" | ssh "$HOST" "cat > $REMOTE/htpasswd"
ssh "$HOST" "$RP cd $REMOTE && docker compose up -d"

echo "== tunnel ingress (backup first, idempotent)"
ssh "$HOST" "$RP set -e; C=~/.cloudflared/config.yml
  if ! grep -q 'hostname: $FQDN' \$C; then
    cp \$C \$C.bak-\$(date +%Y%m%d-%H%M%S)
    python3 - \$C <<'PY'
import sys
p=sys.argv[1]; s=open(p).read()
block='  - hostname: $FQDN\n    service: http://signal-desk:80\n'
s=s.replace('  - service: http_status:404', block+'  - service: http_status:404')
open(p,'w').write(s)
PY
  fi
  cloudflared tunnel route dns $TUNNEL $FQDN || true
  docker restart agentswarm-tunnel-1 >/dev/null"

echo "== verify (retries while DNS/tunnel come up)"
set +e
for i in 1 2 3 4 5 6; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "https://$FQDN/healthz")
  [[ "$code" == "200" ]] && break
  echo "  waiting ($i) got $code"; sleep 10
done
curl -s -o /dev/null -w "no-auth: %{http_code} (want 401)\n" "https://$FQDN/"
curl -s -o /dev/null -u "$DESK_USER:$DESK_PASS" -w "auth:    %{http_code} (want 200)\n" "https://$FQDN/"
echo "If you see 000: local DNS cached the old NXDOMAIN. Run: sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder"

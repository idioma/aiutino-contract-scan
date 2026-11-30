#!/usr/bin/env bash
# Deploy del Worker S-6 (Aiutino). Richiede /workspace/aiutino-sfida/.secret/s6_cloudflare.env (600) con:
#   CF_API_TOKEN=...   (token "Edit Cloudflare Workers" + permesso Workers KV Storage:Edit)
#   CF_ACCOUNT_ID=...
# Uso: ./deploy.sh [base-sepolia|base]     — crea il KV se manca, imposta BACKEND_TOKEN, deploya, salva l'URL in ../config/worker_url
set -euo pipefail
cd "$(dirname "$0")"
SEC=/workspace/aiutino-sfida/.secret
NET=${1:-base-sepolia}
set -a; . $SEC/s6_cloudflare.env; set +a
export CLOUDFLARE_API_TOKEN=$CF_API_TOKEN CLOUDFLARE_ACCOUNT_ID=$CF_ACCOUNT_ID
if [ -z "${CF_KV_ID:-}" ]; then
  CF_KV_ID=$(curl -s -X POST "https://api.cloudflare.com/client/v4/accounts/$CF_ACCOUNT_ID/storage/kv/namespaces" \
    -H "Authorization: Bearer $CF_API_TOKEN" -H 'content-type: application/json' --data '{"title":"aiutino-s6-kv"}' \
    | python3 -c "import json,sys;print(json.load(sys.stdin)['result']['id'])")
  echo "CF_KV_ID=$CF_KV_ID" >> $SEC/s6_cloudflare.env; chmod 600 $SEC/s6_cloudflare.env
fi
sed -i "s/^id = .*/id = \"$CF_KV_ID\"/" wrangler.toml
sed -i "s/^NETWORK = .*/NETWORK = \"$NET\"          # produzione: \"base\"/" wrangler.toml
OUT=$(npx wrangler deploy 2>&1); echo "$OUT" | tail -5
URL=$(echo "$OUT" | grep -o 'https://[a-z0-9.-]*workers\.dev' | head -1)
tr -d '\n' < $SEC/s6_backend_token | npx wrangler secret put BACKEND_TOKEN >/dev/null
[ -n "$URL" ] && echo "$URL" > ../config/worker_url && echo "$NET" > ../config/network && echo "Worker: $URL ($NET)"
tmux kill-session -t s6-api 2>/dev/null; pkill -f "S-6-contract-scan/app/server.py" || true; ../avvio.sh

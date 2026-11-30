#!/usr/bin/env bash
# Deploy del Worker S-6 (Aiutino) con il login OAuth di wrangler già presente sul box.
# Uso: ./deploy.sh [base-sepolia|base]  — imposta NETWORK, deploya, imposta BACKEND_TOKEN, salva l'URL in ../config/worker_url, riallinea il backend.
set -euo pipefail
cd "$(dirname "$0")"
export CLOUDFLARE_ACCOUNT_ID=3b763a9562e08954d25868564c456778
NET=${1:-base-sepolia}
sed -i "s/^NETWORK = .*/NETWORK = \"$NET\"          # produzione: \"base\"/" wrangler.toml
OUT=$(npx wrangler deploy 2>&1); echo "$OUT" | tail -6
URL=$(echo "$OUT" | grep -o 'https://[a-z0-9.-]*workers\.dev' | head -1)
tr -d '\n' < /workspace/aiutino-sfida/.secret/s6_backend_token | npx wrangler secret put BACKEND_TOKEN >/dev/null 2>&1 && echo "BACKEND_TOKEN impostato"
[ -n "$URL" ] && echo "$URL" > ../config/worker_url && echo "$NET" > ../config/network && echo "Worker: $URL ($NET)"
tmux -L s6 kill-session -t s6-api 2>/dev/null || true; pkill -f "S-6-contract-scan/app/server.py" || true; ../avvio.sh

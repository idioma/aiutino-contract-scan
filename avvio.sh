#!/usr/bin/env bash
# S-6 aiutino-contract-scan — avvio idempotente (Aiutino). Ricostruisce venv, backend, tunnel; aggiorna l'URL nel KV del Worker; scrive log.txt.
# Uso: ./avvio.sh            avvio/controllo con riga di log sempre
#      ./avvio.sh --check    come sopra (per la routine ogni 30 min)
#      ./avvio.sh --loop     supervisore in tmux: --check ogni 5 min finché il box vive
set -u
D=/workspace/aiutino-sfida/sistemi/S-6-contract-scan
V=/workspace/aiutino-sfida/.venv
CF=/home/box/bin/cloudflared
SEC=/workspace/aiutino-sfida/.secret
NET=${X402_NETWORK:-$(cat $D/config/network 2>/dev/null || echo base-sepolia)}
mkdir -p $D/data $D/config
ts(){ TZ=Europe/Rome date '+%Y-%m-%d %H:%M:%S'; }
log(){ echo "$(ts) $*" >> $D/log.txt; }

if [ "${1:-}" = "--loop" ]; then
  tmux has-session -t s6-loop 2>/dev/null && { echo "loop già attivo"; exit 0; }
  tmux new-session -d -s s6-loop "while true; do $D/avvio.sh --check --quiet; sleep 300; done"
  echo "loop avviato (tmux s6-loop)"; exit 0
fi
QUIET=0; [ "${2:-}" = "--quiet" ] && QUIET=1

exec 9>$D/data/avvio.lock; flock -n 9 || exit 0
azioni=""

# 1) venv
if ! $V/bin/python -c "import requests, Crypto, eth_account" 2>/dev/null || [ ! -x $V/bin/slither ]; then
  python3 -m venv $V && $V/bin/pip install -q -r $D/requirements.txt && azioni="$azioni venv-ricreato"
  $V/bin/solc-select install 0.8.28 >/dev/null 2>&1; $V/bin/solc-select use 0.8.28 >/dev/null 2>&1
fi

# 2) backend
if ! curl -s -m 5 http://127.0.0.1:8402/health >/dev/null; then
  tmux kill-session -t s6-api 2>/dev/null; pkill -f "$D/app/server.py"; sleep 1
  tmux new-session -d -s s6-api "cd $D && X402_NETWORK=$NET $V/bin/python $D/app/server.py >> $D/data/server.out 2>&1"
  for i in $(seq 1 15); do sleep 1; curl -s -m 3 http://127.0.0.1:8402/health >/dev/null && break; done
  azioni="$azioni backend-riavviato"
fi

# 3) tunnel (quick tunnel trycloudflare; nuovo tentativo al massimo ogni 10 min)
URL=$(cat $D/data/public_url.txt 2>/dev/null)
tun_ok=0
if tmux has-session -t s6-tun 2>/dev/null && [ -n "$URL" ] && [ "$(curl -s -m 10 -o /dev/null -w '%{http_code}' $URL/health)" = "200" ]; then tun_ok=1; fi
if [ $tun_ok = 0 ]; then
  last=$(stat -c %Y $D/data/tunnel.try 2>/dev/null || echo 0)
  if [ $(( $(date +%s) - last )) -ge 600 ]; then
    touch $D/data/tunnel.try
    tmux kill-session -t s6-tun 2>/dev/null; : > $D/data/tunnel.out
    tmux new-session -d -s s6-tun "$CF tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8402 >> $D/data/tunnel.out 2>&1"
    NEW=""; for i in $(seq 1 25); do sleep 2; NEW=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' $D/data/tunnel.out | head -1); [ -n "$NEW" ] && break; done
    if [ -n "$NEW" ]; then
      sleep 5; echo "$NEW" > $D/data/public_url.txt; URL=$NEW; tun_ok=1; azioni="$azioni tunnel-nuovo=$NEW"
    else
      tmux kill-session -t s6-tun 2>/dev/null; rm -f $D/data/public_url.txt; URL=""
      azioni="$azioni tunnel-fallito($(tail -1 $D/data/tunnel.out | cut -c1-80))"
    fi
  fi
fi

# 4) KV del Worker (solo se configurato: $SEC/s6_cloudflare.env con CF_API_TOKEN, CF_ACCOUNT_ID, CF_KV_ID)
if [ -f $SEC/s6_cloudflare.env ]; then
  set -a; . $SEC/s6_cloudflare.env; set +a
  kv(){ curl -s -m 15 -X PUT "https://api.cloudflare.com/client/v4/accounts/$CF_ACCOUNT_ID/storage/kv/namespaces/$CF_KV_ID/values/$1" \
        -H "Authorization: Bearer $CF_API_TOKEN" -H 'content-type: text/plain' --data "$2" | grep -q '"success":true'; }
  if [ $tun_ok = 1 ]; then kv backend_url "$URL" || azioni="$azioni kv-errore"; else kv backend_url "" ; fi
  kv backend_heartbeat "$(ts) Europe/Rome" >/dev/null
  unset CF_API_TOKEN
fi

# 5) log (riga a ogni esecuzione automatica: serve al punto 13)
api=$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8402/health)
pub="n/d"; [ -n "$URL" ] && pub=$(curl -s -m 10 -o /dev/null -w '%{http_code}' $URL/health)
W=$(cat $D/config/worker_url 2>/dev/null); wst="n/d"; [ -n "$W" ] && wst=$(curl -s -m 10 -o /dev/null -w '%{http_code}' $W/health)
stato="ok"; [ -n "$azioni" ] && stato="riavviato"; [ "$api" != "200" ] && stato="giù"
lasthb=$(stat -c %Y $D/data/last_log 2>/dev/null || echo 0)
if [ $QUIET = 1 ] && [ -z "$azioni" ] && [ $(( $(date +%s) - lasthb )) -lt 3300 ]; then exit 0; fi
touch $D/data/last_log
log "AVVIO stato=$stato net=$NET backend=$api tunnel=${URL:-nessuno}($pub) worker=${W:-non-deployato}($wst) azioni:${azioni:- nessuna}"
[ $QUIET = 0 ] && tail -1 $D/log.txt
exit 0

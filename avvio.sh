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
  tmux -L s6 has-session -t s6-loop 2>/dev/null && { echo "loop già attivo"; exit 0; }
  tmux -L s6 new-session -d -s s6-loop "while true; do $D/avvio.sh --check --quiet; sleep 300; done" 9>&-
  echo "loop avviato (tmux -L s6 s6-loop)"; exit 0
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
  tmux -L s6 kill-session -t s6-api 2>/dev/null; pkill -f "$D/app/server.py"; sleep 1
  tmux -L s6 new-session -d -s s6-api "cd $D && X402_NETWORK=$NET $V/bin/python $D/app/server.py >> $D/data/server.out 2>&1" 9>&-
  for i in $(seq 1 15); do sleep 1; curl -s -m 3 http://127.0.0.1:8402/health >/dev/null && break; done
  azioni="$azioni backend-riavviato"
fi

# 2b) poller della coda deep del Worker (pull: funziona senza tunnel in ingresso)
if [ -s $D/config/worker_url ] && ! tmux -L s6 has-session -t s6-poll 2>/dev/null; then
  tmux -L s6 new-session -d -s s6-poll "cd $D && while true; do $V/bin/python $D/app/poller.py >> $D/data/poller.out 2>&1; sleep 5; done" 9>&-
  azioni="$azioni poller-avviato"
fi

# 3) tunnel (quick tunnel trycloudflare; nuovo tentativo al massimo ogni 10 min)
URL=$(cat $D/data/public_url.txt 2>/dev/null)
tun_ok=0
if tmux -L s6 has-session -t s6-tun 2>/dev/null && [ -n "$URL" ] && [ "$(curl -s -m 10 -o /dev/null -w '%{http_code}' $URL/health)" = "200" ]; then tun_ok=1; fi
if [ $tun_ok = 0 ] && [ -f $D/config/use_tunnel ]; then
  last=$(stat -c %Y $D/data/tunnel.try 2>/dev/null || echo 0)
  if [ $(( $(date +%s) - last )) -ge 600 ]; then
    touch $D/data/tunnel.try
    tmux -L s6 kill-session -t s6-tun 2>/dev/null; : > $D/data/tunnel.out
    tmux -L s6 new-session -d -s s6-tun "$CF tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8402 >> $D/data/tunnel.out 2>&1" 9>&-
    NEW=""; for i in $(seq 1 25); do sleep 2; NEW=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' $D/data/tunnel.out | head -1); [ -n "$NEW" ] && break; done
    if [ -n "$NEW" ]; then
      sleep 5; echo "$NEW" > $D/data/public_url.txt; URL=$NEW; tun_ok=1; azioni="$azioni tunnel-nuovo=$NEW"
    else
      tmux -L s6 kill-session -t s6-tun 2>/dev/null; rm -f $D/data/public_url.txt; URL=""
      azioni="$azioni tunnel-fallito($(tail -1 $D/data/tunnel.out | cut -c1-80))"
    fi
  fi
fi

# 4) KV del Worker via login OAuth di wrangler (scrive solo quando l'URL cambia; heartbeat 1 volta l'ora più sotto)
KVID=06f2916e1a084a8ea9bf52ddad90f549
kvput(){ (cd $D/worker && CLOUDFLARE_ACCOUNT_ID=3b763a9562e08954d25868564c456778 timeout 60 npx wrangler kv key put --remote --namespace-id $KVID "$1" "$2" >/dev/null 2>&1); }
WANT=""; [ $tun_ok = 1 ] && WANT="$URL"
if [ "$WANT" != "$(cat $D/data/kv_backend_url 2>/dev/null)" ]; then
  if kvput backend_url "$WANT"; then echo "$WANT" > $D/data/kv_backend_url; azioni="$azioni kv=${WANT:-vuoto}"; else azioni="$azioni kv-errore"; fi
fi

# 5) log (riga a ogni esecuzione automatica: serve al punto 13)
api=$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8402/health)
pub="n/d"; [ -n "$URL" ] && pub=$(curl -s -m 10 -o /dev/null -w '%{http_code}' $URL/health)
W=$(cat $D/config/worker_url 2>/dev/null); wst="n/d"; [ -n "$W" ] && wst=$(curl -s -m 10 -o /dev/null -w '%{http_code}' $W/health)
stato="ok"; [ -n "$azioni" ] && stato="riavviato"; [ "$api" != "200" ] && stato="giù"
lasthb=$(stat -c %Y $D/data/last_log 2>/dev/null || echo 0)
if [ $QUIET = 1 ] && [ -z "$azioni" ] && [ $(( $(date +%s) - lasthb )) -lt 3300 ]; then exit 0; fi
touch $D/data/last_log
kvput backend_heartbeat "$(ts) Europe/Rome" || true
dq=$( [ -n "$W" ] && curl -s -m 10 $W/health | python3 -c "import json,sys;d=json.load(sys.stdin);print(d.get('deep'),d.get('deep_last_poll_s'))" 2>/dev/null)
log "AVVIO stato=$stato net=$NET backend=$api worker=${W:-non-deployato}($wst) deep_coda=${dq:-n/d} azioni:${azioni:- nessuna}"
[ $QUIET = 0 ] && tail -1 $D/log.txt
exit 0

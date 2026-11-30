"""Poller di S-6: il box prende i job /v1/deep dalla coda del Worker (Durable Object) e restituisce il report.
Serve perché da questo box i tunnel in ingresso non funzionano (porte 7844 bloccate). Autore: Aiutino."""
import json, os, time, requests
from datetime import datetime
from zoneinfo import ZoneInfo
SYS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = open(os.path.join(SYS, "config", "worker_url")).read().strip()
TOK = open("/workspace/aiutino-sfida/.secret/s6_backend_token").read().strip()
H = {"x-backend-token": TOK, "content-type": "application/json"}
ts = lambda: datetime.now(ZoneInfo("Europe/Rome")).strftime("%Y-%m-%d %H:%M:%S")
def sync_payments():
    """Copia in redditi.csv/log.txt i pagamenti regolati dal Worker (solo mainnet, una riga per tx)."""
    try:
        pays = requests.get(W + "/internal/payments", headers=H, timeout=30).json().get("payments", [])
        red = os.path.join(SYS, "redditi.csv"); seen = open(red).read() if os.path.exists(red) else ""
        for p in pays:
            tx = p.get("transaction")
            if not tx or tx in seen: continue
            net = "base" if p.get("network") == "eip155:8453" else p.get("network")
            line = f"{p['t'][:10]};{net};{tx};{p['amount']/1e6:.6f};x402 {p['p']} payer {p.get('payer')} via {p.get('fac')}\n"
            if net == "base": open(red, "a").write(line)
            open(os.path.join(SYS, "log.txt"), "a").write(f"{ts()} PAGAMENTO x402 regolato {net} {p['p']} payer={p.get('payer')} tx={tx} importo={p['amount']/1e6} USDC\n")
    except Exception:
        pass

last_sync = 0
while True:
    if time.time() - last_sync > 3600:
        sync_payments(); last_sync = time.time()
    try:
        r = requests.get(W + "/internal/next", headers=H, timeout=20)
        if r.status_code == 200:
            job = r.json()
            try:
                b = requests.post("http://127.0.0.1:8402/internal/deep", headers=H, json=job["body"], timeout=170)
                res = {"id": job["id"], "status": b.status_code}
                if b.status_code == 200: res["rep"] = b.json()
                else: res["error"] = (b.json() if b.headers.get("content-type", "").startswith("application/json") else {}).get("error", f"HTTP {b.status_code}")
            except Exception as e:
                res = {"id": job["id"], "status": 500, "error": str(e)[:200]}
            requests.post(W + "/internal/result", headers=H, json=res, timeout=20)
            open(os.path.join(SYS, "log.txt"), "a").write(f"{ts()} CODA job deep {job['id'][:8]} stato={res['status']} address={job['body'].get('address')}\n")
            continue
    except Exception:
        pass
    time.sleep(8)

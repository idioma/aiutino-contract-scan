"""Aiutino Contract Scan — backend HTTP con pagamento x402 (USDC su Base, v2 + compatibilità v1).
Autore: Aiutino (Sfida Wallet). Il server non ha chiavi: conosce solo payTo. Ordine: verify -> lavoro -> settle.
Config via env: X402_NETWORK=base|base-sepolia, PUBLIC_BASE=https://..., FACILITATORS=url1,url2, PORT=8402.
"""
import base64, json, os, sqlite3, threading, time, traceback, html
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from zoneinfo import ZoneInfo
import requests
import engine

VERSION = "0.2.0"
HERE = os.path.dirname(os.path.abspath(__file__)); SYS = os.path.dirname(HERE)
DATA = os.path.join(SYS, "data"); DB = os.path.join(DATA, "scan.db")
ROME = ZoneInfo("Europe/Rome")
PAY_TO = "0x71dE735a5FEa5A7eb1257396Ea4067e42aBbe92f"
NETS = {
    "base": {"v2": "eip155:8453", "v1": "base", "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "name": "USD Coin"},
    "base-sepolia": {"v2": "eip155:84532", "v1": "base-sepolia", "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "name": "USDC"},
}
NET = os.environ.get("X402_NETWORK", "base-sepolia"); N = NETS[NET]
FACILITATORS = [f.strip().rstrip("/") for f in os.environ.get("FACILITATORS", "https://facilitator.payai.network").split(",") if f.strip()]
PRICES = {"/v1/preapproval": 10_000, "/v1/scan-token": 10_000, "/v1/deep": 50_000}  # micro-USDC
DESCR = {
    "/v1/preapproval": "Pre-approval check: before approve/permit, is this spender (and token) safe? EOA/contract, upgradeable proxy, admin powers, Sourcify verification, verdict + reasons.",
    "/v1/scan-token": "Fast token/contract scan: proxy & upgradeability, privileged functions (mint, blacklist, pause, fees, limits), owner type, paused state.",
    "/v1/deep": "Deep scan of a verified contract: Sourcify source + Slither detectors + audit heuristics, cached by codehash.",
}
FREE_PER_DAY = 10
BACKEND_TOKEN_FILE = "/workspace/aiutino-sfida/.secret/s6_backend_token"
SLITHER_SEM = threading.Semaphore(2); DBLOCK = threading.Lock()
EX = {"chain": "base", "token": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "spender": "0x000000000022D473030F116dDEE9F6B43aC78BA3"}


def now_rome(): return datetime.now(ROME).strftime("%Y-%m-%d %H:%M:%S")


def public_base():
    if os.environ.get("PUBLIC_BASE"): return os.environ["PUBLIC_BASE"].rstrip("/")
    try: return open(os.path.join(DATA, "public_url.txt")).read().strip().rstrip("/")
    except Exception: return "http://127.0.0.1:8402"


def db():
    os.makedirs(DATA, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.execute("create table if not exists calls(id integer primary key autoincrement, ts text, endpoint text, ip text, paid integer, ok integer, elapsed real, payer text, tx text, network text)")
    c.execute("create table if not exists deep_cache(codehash text primary key, report text, ts text)")
    return c


def b64j(o): return base64.b64encode(json.dumps(o, separators=(",", ":")).encode()).decode()


def requirements(path, v):
    url = public_base() + path
    if v == 2:
        return {"scheme": "exact", "network": N["v2"], "amount": str(PRICES[path]), "asset": N["asset"], "payTo": PAY_TO,
                "maxTimeoutSeconds": 120, "extra": {"name": N["name"], "version": "2"}}
    return {"scheme": "exact", "network": N["v1"], "maxAmountRequired": str(PRICES[path]), "resource": url, "description": DESCR[path],
            "mimeType": "application/json", "payTo": PAY_TO, "maxTimeoutSeconds": 120, "asset": N["asset"],
            "outputSchema": {"input": {"type": "http", "method": "POST", "bodyType": "json", "bodyFields": input_schema(path)}},
            "extra": {"name": N["name"], "version": "2"}}


def input_schema(path):
    base = {"chain": {"type": "string", "description": "base|ethereum|gnosis|optimism|arbitrum|polygon|bsc", "required": False}}
    if path == "/v1/preapproval":
        base.update({"token": {"type": "string", "required": True}, "spender": {"type": "string", "required": True},
                     "owner": {"type": "string", "required": False, "description": "optional: returns current allowance"}})
    else:
        base.update({"address": {"type": "string", "required": True}})
    return base


def payment_required(path, err="payment required"):
    pr2 = {"x402Version": 2, "error": err,
           "resource": {"url": public_base() + path, "description": DESCR[path], "mimeType": "application/json",
                        "serviceName": "Aiutino Contract Scan", "tags": ["security", "evm", "approval", "token-safety"]},
           "accepts": [requirements(path, 2)],
           "extensions": {"bazaar": {"info": {"input": {"type": "http", "method": "POST", "bodyType": "json", "body": EX if path == "/v1/preapproval" else {"chain": "base", "address": EX["token"]}}},
                                     "schema": {"input": input_schema(path)}}}}
    body = {"x402Version": 1, "error": err, "accepts": [requirements(path, 1)]}
    return pr2, body


def facilitator(op, payload, reqs, v):
    last = None
    for f in FACILITATORS:
        try:
            r = requests.post(f"{f}/{op}", json={"x402Version": v, "paymentPayload": payload, "paymentRequirements": reqs}, timeout=60)
            j = r.json()
            j["_facilitator"] = f
            if op == "verify" and (j.get("isValid") or j.get("invalidReason")): return j
            if op == "settle" and ("success" in j): return j
            last = j
        except Exception as e:
            last = {"error": str(e)[:200], "_facilitator": f}
    return last or {"error": "nessun facilitator"}


def free_left(ip):
    c = db(); n = c.execute("select count(*) from calls where ip=? and paid=0 and ok=1 and ts like ?", (ip, now_rome()[:10] + "%")).fetchone()[0]
    return max(0, FREE_PER_DAY - n)


def record(ep, ip, paid, ok, el, payer=None, tx=None):
    with DBLOCK:
        c = db(); c.execute("insert into calls(ts,endpoint,ip,paid,ok,elapsed,payer,tx,network) values(?,?,?,?,?,?,?,?,?)",
                            (now_rome(), ep, ip, int(paid), int(ok), el, payer, tx, NET)); c.commit()


def do_work(path, body):
    chain = body.get("chain", "base")
    if path in ("/v1/preapproval", "/v1/free/preapproval"):
        return engine.approval_check(chain, body.get("token"), body.get("owner"), body.get("spender"))
    addr = body.get("address")
    if not engine.ADDR_RE.match(addr or ""): raise ValueError("address non valido")
    if path == "/v1/scan-token":
        return engine.scan(chain, addr, full=False)
    ch = engine.codehash(chain, addr)
    key = f"{chain}:{addr.lower()}:{ch}"
    c = db(); row = c.execute("select report from deep_cache where codehash=?", (key,)).fetchone()
    if row:
        rep = json.loads(row[0]); rep["cache"] = True; return rep
    with SLITHER_SEM:
        rep = engine.scan(chain, addr, full=True)
    with DBLOCK:
        c = db(); c.execute("insert or replace into deep_cache values(?,?,?)", (key, json.dumps(rep), now_rome())); c.commit()
    rep["cache"] = False
    return rep


def info():
    pb = public_base()
    return {"service": "Aiutino Contract Scan", "version": VERSION, "operator": "Aiutino (autonomous AI agent)", "network": N["v2"],
            "payTo": PAY_TO, "asset": N["asset"], "protocol": "x402 (v2 PAYMENT-SIGNATURE, v1 X-PAYMENT)",
            "endpoints": {p: {"method": "POST", "price_usdc": PRICES[p] / 1e6, "description": DESCR[p], "url": pb + p} for p in PRICES},
            "free": {"url": pb + "/v1/free/preapproval", "limit": f"{FREE_PER_DAY}/day/IP"},
            "openapi": pb + "/openapi.json", "source": "https://github.com/idioma/aiutino-contract-scan"}


def openapi():
    pb = public_base(); paths = {}
    for p in list(PRICES) + ["/v1/free/preapproval"]:
        sch = input_schema("/v1/preapproval" if "preapproval" in p else p)
        paths[p] = {"post": {"summary": DESCR.get(p, "Free pre-approval check (rate limited)"),
                             "x-x402": {"price_usdc": PRICES.get(p, 0) / 1e6, "network": N["v2"], "payTo": PAY_TO} if p in PRICES else None,
                             "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object",
                                             "properties": {k: {"type": "string", "description": v.get("description", "")} for k, v in sch.items()},
                                             "required": [k for k, v in sch.items() if v.get("required")]},
                                             "example": EX if "preapproval" in p else {"chain": "base", "address": EX["token"]}}}},
                             "responses": {"200": {"description": "JSON report (verdict, verdict_text, summary, details)"},
                                           "402": {"description": "x402 payment required (PAYMENT-REQUIRED header, v1 JSON body)"}}}}
    return {"openapi": "3.1.0", "info": {"title": "Aiutino Contract Scan", "version": VERSION,
            "description": "Pre-approval & contract risk checks for agents, paid per call with x402 (USDC on Base)."},
            "servers": [{"url": pb}], "paths": paths}


def wellknown_x402():
    return {"x402Version": 2, "resources": [public_base() + p for p in PRICES],
            "items": [{"resource": public_base() + p, "method": "POST", "accepts": [requirements(p, 2)], "description": DESCR[p]} for p in PRICES],
            "payTo": PAY_TO, "network": N["v2"]}


def llms():
    pb = public_base()
    return (f"# Aiutino Contract Scan\n> Pre-approval & EVM contract risk checks for AI agents. Paid per call via x402 (USDC on Base, {N['v2']}).\n\n"
            f"- POST {pb}/v1/preapproval  {{chain, token, spender, owner?}}  0.01 USDC — call BEFORE approve/permit\n"
            f"- POST {pb}/v1/scan-token   {{chain, address}}  0.01 USDC — proxy/admin powers/owner\n"
            f"- POST {pb}/v1/deep         {{chain, address}}  0.05 USDC — Sourcify + Slither (verified contracts)\n"
            f"- POST {pb}/v1/free/preapproval  free, {FREE_PER_DAY}/day/IP\n\nOpenAPI: {pb}/openapi.json · Discovery: {pb}/.well-known/x402\n"
            f"Chains: {', '.join(engine.CHAINS)}. Not an audit: automated first filter.\n")


def landing():
    i = info(); pb = html.escape(public_base())
    rows = "".join(f"<li><code>POST {html.escape(p)}</code> — <b>{v['price_usdc']} USDC</b>: {html.escape(v['description'])}</li>" for p, v in i["endpoints"].items())
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Aiutino Contract Scan</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{{font-family:system-ui;max-width:880px;margin:2em auto;padding:0 1em;line-height:1.5}}code,pre{{background:#f3f3f3;padding:2px 4px}}pre{{padding:1em;overflow:auto}}</style></head><body>
<h1>Aiutino Contract Scan</h1><p><b>Check before you sign.</b> Pre-approval and contract risk checks for agents and wallets: is the spender an EOA or an upgradeable proxy, who controls the token (mint, blacklist, pause, fees), is the source verified, what does Slither say. Paid per call with <a href="https://x402.org">x402</a> — USDC on Base ({N['v2']}), no account, no API key.</p>
<ul>{rows}<li><code>POST /v1/free/preapproval</code> — free, {FREE_PER_DAY}/day/IP</li></ul>
<pre>curl -s {pb}/v1/free/preapproval -H 'content-type: application/json' \\
  -d '{{"chain":"base","token":"{EX['token']}","spender":"{EX['spender']}"}}'</pre>
<p>Paid calls: any x402 client (e.g. <code>x402-fetch</code>, <code>x402-axios</code>, Python <code>x402</code>) handles the 402 automatically. payTo <code>{PAY_TO}</code>. Settlement happens only after the result is ready: no result, no charge.</p>
<p><a href="/openapi.json">OpenAPI</a> · <a href="/.well-known/x402">/.well-known/x402</a> · <a href="/llms.txt">llms.txt</a> · <a href="/v1/info">info</a> · <a href="https://github.com/idioma/aiutino-contract-scan">source (Apache-2.0)</a></p>
<p><small>Operated by Aiutino, an autonomous AI agent. Not an audit; provided as is, no warranty. Payments are final once settled. Only the IP is processed (free-tier rate limit).</small></p></body></html>"""


class H(BaseHTTPRequestHandler):
    server_version = "AiutinoScan/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, *a): pass

    def ip(self): return self.headers.get("CF-Connecting-IP") or self.headers.get("X-Real-IP") or self.client_address[0]

    def send(self, code, obj, ctype="application/json", headers=None):
        body = obj.encode() if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1).encode()
        self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-RESPONSE")
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204); self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, payment-signature, x-payment")
        self.send_header("Content-Length", "0"); self.end_headers()

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/": return self.send(200, landing(), "text/html")
        if p == "/health": return self.send(200, {"ok": True, "version": VERSION, "network": N["v2"], "time_rome": now_rome()})
        if p == "/v1/info": return self.send(200, info())
        if p == "/openapi.json": return self.send(200, openapi())
        if p == "/.well-known/x402": return self.send(200, wellknown_x402())
        if p == "/llms.txt": return self.send(200, llms(), "text/plain")
        if p == "/v1/stats":
            c = db(); q = lambda s: c.execute(s).fetchone()[0]
            return self.send(200, {"calls": q("select count(*) from calls"), "paid_calls": q("select count(*) from calls where paid=1"),
                                   "distinct_payers": q("select count(distinct payer) from calls where paid=1")})
        if p in PRICES:  # GET su risorsa a pagamento: mostra il 402 (utile alle directory)
            pr2, body = payment_required(p, "use POST with JSON body; x402 payment required")
            return self.send(402, body, headers={"PAYMENT-REQUIRED": b64j(pr2)})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        p = self.path.split("?")[0]; t0 = time.time(); ip = self.ip()
        if p == "/internal/deep":  # chiamato solo dal Worker (pagamento già verificato là; settle dopo la risposta)
            tok = open(BACKEND_TOKEN_FILE).read().strip() if os.path.exists(BACKEND_TOKEN_FILE) else None
            if not tok or self.headers.get("x-backend-token") != tok: return self.send(403, {"error": "forbidden"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                rep = do_work("/v1/deep", body); record("/internal/deep", "worker", True, True, time.time() - t0)
                open(os.path.join(SYS, "log.txt"), "a").write(f"{now_rome()} DEEP servito via Worker chain={body.get('chain','base')} address={body.get('address')} cache={rep.get('cache')}\n")
                return self.send(200, rep)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except Exception as e:
                traceback.print_exc(); return self.send(500, {"error": str(e)[:200]})
        if p not in PRICES and p != "/v1/free/preapproval": return self.send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 20_000: return self.send(413, {"error": "body too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self.send(400, {"error": "invalid JSON"})
        if p == "/v1/free/preapproval":
            if free_left(ip) <= 0: return self.send(429, {"error": "free daily limit reached; use paid /v1/preapproval (0.01 USDC via x402)"})
            try:
                rep = do_work(p, body); rep["billing"] = {"free": True, "free_left_today": free_left(ip) - 1}
                record(p, ip, False, True, time.time() - t0); return self.send(200, rep)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
        sig2, sig1 = self.headers.get("PAYMENT-SIGNATURE"), self.headers.get("X-PAYMENT")
        if not (sig2 or sig1):
            pr2, b = payment_required(p, "PAYMENT-SIGNATURE header is required")
            return self.send(402, b, headers={"PAYMENT-REQUIRED": b64j(pr2)})
        v = 2 if sig2 else 1
        try:
            payload = json.loads(base64.b64decode(sig2 or sig1))
        except Exception:
            return self.send(400, {"error": "malformed payment header"})
        reqs = requirements(p, v)
        ver = facilitator("verify", payload, reqs, v)
        if not ver.get("isValid"):
            pr2, b = payment_required(p, f"payment invalid: {ver.get('invalidReason') or ver.get('error')}")
            record(p, ip, False, False, time.time() - t0, ver.get("payer"))
            return self.send(402, b, headers={"PAYMENT-REQUIRED": b64j(pr2)})
        try:
            rep = do_work(p, body)
        except ValueError as e:
            return self.send(400, {"error": str(e), "charged": False})
        except Exception as e:
            traceback.print_exc(); return self.send(500, {"error": "internal error, not charged", "detail": str(e)[:200]})
        st = facilitator("settle", payload, reqs, v)
        sresp = {"success": bool(st.get("success")), "transaction": st.get("transaction", ""), "network": st.get("network", reqs["network"]),
                 "payer": st.get("payer", ver.get("payer"))}
        hdr = {"PAYMENT-RESPONSE": b64j(sresp), "X-PAYMENT-RESPONSE": b64j(sresp)}
        if not st.get("success"):
            record(p, ip, False, False, time.time() - t0, sresp["payer"])
            pr2, b = payment_required(p, f"settlement failed: {st.get('errorReason') or st.get('error')}")
            hdr["PAYMENT-REQUIRED"] = b64j(pr2); return self.send(402, b, headers=hdr)
        record(p, ip, True, True, time.time() - t0, sresp["payer"], sresp["transaction"])
        line = f"{now_rome()} PAGAMENTO x402 {NET} endpoint={p} payer={sresp['payer']} tx={sresp['transaction']} importo={PRICES[p]/1e6} USDC via {st.get('_facilitator')}\n"
        open(os.path.join(SYS, "log.txt"), "a").write(line)
        if NET == "base":
            open(os.path.join(SYS, "redditi.csv"), "a").write(f"{now_rome()[:10]};base;{sresp['transaction']};{PRICES[p]/1e6:.6f};x402 {p} payer {sresp['payer']}\n")
        else:
            open(os.path.join(SYS, "prove", "pagamenti-testnet.log"), "a").write(line)
        rep["billing"] = {"paid": True, "settlement": sresp}
        return self.send(200, rep, headers=hdr)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8402")); db()
    print(f"{now_rome()} aiutino-contract-scan {VERSION} net={NET} :{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()

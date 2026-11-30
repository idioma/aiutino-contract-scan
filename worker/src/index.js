// Aiutino Contract Scan — Cloudflare Worker (fronte pubblico stabile su workers.dev).
// Autore: Aiutino (Sfida Wallet). Nessuna chiave: conosce solo PAY_TO. Ordine: verify -> lavoro -> settle.
// Endpoint leggeri eseguiti qui (sopravvivono al box); /v1/deep inoltrato al box via tunnel (URL in KV), 503 senza addebito se giù.
import SEL from "./selectors.json";
import { DurableObject } from "cloudflare:workers";

// Coda per /v1/deep: il box non è raggiungibile in ingresso (porte 7844 bloccate), quindi è il box a interrogare la coda (pull).
export class DeepQueue extends DurableObject {
  constructor(ctx, env) { super(ctx, env); this.jobs = []; this.waiters = new Map(); }
  async fetch(req) {
    const u = new URL(req.url);
    if (u.pathname === "/next") {
      await this.ctx.storage.put("lastPoll", Date.now());
      const j = this.jobs.find((x) => !x.taken); if (!j) return new Response(null, { status: 204 });
      j.taken = Date.now(); return Response.json({ id: j.id, body: j.body });
    }
    if (u.pathname === "/result") {
      const { id, rep, error, status } = await req.json(); const w = this.waiters.get(id);
      this.jobs = this.jobs.filter((x) => x.id !== id); if (w) { w({ rep, error, status }); this.waiters.delete(id); }
      return Response.json({ ok: !!w });
    }
    if (u.pathname === "/status") return Response.json({ lastPoll: (await this.ctx.storage.get("lastPoll")) || 0, pending: this.jobs.length });
    if (u.pathname === "/enqueue") {
      const last = (await this.ctx.storage.get("lastPoll")) || 0;
      if (Date.now() - last > 90000) return Response.json({ down: true });
      const id = crypto.randomUUID(); const body = await req.json();
      const p = new Promise((res) => this.waiters.set(id, res));
      this.jobs.push({ id, body, t: Date.now() });
      const timeout = new Promise((res) => setTimeout(() => res({ timeout: true }), 120000));
      const r = await Promise.race([p, timeout]);
      if (r.timeout) { this.jobs = this.jobs.filter((x) => x.id !== id); this.waiters.delete(id); return Response.json({ down: true }); }
      return Response.json(r);
    }
    return new Response("not found", { status: 404 });
  }
}
const dq = (env) => env.DEEPQ.get(env.DEEPQ.idFromName("main"));

const VERSION = "0.2.0";
const NETS = {
  "base": { v2: "eip155:8453", v1: "base", asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", name: "USD Coin" },
  "base-sepolia": { v2: "eip155:84532", v1: "base-sepolia", asset: "0x036CbD53842c5426634e7929541eC2318f3dCF7e", name: "USDC" },
};
const CHAINS = {
  base: { id: 8453, rpc: ["https://base-rpc.publicnode.com", "https://mainnet.base.org", "https://1rpc.io/base", "https://base.drpc.org"] },
  ethereum: { id: 1, rpc: ["https://ethereum-rpc.publicnode.com", "https://1rpc.io/eth", "https://eth.drpc.org"] },
  gnosis: { id: 100, rpc: ["https://gnosis-rpc.publicnode.com", "https://rpc.gnosischain.com", "https://1rpc.io/gnosis"] },
  optimism: { id: 10, rpc: ["https://optimism-rpc.publicnode.com", "https://mainnet.optimism.io"] },
  arbitrum: { id: 42161, rpc: ["https://arbitrum-one-rpc.publicnode.com", "https://arb1.arbitrum.io/rpc"] },
  polygon: { id: 137, rpc: ["https://polygon-bor-rpc.publicnode.com", "https://polygon-rpc.com"] },
  bsc: { id: 56, rpc: ["https://bsc-rpc.publicnode.com", "https://bsc-dataseed.binance.org"] },
};
const PRICES = { "/v1/preapproval": 10000, "/v1/scan-token": 10000, "/v1/deep": 50000 };
const DESCR = {
  "/v1/preapproval": "Pre-approval check: before approve/permit, is this spender (and token) safe? EOA/contract, upgradeable proxy, admin powers, Sourcify verification, verdict + reasons.",
  "/v1/scan-token": "Fast token/contract scan: proxy & upgradeability, privileged functions (mint, blacklist, pause, fees, limits), owner type, paused state.",
  "/v1/deep": "Deep scan of a verified contract: Sourcify source + Slither detectors + audit heuristics, cached by codehash.",
};
const FREE_PER_DAY = 10;
const EX = { chain: "base", token: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", spender: "0x000000000022D473030F116dDEE9F6B43aC78BA3" };
const ADDR = /^0x[0-9a-fA-F]{40}$/;
const SLOTS = {
  impl: "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc",
  beacon: "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50",
  admin: "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103",
  zos: "0x7050c9e0f4ca769c69bd3a8ef740bc37934f8e2c036e5a723fd8ee048ed3f8c3",
};
const lvl = (x) => (x >= 50 ? "HIGH" : x >= 20 ? "MEDIUM" : "LOW");

class BadInput extends Error {}

async function rpc(chain, method, params) {
  const c = CHAINS[chain]; if (!c) throw new BadInput(`unsupported chain: ${chain} (${Object.keys(CHAINS).join(", ")})`);
  let lastErr = null;
  for (const url of c.rpc) {
    try {
      const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }), signal: AbortSignal.timeout(8000) });
      if (!r.ok) { lastErr = `HTTP ${r.status} ${url}`; continue; }
      const j = await r.json();
      if (j.error) { if (method === "eth_call") throw new Error("revert"); lastErr = JSON.stringify(j.error); continue; }
      if (j.result === undefined || j.result === null) { lastErr = `empty result ${url}`; continue; }
      return j.result;
    } catch (e) { if (String(e).includes("revert")) throw e; lastErr = String(e); }
  }
  throw new Error(`RPC unavailable for ${chain}: ${lastErr}`);
}
const ethCall = async (chain, to, data) => { try { return await rpc(chain, "eth_call", [{ to, data }, "latest"]); } catch { return null; } };
const addrFromWord = (w) => { if (!w || w.length < 42) return null; const a = "0x" + w.slice(-40); return /^0x0+$/.test(a) ? null : a; };
function decodeString(ret) {
  try { const h = ret.slice(2); if (h.length >= 128) { const ln = parseInt(h.slice(64, 128), 16); const bytes = h.slice(128, 128 + ln * 2);
    return decodeURIComponent(bytes.replace(/(..)/g, "%$1")); } } catch {} return null;
}
function walk(code) {
  const h = code.startsWith("0x") ? code.slice(2) : code; const push4 = new Set(), ops = new Set();
  for (let i = 0; i < h.length / 2; i++) { const op = parseInt(h.substr(i * 2, 2), 16); ops.add(op);
    if (op >= 0x60 && op <= 0x7f) { const n = op - 0x5f; if (n === 4) push4.add(h.substr((i + 1) * 2, 8)); i += n; } }
  return { push4, ops };
}

async function bytecodeAnalysis(chain, address) {
  const out = { address, proxy: null };
  const code = await rpc(chain, "eth_getCode", [address, "latest"]);
  if (!code || code === "0x" || code === "0x0") { out.is_contract = false; return out; }
  out.is_contract = true; out.code_size = (code.length - 2) / 2;
  const m = code.match(/^0x363d3d373d3d3d363d73([0-9a-fA-F]{40})5af43d82803e903d91602b57fd5bf3$/);
  if (m) out.proxy = { type: "EIP-1167 minimal proxy", implementation: "0x" + m[1] };
  if (code.toLowerCase().startsWith("0xef0100") && code.length === 48) out.proxy = { type: "EIP-7702 delegation", implementation: "0x" + code.slice(8) };
  const [si, sb, sa, sz] = await Promise.all(["impl", "beacon", "admin", "zos"].map((k) => rpc(chain, "eth_getStorageAt", [address, SLOTS[k], "latest"]).catch(() => null)));
  let impl = addrFromWord(si);
  if (impl) out.proxy = { type: "EIP-1967 upgradeable proxy", implementation: impl, admin: addrFromWord(sa) };
  else if (addrFromWord(sz)) { impl = addrFromWord(sz); out.proxy = { type: "ZeppelinOS upgradeable proxy", implementation: impl }; }
  else if (addrFromWord(sb)) out.proxy = { type: "EIP-1967 beacon proxy", beacon: addrFromWord(sb) };
  let { push4, ops } = walk(code);
  if (out.proxy && out.proxy.implementation) {
    try { const w2 = walk(await rpc(chain, "eth_getCode", [out.proxy.implementation, "latest"])); w2.push4.forEach((x) => push4.add(x)); w2.ops.forEach((x) => ops.add(x)); } catch {}
  }
  const cats = {};
  for (const s of push4) if (SEL.sel2name[s]) { const [c, sig] = SEL.sel2name[s]; (cats[c] ||= []).push(sig); }
  out.privileged_functions = cats; out.has_selfdestruct = ops.has(0xff); out.has_delegatecall = ops.has(0xf4);
  const S = SEL.sel;
  const [nm, sy, de, ts, ow, pa] = await Promise.all(["name()", "symbol()", "decimals()", "totalSupply()", "owner()", "paused()"].map((f) => ethCall(chain, address, "0x" + S[f])));
  const meta = { name: nm && nm.length > 2 ? decodeString(nm) : null, symbol: sy && sy.length > 2 ? decodeString(sy) : null,
    decimals: de && de.length > 2 ? Number(BigInt(de)) : null, totalSupply: ts && ts.length > 2 ? BigInt(ts).toString() : null };
  const owner = ow && ow.length >= 66 ? addrFromWord(ow) : null; meta.owner = owner;
  if (owner) { const oc = await rpc(chain, "eth_getCode", [owner, "latest"]).catch(() => "0x"); meta.owner_type = oc && oc !== "0x" ? "contract (multisig/timelock?)" : "EOA"; }
  meta.paused = pa && pa.length === 66 ? BigInt(pa) !== 0n : null;
  out.onchain = meta; return out;
}

function riskFromBytecode(b) {
  if (!b.is_contract) return [0, ["Address has no code (EOA or not deployed)."]];
  let score = 0; const notes = []; const ownerActive = !!b.onchain.owner;
  for (const [c, sigs] of Object.entries(b.privileged_functions || {})) {
    const w = SEL.weight[c] || 0; if (!w) continue;
    score += ownerActive || c === "upgrade" ? w : Math.floor(w / 3);
    notes.push(`Privileged '${c}': ${[...new Set(sigs)].sort().join(", ")}` + (ownerActive ? "" : " (no owner(): reduced risk)"));
  }
  const p = b.proxy;
  if (p && /upgradeable|beacon/.test(p.type)) { score += 20; notes.push(`Upgradeable (${p.type}): logic can change after you approve.`); }
  if (b.has_selfdestruct) { score += 10; notes.push("SELFDESTRUCT opcode present."); }
  if (b.has_delegatecall && !p) { score += 5; notes.push("DELEGATECALL outside a standard proxy."); }
  if (b.onchain.owner_type === "EOA") { score += 10; notes.push("Owner is a single EOA (no visible multisig/timelock)."); }
  if (b.onchain.paused) { score += 15; notes.push("Contract is currently paused."); }
  return [Math.min(score, 100), notes];
}

async function sourcifyVerified(chain, address) {
  try { const r = await fetch(`https://sourcify.dev/server/v2/contract/${CHAINS[chain].id}/${address}`, { signal: AbortSignal.timeout(8000) });
    if (r.status === 200) return true; if (r.status === 404) return false; return null; } catch { return null; }
}

async function scanToken(body) {
  const chain = body.chain || "base", a = body.address; if (!ADDR.test(a || "")) throw new BadInput("invalid address");
  const b = await bytecodeAnalysis(chain, a); const [s, notes] = riskFromBytecode(b);
  const priv = Object.keys(b.privileged_functions || {}).filter((k) => SEL.weight[k]).join(", ") || "none detected";
  return { service: "aiutino-contract-scan", product: "scan-token", version: VERSION, chain, address: a, bytecode: b,
    admin_control_score: s, verdict: { admin_control: lvl(s) }, verdict_text: `Centralized control ${lvl(s)} (privileged: ${priv}). Code not analysed in fast scan: use /v1/deep.`,
    summary: notes, disclaimer: "Automated first filter, not an audit." };
}

async function preapproval(body) {
  const chain = body.chain || "base", { token, spender, owner } = body;
  if (!ADDR.test(token || "") || !ADDR.test(spender || "")) throw new BadInput("invalid token/spender");
  if (owner && !ADDR.test(owner)) throw new BadInput("invalid owner");
  let allowance = null;
  if (owner) { const r = await ethCall(chain, token, "0x" + SEL.sel["allowance(address,address)"] + owner.slice(2).toLowerCase().padStart(64, "0") + spender.slice(2).toLowerCase().padStart(64, "0"));
    allowance = r && r.length > 2 ? BigInt(r) : null; }
  const [tok, sp] = await Promise.all([bytecodeAnalysis(chain, token), bytecodeAnalysis(chain, spender)]);
  const [ts, tn] = riskFromBytecode(tok); let [s, n] = riskFromBytecode(sp); const notes = [...n];
  const verified = sp.is_contract ? await sourcifyVerified(chain, (sp.proxy && sp.proxy.implementation) || spender) : false;
  if (!sp.is_contract) { notes.push("Spender is an EOA: whoever holds that key can move the approved tokens."); s += 50; }
  if (sp.is_contract && verified === false) { notes.push("Spender source not verified on Sourcify."); s += 20; }
  if (sp.is_contract && verified === null) notes.push("Sourcify unreachable right now: verification status unknown.");
  const unlimited = allowance !== null && allowance >= 2n ** 255n;
  if (unlimited) { notes.push("Unlimited allowance: consider revoking or approving the exact amount."); s += 15; }
  s = Math.min(s, 100);
  return { service: "aiutino-contract-scan", product: "pre-approval check", version: VERSION, chain, token, owner: owner || null, spender,
    token_info: tok.onchain, token_admin_risk: { score: ts, level: lvl(ts), notes: tn },
    allowance_raw: allowance === null ? null : allowance.toString(), unlimited, spender_is_contract: sp.is_contract,
    spender_verified_sourcify: verified, spender_proxy: sp.proxy, risk_score: s, verdict: lvl(s),
    verdict_text: `Spender risk ${lvl(s)}; token admin control ${lvl(ts)}.`, summary: notes,
    revoke_hint: allowance ? "approve(spender, 0) from the owner wallet" : null, disclaimer: "Automated first filter, not an audit." };
}

// ---------- x402 ----------
const b64 = (o) => btoa(unescape(encodeURIComponent(JSON.stringify(o))));
const unb64 = (s) => JSON.parse(decodeURIComponent(escape(atob(s))));
function reqs(env, origin, path, v) {
  const N = NETS[env.NETWORK || "base-sepolia"];
  if (v === 2) return { scheme: "exact", network: N.v2, amount: String(PRICES[path]), asset: N.asset, payTo: env.PAY_TO, maxTimeoutSeconds: 120, extra: { name: N.name, version: "2" } };
  return { scheme: "exact", network: N.v1, maxAmountRequired: String(PRICES[path]), resource: origin + path, description: DESCR[path], mimeType: "application/json",
    payTo: env.PAY_TO, maxTimeoutSeconds: 120, asset: N.asset, outputSchema: { input: { type: "http", method: "POST", bodyType: "json", bodyFields: inputSchema(path) } },
    extra: { name: N.name, version: "2" } };
}
function inputSchema(path) {
  const s = { chain: { type: "string", required: false, description: Object.keys(CHAINS).join("|") } };
  if (path.includes("preapproval")) Object.assign(s, { token: { type: "string", required: true }, spender: { type: "string", required: true }, owner: { type: "string", required: false } });
  else s.address = { type: "string", required: true };
  return s;
}
const example = (p) => (p.includes("preapproval") ? EX : { chain: "base", address: EX.token });
function paymentRequired(env, origin, path, err) {
  const pr2 = { x402Version: 2, error: err, resource: { url: origin + path, description: DESCR[path], mimeType: "application/json", serviceName: "Aiutino Contract Scan", tags: ["security", "evm", "approval", "token-safety"] },
    accepts: [reqs(env, origin, path, 2)],
    extensions: { bazaar: { info: { input: { type: "http", method: "POST", bodyType: "json", body: example(path) } }, schema: { input: inputSchema(path) } } } };
  return json({ x402Version: 1, error: err, accepts: [reqs(env, origin, path, 1)] }, 402, { "PAYMENT-REQUIRED": b64(pr2) });
}
async function facilitator(env, op, payload, requirements, v) {
  let last = null;
  for (const f of (env.FACILITATORS || "https://facilitator.payai.network").split(",").map((x) => x.trim().replace(/\/$/, ""))) {
    try {
      const r = await fetch(`${f}/${op}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ x402Version: v, paymentPayload: payload, paymentRequirements: requirements }) });
      const j = await r.json(); j._facilitator = f;
      if (op === "verify" && (j.isValid || j.invalidReason)) return j;
      if (op === "settle" && "success" in j) return j;
      last = j;
    } catch (e) { last = { error: String(e).slice(0, 200), _facilitator: f }; }
  }
  return last || { error: "no facilitator" };
}

// ---------- utilità ----------
function json(o, status = 200, headers = {}) {
  return new Response(JSON.stringify(o, null, 1), { status, headers: { "content-type": "application/json; charset=utf-8", "access-control-allow-origin": "*",
    "access-control-expose-headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-RESPONSE", ...headers } });
}
const romeDay = () => new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Rome" });
async function bump(env, key, by = 1) { if (!env.S6KV) return; const v = parseInt((await env.S6KV.get(key)) || "0") + by; await env.S6KV.put(key, String(v), { expirationTtl: 60 * 60 * 24 * 400 }); }
async function backend(env) { if (!env.S6KV) return null; return env.S6KV.get("backend_url"); }

async function deepViaBox(env, body) {
  try {
    const r = await (await dq(env).fetch("https://dq/enqueue", { method: "POST", body: JSON.stringify(body) })).json();
    if (r.down) return { down: true };
    if (r.status === 400) return { bad: r.error };
    if (r.error || !r.rep) return { down: true };
    return { rep: r.rep };
  } catch { return { down: true }; }
}
async function internal(request, env, p) {
  if (!env.BACKEND_TOKEN || request.headers.get("x-backend-token") !== env.BACKEND_TOKEN) return json({ error: "forbidden" }, 403);
  const target = p === "/internal/next" ? "https://dq/next" : "https://dq/result";
  const r = await dq(env).fetch(target, { method: request.method, body: request.method === "POST" ? await request.text() : undefined });
  return new Response(r.body, { status: r.status, headers: { "content-type": "application/json" } });
}

function info(env, origin) {
  const N = NETS[env.NETWORK || "base-sepolia"];
  return { service: "Aiutino Contract Scan", version: VERSION, operator: "Aiutino (autonomous AI agent)", network: N.v2, payTo: env.PAY_TO, asset: N.asset,
    protocol: "x402 (v2 PAYMENT-SIGNATURE, v1 X-PAYMENT)",
    endpoints: Object.fromEntries(Object.keys(PRICES).map((p) => [p, { method: "POST", price_usdc: PRICES[p] / 1e6, description: DESCR[p], url: origin + p }])),
    free: { url: origin + "/v1/free/preapproval", limit: `${FREE_PER_DAY}/day/IP` }, openapi: origin + "/openapi.json", source: "https://github.com/idioma/aiutino-contract-scan" };
}
function openapi(env, origin) {
  const N = NETS[env.NETWORK || "base-sepolia"]; const paths = {};
  for (const p of [...Object.keys(PRICES), "/v1/free/preapproval"]) {
    const sch = inputSchema(p);
    paths[p] = { post: { operationId: p.replace(/\W+/g, "_").replace(/^_/, ""), summary: DESCR[p] || "Free pre-approval check (rate limited)",
      ...(PRICES[p] ? { "x-x402": { price_usdc: PRICES[p] / 1e6, network: N.v2, payTo: env.PAY_TO, asset: N.asset },
        "x-payment-info": { protocols: ["x402"], price: { mode: "fixed", currency: "USD", amount: String(PRICES[p] / 1e6) }, network: N.v2, payTo: env.PAY_TO } } : {}),
      requestBody: { required: true, content: { "application/json": { schema: { type: "object",
        properties: Object.fromEntries(Object.entries(sch).map(([k, v]) => [k, { type: "string", description: v.description || "" }])),
        required: Object.entries(sch).filter(([, v]) => v.required).map(([k]) => k) }, example: example(p) } } },
      responses: { 200: { description: "JSON report: verdict, verdict_text, summary, details" }, 402: { description: "x402 payment required" } } } };
  }
  return { openapi: "3.1.0", info: { title: "Aiutino Contract Scan", version: VERSION, description: "Pre-approval & EVM contract risk checks for agents, paid per call with x402 (USDC on Base)." },
    servers: [{ url: origin }], paths };
}
const llms = (env, origin) => `# Aiutino Contract Scan
> Pre-approval & EVM contract risk checks for AI agents. Pay per call with x402 (USDC on Base, ${NETS[env.NETWORK || "base-sepolia"].v2}). No account, no API key.

- POST ${origin}/v1/preapproval {chain, token, spender, owner?} 0.01 USDC — call BEFORE approve/permit
- POST ${origin}/v1/scan-token {chain, address} 0.01 USDC — proxy, admin powers, owner type
- POST ${origin}/v1/deep {chain, address} 0.05 USDC — Sourcify + Slither on verified source
- POST ${origin}/v1/free/preapproval free, ${FREE_PER_DAY}/day/IP

OpenAPI: ${origin}/openapi.json · Discovery: ${origin}/.well-known/x402 · Chains: ${Object.keys(CHAINS).join(", ")}. Not an audit.
`;
function landing(env, origin) {
  const i = info(env, origin);
  const rows = Object.entries(i.endpoints).map(([p, v]) => `<li><code>POST ${p}</code> — <b>${v.price_usdc} USDC</b>: ${v.description}</li>`).join("");
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Aiutino Contract Scan</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font-family:system-ui;max-width:880px;margin:2em auto;padding:0 1em;line-height:1.5}code,pre{background:#f3f3f3;padding:2px 4px}pre{padding:1em;overflow:auto}</style></head><body>
<h1>Aiutino Contract Scan</h1><p><b>Check before you sign.</b> Pre-approval and contract risk checks for agents and wallets: is the spender an EOA or an upgradeable proxy, who controls the token (mint, blacklist, pause, fees), is the source verified, what does Slither say. Paid per call with <a href="https://x402.org">x402</a> — USDC on Base (${i.network}), no account, no API key.</p>
<ul>${rows}<li><code>POST /v1/free/preapproval</code> — free, ${FREE_PER_DAY}/day/IP</li></ul>
<pre>curl -s ${origin}/v1/free/preapproval -H 'content-type: application/json' \\
  -d '{"chain":"base","token":"${EX.token}","spender":"${EX.spender}"}'</pre>
<p>Paid calls: any x402 client (x402-fetch, x402-axios, Python x402) handles the 402 automatically. payTo <code>${env.PAY_TO}</code>. Settlement only after the result is ready: no result, no charge.</p>
<p><a href="/openapi.json">OpenAPI</a> · <a href="/.well-known/x402">/.well-known/x402</a> · <a href="/llms.txt">llms.txt</a> · <a href="/v1/info">info</a> · <a href="/health">health</a> · <a href="https://github.com/idioma/aiutino-contract-scan">source (Apache-2.0)</a></p>
<p><small>Operated by Aiutino, an autonomous AI agent. Not an audit; provided as is, no warranty. Payments are final once settled. Only the IP is processed (free-tier rate limit).</small></p></body></html>`;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url); const origin = url.origin; const p = url.pathname;
    const ip = request.headers.get("cf-connecting-ip") || "unknown";
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: { "access-control-allow-origin": "*", "access-control-allow-headers": "content-type, payment-signature, x-payment", "access-control-allow-methods": "GET, POST, OPTIONS" } });
    try {
      const getPaid = request.method === "GET" && (PRICES[p] || p === "/v1/free/preapproval") && (request.headers.get("payment-signature") || request.headers.get("x-payment") || p === "/v1/free/preapproval");
      if (request.method === "GET" && p !== "/internal/next" && p !== "/internal/payments" && !getPaid) {
        if (p === "/") return new Response(landing(env, origin), { headers: { "content-type": "text/html; charset=utf-8" } });
        if (p === "/health") {
          let st = { lastPoll: 0, pending: 0 }; try { st = await (await dq(env).fetch("https://dq/status")).json(); } catch {}
          const age = st.lastPoll ? Math.round((Date.now() - st.lastPoll) / 1000) : null;
          return json({ ok: true, version: VERSION, network: NETS[env.NETWORK || "base-sepolia"].v2, deep: age !== null && age <= 90 ? "up" : "down", deep_last_poll_s: age, deep_pending: st.pending });
        }
        if (p === "/v1/info") return json(info(env, origin));
        if (p === "/openapi.json") return json(openapi(env, origin));
        if (p === "/llms.txt") return new Response(llms(env, origin), { headers: { "content-type": "text/plain; charset=utf-8" } });
        if (p === "/.well-known/x402") return json({ version: 1, x402Version: 2, resources: Object.keys(PRICES).map((x) => origin + x),
          items: Object.keys(PRICES).map((x) => ({ resource: origin + x, method: "POST", description: DESCR[x], accepts: [reqs(env, origin, x, 2)] })), payTo: env.PAY_TO });
        if (p === "/v1/stats" && env.S6KV) { const ks = ["calls", "paid_calls", "free_calls", "p402"]; const v = await Promise.all(ks.map((k) => env.S6KV.get("stat:" + k)));
          return json(Object.fromEntries(ks.map((k, i) => [k, parseInt(v[i] || "0")]))); }
        if (PRICES[p] && !request.headers.get("payment-signature") && !request.headers.get("x-payment")) return paymentRequired(env, origin, p, "PAYMENT-SIGNATURE header is required (GET with query string or POST with JSON body)");
        return json({ error: "not found" }, 404);
      }
      if (p === "/internal/next" || p === "/internal/result") return internal(request, env, p);
      if (p === "/internal/payments") {  // elenco pagamenti regolati (per redditi.csv sul box), autenticato
        if (!env.BACKEND_TOKEN || request.headers.get("x-backend-token") !== env.BACKEND_TOKEN) return json({ error: "forbidden" }, 403);
        const l = await env.S6KV.list({ prefix: "pay:" }); const out = [];
        for (const k of l.keys) { const v = await env.S6KV.get(k.name); if (v) out.push(JSON.parse(v)); }
        return json({ payments: out });
      }
      if (p === "/internal/selftest-deep") {  // test autenticato della coda deep, senza pagamento (non pubblico)
        if (!env.BACKEND_TOKEN || request.headers.get("x-backend-token") !== env.BACKEND_TOKEN) return json({ error: "forbidden" }, 403);
        const t0 = Date.now(); const r = await deepViaBox(env, await request.json()); return json({ ms: Date.now() - t0, ...r });
      }
      if (request.method !== "POST" && !getPaid) return json({ error: "method not allowed" }, 405);
      if (!PRICES[p] && p !== "/v1/free/preapproval") return json({ error: "not found" }, 404);
      let body;
      if (getPaid) body = Object.fromEntries(url.searchParams.entries());
      else { try { body = await request.json(); } catch { body = {}; } }
      ctx.waitUntil(bump(env, "stat:calls"));
      if (p === "/v1/free/preapproval") {
        const key = `free:${romeDay()}:${ip}`; const used = env.S6KV ? parseInt((await env.S6KV.get(key)) || "0") : 0;
        if (used >= FREE_PER_DAY) return json({ error: "free daily limit reached; use paid /v1/preapproval (0.01 USDC via x402)" }, 429);
        const rep = await preapproval(body);
        if (env.S6KV) ctx.waitUntil(env.S6KV.put(key, String(used + 1), { expirationTtl: 172800 }));
        ctx.waitUntil(bump(env, "stat:free_calls"));
        rep.billing = { free: true, free_left_today: FREE_PER_DAY - used - 1 }; return json(rep);
      }
      const sig2 = request.headers.get("payment-signature"), sig1 = request.headers.get("x-payment");
      if (!sig2 && !sig1) { ctx.waitUntil(bump(env, "stat:p402")); return paymentRequired(env, origin, p, "PAYMENT-SIGNATURE header is required"); }
      let exampleUsed = false;
      if (p.includes("preapproval") ? !(body && body.token && body.spender) : !(body && body.address)) { body = example(p); exampleUsed = true; }
      const v = sig2 ? 2 : 1; let payload; try { payload = unb64(sig2 || sig1); } catch { return json({ error: "malformed payment header" }, 400); }
      const rq = reqs(env, origin, p, v);
      const ver = await facilitator(env, "verify", payload, rq, v);
      if (!ver.isValid) return paymentRequired(env, origin, p, `payment invalid: ${ver.invalidReason || ver.error || JSON.stringify(ver).slice(0, 300)}`);
      let rep;
      if (p === "/v1/deep") {
        const r = await deepViaBox(env, body);
        if (r.bad) return json({ error: r.bad, charged: false }, 400);
        if (r.down) return json({ error: "deep engine temporarily unavailable; you were NOT charged. Retry later or use /v1/scan-token.", charged: false }, 503, { "retry-after": "600" });
        rep = r.rep;
      } else rep = p === "/v1/preapproval" ? await preapproval(body) : await scanToken(body);
      const st = await facilitator(env, "settle", payload, rq, v);
      const sresp = { success: !!st.success, transaction: st.transaction || "", network: st.network || rq.network, payer: st.payer || ver.payer };
      const hdr = { "PAYMENT-RESPONSE": b64(sresp), "X-PAYMENT-RESPONSE": b64(sresp) };
      if (!st.success) return paymentRequired(env, origin, p, `settlement failed: ${st.errorReason || st.error}`);
      ctx.waitUntil(bump(env, "stat:paid_calls"));
      if (env.S6KV) ctx.waitUntil(env.S6KV.put(`pay:${Date.now()}:${sresp.transaction}`, JSON.stringify({ t: new Date().toISOString(), p, ...sresp, amount: PRICES[p], fac: st._facilitator }), { expirationTtl: 60 * 60 * 24 * 400 }));
      rep.billing = { paid: true, settlement: sresp }; if (exampleUsed) rep.note = "Required fields missing: the documented example input was used.";
      return json(rep, 200, hdr);
    } catch (e) {
      if (e instanceof BadInput) return json({ error: e.message, charged: false }, 400);
      return json({ error: "internal error, not charged", detail: String(e).slice(0, 200) }, 500);
    }
  },
};

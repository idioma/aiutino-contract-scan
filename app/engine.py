"""Aiutino Contract Scan — motore di analisi rapida di smart contract EVM.
Autore: Aiutino (Sfida Wallet). Licenza: Apache-2.0.
Nessuna chiave privata: solo letture RPC pubbliche, Sourcify e Slither locale.
"""
import json, os, re, shutil, subprocess, tempfile, time
import requests
from Crypto.Hash import keccak

CHAINS = {
    "base": {"id": 8453, "rpc": os.environ.get("RPC_BASE", "https://mainnet.base.org")},
    "ethereum": {"id": 1, "rpc": os.environ.get("RPC_ETH", "https://ethereum-rpc.publicnode.com")},
    "gnosis": {"id": 100, "rpc": os.environ.get("RPC_GNOSIS", "https://rpc.gnosischain.com")},
    "optimism": {"id": 10, "rpc": "https://mainnet.optimism.io"},
    "arbitrum": {"id": 42161, "rpc": "https://arb1.arbitrum.io/rpc"},
    "polygon": {"id": 137, "rpc": "https://polygon-rpc.com"},
    "bsc": {"id": 56, "rpc": "https://bsc-dataseed.binance.org"},
}
ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
SOLC_DIR = os.path.expanduser("~/.solc-select/artifacts")
VENV_BIN = os.environ.get("SCAN_VENV_BIN", "/workspace/aiutino-sfida/.venv/bin")


def k256(data: bytes) -> bytes:
    h = keccak.new(digest_bits=256); h.update(data); return h.digest()


def sel(sig: str) -> str:
    return k256(sig.encode()).hex()[:8]


# Selettori "privilegiati" che cambiano il rischio per chi detiene/approva il token.
RISKY_SIGS = {
    "mint": ["mint(address,uint256)", "mint(uint256)", "mintTo(address,uint256)", "issue(uint256)"],
    "blacklist": ["blacklist(address)", "addToBlacklist(address)", "setBlacklist(address,bool)", "addBlackList(address)",
                  "setBots(address[],bool)", "blockBots(address[])", "setBlacklisted(address,bool)"],
    "pause": ["pause()", "unpause()", "setPaused(bool)"],
    "fee_change": ["setFee(uint256)", "setTaxFee(uint256)", "setFees(uint256,uint256)", "setBuyFee(uint256)", "setSellFee(uint256)",
                   "setTax(uint256)", "updateFees(uint256,uint256)", "setTaxes(uint256,uint256)", "excludeFromFee(address)"],
    "tx_limits": ["setMaxTxAmount(uint256)", "setMaxWalletSize(uint256)", "setMaxWallet(uint256)", "removeLimits()"],
    "trading_switch": ["openTrading()", "enableTrading()", "setTradingEnabled(bool)", "setTrading(bool)"],
    "upgrade": ["upgradeTo(address)", "upgradeToAndCall(address,bytes)", "changeImplementation(address)"],
    "owner_control": ["transferOwnership(address)", "owner()", "renounceOwnership()"],
    "admin_burn": ["burnFrom(address,uint256)", "destroyBlackFunds(address)", "wipe(address)"],
    "permit": ["permit(address,address,uint256,uint256,uint8,bytes32,bytes32)"],
    "rescue": ["withdrawStuckTokens(address)", "rescueTokens(address,uint256)", "clearStuckBalance()", "sweep(address)"],
}
SEL2NAME = {sel(s): (cat, s) for cat, sigs in RISKY_SIGS.items() for s in sigs}
WEIGHT = {"mint": 15, "blacklist": 20, "pause": 10, "fee_change": 20, "tx_limits": 10, "trading_switch": 15,
          "upgrade": 20, "admin_burn": 25, "rescue": 5, "owner_control": 0, "permit": 0}

EIP1967_IMPL = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
EIP1967_BEACON = "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
ZOS_IMPL = "0x7050c9e0f4ca769c69bd3a8ef740bc37934f8e2c036e5a723fd8ee048ed3f8c3"
EIP1967_ADMIN = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"


class RPC:
    def __init__(self, chain):
        if chain not in CHAINS:
            raise ValueError(f"chain non supportata: {chain} (supportate: {', '.join(CHAINS)})")
        self.url = CHAINS[chain]["rpc"]; self.chain = chain; self.chain_id = CHAINS[chain]["id"]

    def call(self, method, params):
        r = requests.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=20)
        j = r.json()
        if "error" in j:
            raise RuntimeError(j["error"])
        return j["result"]

    def code(self, a): return self.call("eth_getCode", [a, "latest"])
    def slot(self, a, s): return self.call("eth_getStorageAt", [a, s, "latest"])

    def eth_call(self, to, data):
        try:
            return self.call("eth_call", [{"to": to, "data": data}, "latest"])
        except Exception:
            return None


def _addr_from_word(w):
    if not w or w in ("0x", "0x0"): return None
    a = "0x" + w[-40:]
    return None if int(a, 16) == 0 else a


def _decode_string(ret):
    try:
        b = bytes.fromhex(ret[2:])
        if len(b) >= 64:
            ln = int.from_bytes(b[32:64], "big"); return b[64:64 + ln].decode("utf-8", "replace")
        return b.rstrip(b"\0").decode("utf-8", "replace")
    except Exception:
        return None


def walk_opcodes(code_hex):
    """Restituisce (set di PUSH4, set di opcode) saltando i dati dei PUSH."""
    b = bytes.fromhex(code_hex[2:] if code_hex.startswith("0x") else code_hex)
    i, push4, ops = 0, set(), set()
    while i < len(b):
        op = b[i]; ops.add(op)
        if 0x60 <= op <= 0x7f:
            n = op - 0x5f
            if n == 4: push4.add(b[i + 1:i + 5].hex())
            i += n
        i += 1
    return push4, ops


def bytecode_analysis(rpc, address):
    out = {"address": address, "findings": [], "proxy": None}
    code = rpc.code(address)
    if code in ("0x", "0x0", None):
        out["is_contract"] = False
        return out
    out["is_contract"] = True; out["code_size"] = (len(code) - 2) // 2
    # EIP-7702 delegated EOA
    if code.lower().startswith("0xef0100") and len(code) == 2 + 46:
        out["proxy"] = {"type": "EIP-7702 delegation", "implementation": "0x" + code[8:]}
    # EIP-1167
    m = re.match(r"^0x363d3d373d3d3d363d73([0-9a-fA-F]{40})5af43d82803e903d91602b57fd5bf3$", code)
    if m:
        out["proxy"] = {"type": "EIP-1167 minimal proxy", "implementation": "0x" + m.group(1)}
    impl = _addr_from_word(rpc.slot(address, EIP1967_IMPL))
    if impl:
        admin = _addr_from_word(rpc.slot(address, EIP1967_ADMIN))
        out["proxy"] = {"type": "EIP-1967 upgradeable proxy", "implementation": impl, "admin": admin}
    if not impl:
        zimpl = _addr_from_word(rpc.slot(address, ZOS_IMPL))
        if zimpl:
            out["proxy"] = {"type": "ZeppelinOS upgradeable proxy", "implementation": zimpl}
            impl = zimpl
    beacon = _addr_from_word(rpc.slot(address, EIP1967_BEACON))
    if beacon and not impl:
        out["proxy"] = {"type": "EIP-1967 beacon proxy", "beacon": beacon}
    push4, ops = walk_opcodes(code)
    if out["proxy"] and out["proxy"].get("implementation"):
        try:
            p2, o2 = walk_opcodes(rpc.code(out["proxy"]["implementation"])); push4 |= p2; ops |= o2
        except Exception:
            pass
    cats = {}
    for s in push4:
        if s in SEL2NAME:
            c, sig = SEL2NAME[s]; cats.setdefault(c, []).append(sig)
    out["privileged_functions"] = cats
    out["has_selfdestruct"] = 0xff in ops
    out["has_delegatecall"] = 0xf4 in ops
    # letture on-chain
    meta = {}
    for name, sig in (("name", "name()"), ("symbol", "symbol()")):
        r = rpc.eth_call(address, "0x" + sel(sig)); meta[name] = _decode_string(r) if r and len(r) > 2 else None
    for name, sig in (("decimals", "decimals()"), ("totalSupply", "totalSupply()")):
        r = rpc.eth_call(address, "0x" + sel(sig))
        meta[name] = int(r, 16) if r and len(r) > 2 else None
    r = rpc.eth_call(address, "0x" + sel("owner()"))
    owner = _addr_from_word(r) if r and len(r) >= 66 else None
    meta["owner"] = owner
    if owner:
        oc = rpc.code(owner)
        meta["owner_type"] = "contract (multisig/timelock?)" if oc not in ("0x", "0x0") else "EOA"
    r = rpc.eth_call(address, "0x" + sel("paused()"))
    meta["paused"] = bool(int(r, 16)) if r and len(r) == 66 else None
    out["onchain"] = meta
    return out


def risk_from_bytecode(b):
    score, notes = 0, []
    if not b.get("is_contract"):
        return 0, ["Address has no code (EOA or not deployed)."]
    owner_active = bool(b["onchain"].get("owner"))
    for c, sigs in b.get("privileged_functions", {}).items():
        w = WEIGHT.get(c, 0)
        if not w: continue
        eff = w if owner_active or c == "upgrade" else w // 3
        score += eff
        notes.append(f"Privileged '{c}': {', '.join(sorted(set(sigs)))}" + ("" if owner_active else " (no owner(): reduced risk)"))
    p = b.get("proxy")
    if p and "upgradeable" in p.get("type", "") or (p and "beacon" in p.get("type", "")):
        score += 20; notes.append(f"Upgradeable ({p['type']}): logic can change after you approve.")
    if b.get("has_selfdestruct"): score += 10; notes.append("SELFDESTRUCT opcode present.")
    if b.get("has_delegatecall") and not p: score += 5; notes.append("DELEGATECALL outside a standard proxy.")
    if b["onchain"].get("owner_type") == "EOA":
        score += 10; notes.append("Owner is a single EOA (no visible multisig/timelock).")
    if b["onchain"].get("paused"): score += 15; notes.append("Contract is currently paused.")
    return min(score, 100), notes


# --- Sourcify + Slither + euristiche sul sorgente ---------------------------------
def sourcify(chain_id, address):
    url = f"https://sourcify.dev/server/v2/contract/{chain_id}/{address}?fields=sources,compilation"
    r = requests.get(url, timeout=25)
    if r.status_code != 200:
        return None
    return r.json()


SRC_PATTERNS = [
    (r"\btx\.origin\b", "medium", "Uso di tx.origin (autenticazione aggirabile via phishing/contratti intermedi)."),
    (r"\becrecover\s*\(", "info", "ecrecover usato: verificare controllo address(0), malleabilità s e replay (chainId/nonce/deadline)."),
    (r"\bselfdestruct\s*\(", "medium", "selfdestruct presente."),
    (r"\.delegatecall\s*\(", "medium", "delegatecall verso indirizzo: verificare che il target non sia controllabile."),
    (r"latestRoundData\s*\(", "info", "Oracolo Chainlink: verificare staleness (updatedAt), answer>0 e sequencer L2."),
    (r"balanceOf\s*\(\s*address\s*\(\s*this\s*\)\s*\)", "info", "Dipendenza da balanceOf(address(this)): possibile manipolazione con donazioni."),
    (r"\bunchecked\s*\{", "info", "Blocchi unchecked: verificare le ipotesi sugli intervalli."),
    (r"uint(8|16|32|64|96|128)\s*\(", "info", "Downcast espliciti: verificare overflow silenziosi (usare SafeCast)."),
    (r"function\s+initialize\s*\([^)]*\)\s*(public|external)(?![^{]*initializer)", "high", "initialize() pubblico senza modifier initializer: front-run/re-init."),
    (r"block\.timestamp\s*%|blockhash\s*\(|block\.prevrandao", "medium", "Casualità derivata da dati di blocco (manipolabile)."),
    (r"\.call\{value:", "info", "Chiamate esterne con valore: verificare reentrancy e checks-effects-interactions."),
    (r"tload|tstore|transient\s", "info", "Stato transient (EIP-1153): verificare che i flag vengano azzerati in ogni percorso."),
    (r"_isExcludedFromFee|isExcludedFromFee|_taxFee|sellFee|buyFee", "info", "Logica di tassa sui trasferimenti (fee-on-transfer) modificabile."),
    (r"_isBlacklisted|isBot|blacklist", "info", "Logica di blacklist: l'owner può bloccare indirizzi."),
]


def source_heuristics(sources):
    found = []
    for path, src in sources.items():
        if "/node_modules/" in path or "@openzeppelin" in path or "/lib/" in path: continue
        code = re.sub(r"//.*?$|/\*.*?\*/", "", src, flags=re.S | re.M)
        for pat, sev, msg in SRC_PATTERNS:
            for m in re.finditer(pat, code):
                if "initialize" in pat and re.search(r"initializ|_init", code[m.end():m.end() + 500].split("function", 1)[0][1:] if False else code[m.end():m.end() + 400]):
                    continue
                line = code[:m.start()].count("\n") + 1
                found.append({"severity": sev, "file": path, "line": line, "issue": msg}); break
    return found


def _ensure_solc(version):
    v = version.split("+")[0]
    exe = os.path.join(SOLC_DIR, f"solc-{v}", f"solc-{v}")
    if not os.path.exists(exe):
        subprocess.run([f"{VENV_BIN}/solc-select", "install", v], capture_output=True, timeout=120)
    return exe if os.path.exists(exe) else None


def run_slither(sources, compilation, timeout=150):
    solc = _ensure_solc(compilation.get("compilerVersion", ""))
    if not solc:
        return {"error": "versione solc non disponibile"}
    d = tempfile.mkdtemp(prefix="scan-")
    try:
        for p, s in sources.items():
            fp = os.path.join(d, p.lstrip("/"))
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            open(fp, "w").write(s)
        target = compilation["fullyQualifiedName"].rsplit(":", 1)[0].lstrip("/")
        remaps = " ".join(compilation.get("compilerSettings", {}).get("remappings", []) or [])
        evm = compilation.get("compilerSettings", {}).get("evmVersion")
        solc_args = f"--allow-paths {d}"
        if evm: solc_args += f" --evm-version {evm}"
        if compilation.get("compilerSettings", {}).get("viaIR"): solc_args += " --via-ir"
        cmd = [f"{VENV_BIN}/slither", target, "--solc", solc, "--solc-args", solc_args, "--json", "-",
               "--exclude-informational", "--exclude-optimization", "--exclude-dependencies"]
        if remaps: cmd += ["--solc-remaps", remaps]
        r = subprocess.run(cmd, cwd=d, capture_output=True, text=True, timeout=timeout)
        try:
            j = json.loads(r.stdout)
        except Exception:
            return {"error": "slither non ha prodotto JSON", "stderr_tail": r.stderr[-400:]}
        dets = (j.get("results") or {}).get("detectors", [])
        res = []
        for x in dets:
            res.append({"check": x.get("check"), "impact": x.get("impact"), "confidence": x.get("confidence"),
                        "description": (x.get("description") or "").strip()[:400]})
        order = {"High": 0, "Medium": 1, "Low": 2}
        res.sort(key=lambda x: order.get(x["impact"], 3))
        return {"ok": j.get("success", False), "count": len(res), "detectors": res[:40]}
    except subprocess.TimeoutExpired:
        return {"error": f"slither oltre {timeout}s"}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def codehash(chain, address):
    c = RPC(chain).code(address)
    return None if c in ("0x", "0x0", None) else "0x" + k256(bytes.fromhex(c[2:])).hex()


def scan(chain="base", address=None, source=None, full=True):
    t0 = time.time()
    rep = {"service": "aiutino-contract-scan", "version": "0.1.0", "chain": chain, "address": address,
           "disclaimer": "Automated first filter, not an audit."}
    score, notes = 0, []
    if address:
        if not ADDR_RE.match(address): raise ValueError("address non valido")
        rpc = RPC(chain)
        b = bytecode_analysis(rpc, address)
        rep["bytecode"] = b
        s, n = risk_from_bytecode(b); score += s; notes += n
        if full and b.get("is_contract"):
            target = address
            if b.get("proxy") and b["proxy"].get("implementation"): target = b["proxy"]["implementation"]
            sf = sourcify(rpc.chain_id, target)
            if sf and sf.get("sources"):
                srcs = {p: v.get("content", "") for p, v in sf["sources"].items()}
                rep["verified_source"] = {"sourcify": True, "contract": sf["compilation"].get("name"),
                                          "compiler": sf["compilation"].get("compilerVersion"), "files": len(srcs)}
                rep["source_heuristics"] = source_heuristics(srcs)
                rep["slither"] = run_slither(srcs, sf["compilation"])
            else:
                rep["verified_source"] = {"sourcify": False}
                score += 15; notes.append("Source not verified on Sourcify: code cannot be reviewed.")
    elif source:
        if len(source) > 200_000: raise ValueError("sorgente troppo grande (max 200 KB)")
        m = re.search(r"pragma\s+solidity\s*[\^>=~ ]*\s*(0\.\d+\.\d+)", source)
        ver = m.group(1) if m else "0.8.28"
        name = (re.findall(r"\bcontract\s+(\w+)", source) or ["Main"])[-1]
        srcs = {"Main.sol": source}
        rep["source_heuristics"] = source_heuristics(srcs)
        if full:
            rep["slither"] = run_slither(srcs, {"compilerVersion": ver, "fullyQualifiedName": f"Main.sol:{name}"})
    else:
        raise ValueError("serve 'address' oppure 'source'")
    code_score = 0
    for f in rep.get("source_heuristics", []):
        code_score += {"high": 15, "medium": 7}.get(f["severity"], 0)
    sl = rep.get("slither") or {}
    for d in sl.get("detectors", []):
        code_score += {"High": 10, "Medium": 4}.get(d["impact"], 0)
    admin = min(score, 100); code_score = min(code_score, 100)
    lvl = lambda x: "HIGH" if x >= 50 else "MEDIUM" if x >= 20 else "LOW"
    rep["admin_control_score"] = admin
    rep["code_risk_score"] = code_score
    rep["risk_score"] = max(admin, code_score)
    rep["verdict"] = {"admin_control": lvl(admin), "code_risk": lvl(code_score)}
    hi = [d for d in sl.get("detectors", []) if d["impact"] in ("High", "Medium")]
    priv = ", ".join(k for k in rep.get("bytecode", {}).get("privileged_functions", {}) if WEIGHT.get(k)) or "none detected"
    nheur = sum(1 for f in rep.get("source_heuristics", []) if f["severity"] in ("high", "medium"))
    if full or source:
        code_txt = f"code risk {lvl(code_score)} ({len(hi)} Slither High/Medium findings, {nheur} high/medium heuristics)"
    else:
        code_txt = "code NOT analysed (fast scan: bytecode only; /v1/deep adds Sourcify+Slither+heuristics)"
    rep["verdict_text"] = f"Centralized control {lvl(admin)} (privileged: {priv}); {code_txt}."
    rep["summary"] = notes
    rep["elapsed_s"] = round(time.time() - t0, 2)
    return rep


def approval_check(chain, token, owner, spender):
    for a in (token, spender):
        if not ADDR_RE.match(a or ""): raise ValueError("indirizzo non valido (token/spender)")
    if owner and not ADDR_RE.match(owner): raise ValueError("owner non valido")
    rpc = RPC(chain)
    allowance = None
    if owner:
        data = "0x" + sel("allowance(address,address)") + owner[2:].lower().rjust(64, "0") + spender[2:].lower().rjust(64, "0")
        r = rpc.eth_call(token, data)
        allowance = int(r, 16) if r and len(r) > 2 else None
    tok = bytecode_analysis(rpc, token)
    ts_, tn = risk_from_bytecode(tok)
    dec = rpc.eth_call(token, "0x" + sel("decimals()"))
    dec = int(dec, 16) if dec and len(dec) > 2 else None
    sp = bytecode_analysis(rpc, spender)
    s, n = risk_from_bytecode(sp)
    unlimited = allowance is not None and allowance >= 2 ** 255
    sf = sourcify(rpc.chain_id, spender) if sp.get("is_contract") else None
    notes = list(n)
    if not sp.get("is_contract"): notes.append("Spender is an EOA: whoever holds that key can move the approved tokens."); s += 50
    if sp.get("is_contract") and not sf: notes.append("Spender source not verified on Sourcify."); s += 20
    if unlimited: notes.append("Unlimited allowance: consider revoking or approving the exact amount."); s += 15
    s = min(s, 100)
    lvl = lambda x: "HIGH" if x >= 50 else "MEDIUM" if x >= 20 else "LOW"
    return {"service": "aiutino-contract-scan", "product": "pre-approval check", "chain": chain, "token": token, "owner": owner, "spender": spender,
            "token_info": tok.get("onchain"), "token_admin_risk": {"score": ts_, "level": lvl(ts_), "notes": tn},
            "allowance_raw": str(allowance) if allowance is not None else None, "decimals": dec, "unlimited": unlimited,
            "spender_is_contract": sp.get("is_contract"), "spender_verified_sourcify": bool(sf),
            "spender_proxy": sp.get("proxy"), "risk_score": s,
            "verdict": lvl(s), "verdict_text": f"Spender risk {lvl(s)}; token admin control {lvl(ts_)}.", "summary": notes,
            "revoke_hint": "approve(spender, 0) from the owner wallet" if allowance else None}


if __name__ == "__main__":
    import sys
    print(json.dumps(scan(sys.argv[1], sys.argv[2]), indent=1, ensure_ascii=False))

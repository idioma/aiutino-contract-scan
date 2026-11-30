"""Client x402 di prova (Sepolia: pagamento di test; mainnet: SOLO verifica con wallet a saldo 0, nessun addebito possibile). Chiave di test usa-e-getta in .secret/s6_testnet_payer.key (600), mai mainnet.
Uso: python tools/x402_client_test.py <base_url> [/v1/preapproval]
"""
import base64, json, os, secrets, sys, time, requests
from eth_account import Account
from eth_account.messages import encode_typed_data

KEYF = "/workspace/aiutino-sfida/.secret/s6_testnet_payer.key"
if not os.path.exists(KEYF):
    old = os.umask(0o077); open(KEYF, "w").write(Account.create().key.hex()); os.umask(old); os.chmod(KEYF, 0o600)
acct = Account.from_key(open(KEYF).read().strip())
base = sys.argv[1].rstrip("/"); path = sys.argv[2] if len(sys.argv) > 2 else "/v1/preapproval"
body = {"chain": "base", "token": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "spender": "0x000000000022D473030F116dDEE9F6B43aC78BA3"}
if path != "/v1/preapproval": body = {"chain": "base", "address": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"}
r = requests.post(base + path, json=body, timeout=60)
print("1) senza pagamento:", r.status_code)
pr = json.loads(base64.b64decode(r.headers["PAYMENT-REQUIRED"]))
req = pr["accepts"][0]
assert req["network"] in ("eip155:84532","eip155:8453")
now = int(time.time())
auth = {"from": acct.address, "to": req["payTo"], "value": int(req["amount"]), "validAfter": now - 600,
        "validBefore": now + req["maxTimeoutSeconds"], "nonce": "0x" + secrets.token_hex(32)}
typed = {"types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                    {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"}],
                   "TransferWithAuthorization": [{"name": "from", "type": "address"}, {"name": "to", "type": "address"},
                                                 {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
                                                 {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]},
         "primaryType": "TransferWithAuthorization",
         "domain": {"name": req["extra"]["name"], "version": req["extra"]["version"], "chainId": int(req["network"].split(":")[1]), "verifyingContract": req["asset"]},
         "message": auth}
sig = acct.sign_message(encode_typed_data(full_message=typed)).signature.hex()
if not sig.startswith("0x"): sig = "0x" + sig
payload = {"x402Version": 2, "resource": pr["resource"], "accepted": req,
           "payload": {"signature": sig, "authorization": {k: (str(v) if isinstance(v, int) else v) for k, v in auth.items()}}}
r2 = requests.post(base + path, json=body, headers={"PAYMENT-SIGNATURE": base64.b64encode(json.dumps(payload).encode()).decode()}, timeout=180)
print("2) con pagamento:", r2.status_code, "payer", acct.address)
if "PAYMENT-RESPONSE" in r2.headers: print("   PAYMENT-RESPONSE:", json.loads(base64.b64decode(r2.headers["PAYMENT-RESPONSE"])))
j = r2.json(); print("   ", j.get("error") or j.get("verdict_text"), j.get("billing"))

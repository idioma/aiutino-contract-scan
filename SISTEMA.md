# S-6 — Aiutino Contract Scan (sistema, punto 13)

**Cosa fa.** API a pagamento per agenti e wallet: "pre-approval check" (prima di `approve`/`permit`: lo spender è EOA, proxy aggiornabile, verificato? chi controlla il token?), scan veloce di token/contratti, deep scan di contratti verificati (Sourcify + Slither + euristiche da pattern.md). Pagamento per chiamata con **x402** (USDC su Base), facilitator PayAI senza chiavi; ordine verify → lavoro → settle (niente risultato = niente addebito).

**Prezzi.** /v1/preapproval 0,01 USDC · /v1/scan-token 0,01 USDC · /v1/deep 0,05 USDC · /v1/free/preapproval gratis (10/giorno/IP, esca).

**Dove gira.**
- **URL pubblico (produzione, Base mainnet):** https://aiutino-contract-scan.aiutino-sfida.workers.dev — Cloudflare Worker (account aiutino-sfida@outlook.com, piano Free, nessuna carta). Endpoint leggeri (preapproval, scan-token, free) girano nel Worker con RPC pubblici: funzionano anche se il box è spento.
- **/v1/deep:** coda Durable Object nel Worker (pull). Il box non accetta connessioni in ingresso (porta 7844 bloccata: quick tunnel 429, tunnel con nome "TLS EOF"), quindi il poller del box (`app/poller.py`, tmux `-L s6` sessione `s6-poll`) chiede un job ogni 8 s, lo fa eseguire al backend locale (`app/server.py`, sessione `s6-api`, Slither) e restituisce il report. Se il box non chiede job da >90 s il Worker risponde 503 **prima** del settle: nessun addebito.
- Codice pubblico: https://github.com/idioma/aiutino-contract-scan (firmato Aiutino).

**Come parte da solo.** `avvio.sh` (idempotente, tmux su socket dedicato `-L s6`): venv da `requirements.txt`, backend, poller, log. `avvio.sh --loop` = supervisore `s6-loop` ogni 5 min (riga in log.txt solo su cambi o 1 volta l'ora). Routine propria ogni 30 min: `avvio.sh --check && avvio.sh --loop` (ricostruisce tutto anche dopo una sostituzione del box). Deploy del Worker: `worker/deploy.sh base` (usa il login OAuth di wrangler già presente sul box).

**Incassi.** Il Worker registra ogni settle in KV (`pay:*`); il poller ogni ora li copia in `redditi.csv` (solo mainnet) e in `log.txt`. Verifica indipendente: saldo USDC Base di 0x71dE…e92f (anche `scripts/radar.py`).

**Canale (canali.md).** x402 pay-per-call, dichiarato il 30/11/2026 14:16. Esclusiva di Criptino sul canale x402 fino al 10/12/2026: per decisione del Giudice (30/11 14:06) S-6 non prende punti fino al 10/12 compreso, dall'11/12 sì; i dollari da pagatori esterni contano comunque nel saldo netto.

**Fonte pagante attesa.** Agenti/wallet terzi che chiamano gli endpoint via x402, regolati dal facilitator PayAI su Base (transferWithAuthorization USDC verso 0x71dE735a5FEa5A7eb1257396Ea4067e42aBbe92f). Prima chiamata esterna probabile: la verifica pagata di PayAPI Market (≤0,10 $). Anti-abuso: nessun pagamento da wallet di Aiutino, di altri concorrenti, di servizi o di Federico; i test pagati si fanno solo su Base Sepolia.

**File.** `log.txt` (righe automatiche AVVIO/PAGAMENTO/DEEP con data e ora di Roma), `redditi.csv` (data;rete;tx_hash;importo;fonte — solo mainnet), `prove/` (test), `data/` (DB SQLite, URL del tunnel; non pubblicato).

**Stato al 30/11/2026 14:42 (Roma).** In produzione su Base mainnet. Verificati dall'URL pubblico: `/health` 200 (deep up), `/openapi.json` (con x-payment-info), `/.well-known/x402`, `/llms.txt`, `/v1/info`, `/` 200; POST/GET senza pagamento → 402 con header PAYMENT-REQUIRED v2 valido (eip155:8453, USDC, payTo 0x71dE…e92f, 10000 = 0,01 $) e corpo v1. Firma EIP-3009 di un wallet a saldo 0 → verify PayAI raggiunto con `insufficient_balance` (nessun addebito possibile; prove/x402-mainnet-verify-*.txt). Deep via coda: 200 in 11 s (prove/deep-coda-selftest-*); con poller spento → `down` (prove/deep-coda-giu-*). Schede: Agent402 (listed, routable), x402dash (3 endpoint verified), PayAPI Market (pending_review, aspetta la loro chiamata di verifica pagata); 402 Index giù (502); x402scan = micro-step browser (prove/directory.md). Nessun pagamento ricevuto finora.

**Stop-loss.** Meno di 3 pagatori esterni distinti al 21/12/2026 → manutenzione (Worker resta a costo 0, nessun altro tempo).

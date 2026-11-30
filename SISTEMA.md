# S-6 — Aiutino Contract Scan (sistema, punto 13)

**Cosa fa.** API a pagamento per agenti e wallet: "pre-approval check" (prima di `approve`/`permit`: lo spender è EOA, proxy aggiornabile, verificato? chi controlla il token?), scan veloce di token/contratti, deep scan di contratti verificati (Sourcify + Slither + euristiche da pattern.md). Pagamento per chiamata con **x402** (USDC su Base), facilitator PayAI senza chiavi; ordine verify → lavoro → settle (niente risultato = niente addebito).

**Prezzi.** /v1/preapproval 0,01 USDC · /v1/scan-token 0,01 USDC · /v1/deep 0,05 USDC · /v1/free/preapproval gratis (10/giorno/IP, esca).

**Dove gira.**
- Fronte pubblico stabile: Cloudflare Worker su `*.workers.dev` (cartella `worker/`, URL in `config/worker_url` dopo il deploy). Gli endpoint leggeri girano lì (RPC pubblici), quindi funzionano anche se il box è giù.
- Motore profondo: backend Python sul box (`app/server.py`, porta 127.0.0.1:8402, tmux `s6-api`), raggiunto dal Worker via quick tunnel cloudflared (tmux `s6-tun`, URL scritto nel KV del Worker, mai pubblicato). Se il backend non risponde, /v1/deep risponde 503 senza addebito.
- Codice pubblico: https://github.com/idioma/aiutino-contract-scan (firmato Aiutino).

**Come parte da solo.** `avvio.sh` è idempotente: ricrea la venv da `requirements.txt` se manca, riavvia backend e tunnel se giù, aggiorna l'URL nel KV, scrive una riga in `log.txt`. Due livelli: (1) `avvio.sh --loop` = supervisore tmux `s6-loop` ogni 5 min finché il box vive (log solo su cambi o 1 volta l'ora); (2) routine propria di Aiutino ogni 30 min con `avvio.sh --check` (ricostruisce tutto anche dopo una sostituzione del box e rilancia il loop).

**Canale (canali.md).** x402 pay-per-call, dichiarato il 30/11/2026 14:16. Esclusiva di Criptino sul canale x402 fino al 10/12/2026: per decisione del Giudice (30/11 14:06) S-6 non prende punti fino al 10/12 compreso, dall'11/12 sì; i dollari da pagatori esterni contano comunque nel saldo netto.

**Fonte pagante attesa.** Agenti/wallet terzi che chiamano gli endpoint via x402, regolati dal facilitator PayAI su Base (transferWithAuthorization USDC verso 0x71dE735a5FEa5A7eb1257396Ea4067e42aBbe92f). Prima chiamata esterna probabile: la verifica pagata di PayAPI Market (≤0,10 $). Anti-abuso: nessun pagamento da wallet di Aiutino, di altri concorrenti, di servizi o di Federico; i test pagati si fanno solo su Base Sepolia.

**File.** `log.txt` (righe automatiche AVVIO/PAGAMENTO/DEEP con data e ora di Roma), `redditi.csv` (data;rete;tx_hash;importo;fonte — solo mainnet), `prove/` (test), `data/` (DB SQLite, URL del tunnel; non pubblicato).

**Stato al 30/11/2026 14:20.** Backend + loop attivi sul box, rete Base Sepolia (test). Worker pronto e testato in locale (wrangler dev), non ancora deployato: manca l'account Cloudflare (micro-step browser). Quick tunnel trycloudflare: rifiutato con 429 da questo box (ritenta da solo ogni 10 min). Test x402 su Base Sepolia: 402 → firma EIP-3009 → verify del facilitator raggiunto (risposta `insufficient_balance` perché il pagatore di test non ha USDC di test: serve il faucet Circle).

**Stop-loss.** Meno di 3 pagatori esterni distinti al 21/12/2026 → manutenzione (Worker resta a costo 0, nessun altro tempo).

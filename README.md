# Satoshi's Bag 💰

**A Bitcoin rune you earn for proof-of-work on a public puzzle. Built with
working machinery, and honest about the scale.**

This is the code behind [satoshisbag.com](https://satoshisbag.com). The theme
is Satoshi Nakamoto's untouched coins, which nothing here targets or could
touch. The actual search runs against the public Bitcoin puzzle keyspace
(puzzle #71), which was funded in 2015 as an open test of how fast keys can be
searched. People who contribute compute earn **BAG**, a native Bitcoin rune,
for verified shares of work, up to a fixed mining budget. To receive BAG, a
miner pays a small claim fee in BTC that covers the cost of sending it. If the pool ever finds the puzzle #71 key, its
7.1 BTC prize is split among miners by their share of the work done
(`GET /prize-split` shows the live table). BAG holdings play no part in that
split.

**Status: not live.** The pool is not open and the rune has not been created.

> **The honest number:** a Bitcoin private key is one value out of
> 2²⁵⁶ ≈ 1.16 × 10⁷⁷. Even the easiest puzzle this pool searches spans 2⁷⁰
> keys: about four years for ten thousand fast GPUs working together, and the
> real coins people care about are unimaginably further out of reach. Expect
> nobody to find the key. BAG is paid for the work, not for a find.

---

## What's in the box

| part | what it is | where |
|---|---|---|
| **The token** | `SATOSHIS•BAG` (BAG), a Bitcoin rune, ID [`980832:1540`](https://ordinals.com/rune/980832:1540). 1,111,111,111 supply, all held by the pool treasury and released only as mining rewards. No open mint. | [`runes/`](runes/) |
| **The mining pool** | A coordinator that hands out non-overlapping slices of the puzzle keyspace, checks proof-of-work shares, and keeps a public ledger of who earned what. | [`pool/`](pool/) |
| **The miner** | Scans its slice key by key, checks every key against the puzzle address, and submits shares. Needs only a payout address, no private key. | [`pool/miner.py`](pool/miner.py) |
| **Payouts** | Turns the ledger into `ord` transfers that send each miner the BAG they earned since the last payout. | [`runes/build_payouts.py`](runes/build_payouts.py) |
| **Find checker** | Verifies a reported find with a standard Bitcoin signed message from the puzzle key. Anyone can run it. | [`runes/verify_find.py`](runes/verify_find.py) |
| **Solo grinder** | The original standalone key-search spectacle, random keys with live odds. | [`grinder/`](grinder/) |

---

## How BAG gets mined

```
 miner ──register(bc1p… address)──▶ pool
 miner ◀──────── keyspace chunk ─── pool        (no two miners get the same keys)
 miner: for each key in chunk
          ├─ hits the puzzle address? ──▶ report it (never spend it)
          └─ PoW hash has ≥ N zero bits? ──▶ submit share ──▶ pool re-checks, ledger += 1
 operator: ledger ──build_payouts.py──▶ ord wallet split ──▶ BAG lands in miners' wallets
```

A share is a key whose proof-of-work hash clears a difficulty bar. The only way
to find one is to compute keys, so share count measures real work, the same
way Bitcoin mining pools measure it. The pool checks each share with a single
hash and rejects keys outside the miner's chunk, below difficulty, or already
submitted.

Tested end to end: miners earned shares in line with the difficulty (about one
per 1,024 keys at `share_bits=10`), fake shares and bad payout addresses were
rejected, and two payout rounds each paid exactly what was earned since the
round before.

---

## Trust: what Bitcoin changes

Bitcoin has no smart contracts, so the pool operator holds the BAG treasury
and sends the payouts. What keeps that honest:

- The share ledger is public (`GET /ledger`), and so is every payout on chain.
  Anyone can recompute what each miner is owed and compare.
- A reported find is proven with cryptography, not the operator's word.
- The prize split is computed from the same public ledger, and it freezes the
  moment a hit is reported, so later work can't dilute it.
- The puzzle key never leaves the finder's machine. Sharing the prize depends
  on the finder honouring the pool's rule; the split table says exactly who is
  owed what.
- Holding the treasury in a 2-of-3 multisig spreads that trust.

---

## The rules this project keeps

- **The search covers only the public Bitcoin puzzle keyspace.** Those keys
  were set up to be searched for.
- **A find is split by work, not by BAG.** If the pool finds the puzzle key,
  the prize is shared among miners in proportion to the verified work each
  did. Holding BAG gives no right to any of it. BAG itself is paid only for
  shares of work.
- **Hits are reported, never spent.** No part of this signs or broadcasts a
  transaction for coins that aren't the project's own.
- **Payouts come only from the project's own treasury.**
- **Satoshi's coins are the theme, not a target.** Nothing here is aimed at
  them or could move them.

---

## The research behind the theme

- **Bitcoin puzzle transactions.** In 2015 someone funded a ladder of addresses
  whose private keys sit in growing ranges (#N lives between 2ⁿ⁻¹ and 2ⁿ) as a
  public brute-force benchmark, topped up in 2017 and 2023. The low ones fell
  quickly; from #71 up, the ranges become hopeless. They are the only Bitcoin
  addresses meant to be cracked, which is why this pool searches them.
- **Project Eleven's Q-Day Prize.** A bounty for breaking a *small* secp256k1
  key on a real quantum computer with Shor's algorithm. A 15-bit break was
  claimed in April 2026, far short of Bitcoin's 256-bit keys, but it shows
  where the real long-term threat comes from: quantum hardware, not brute
  force. It's the closest relative of Satoshi's Bag, with an honest
  difference: they pay for a real milestone, we pay only for the work.
- **The quantum freeze debate.** Proposals like **BIP-360** (a
  quantum-resistant output type) and **QRAMP** (a migration that would
  eventually freeze coins left in quantum-vulnerable addresses, including
  Satoshi's early coins) are the live argument about what to do before
  quantum computers arrive. Satoshi's Bag sits right on that nerve.
- **Compute-for-tokens.** The pattern of using a token to coordinate and pay for
  shared computation. Here the computation is the key search, and the payment
  is BAG.

---

## Quick start

```bash
pip install -r pool/requirements.txt

# 1) run a pool (see deploy/ for putting it online)
cd pool && python3 server.py --puzzle 71 --share-bits 16 --network signet

# 2) mine (anywhere that can reach the pool), or download the ready-made
#    miner from the repo's Releases page
python3 miner.py --pool http://POOL_HOST:8080 --payout tb1pYourSignetAddress

# 3) create the rune and pay miners (needs Bitcoin Core + ord; signet shown here for testing)
cd ../runes && ord --signet wallet batch --fee-rate 1 --batch etch-bag.yaml
python3 build_payouts.py build --ledger-url http://POOL_HOST:8080/ledger --network signet
```

Details: [`pool/README.md`](pool/README.md), [`runes/README.md`](runes/README.md),
[`grinder/README.md`](grinder/README.md).

---

## Before this touches real money

This is built to run, and signet is there if you want a free rehearsal. It is
not financial advice and not a promise of any return. Two things to settle
before a launch:

- **Make no profit promises.** A token sold on the expectation of returns can
  be treated as a security in the US (the Howey test). Paying BAG for compute,
  with honest odds and no sale, is the safer shape. Keep it that way.
- **Get real advice.** Talk to a crypto securities lawyer before selling BAG or
  promoting it publicly, and have the pool server hardened (HTTPS, rate
  limits) before opening it to strangers.

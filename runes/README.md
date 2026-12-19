# runes — BAG on Bitcoin

BAG is a Bitcoin rune: `SATOSHIS•BAG`, symbol 💰. This folder has everything to
create it, pay miners in it, and check a reported find.

| file | what it does |
|---|---|
| `etch-bag.yaml` | the `ord` batch file that creates the rune |
| `etch-signet.yaml` | the same file with a test name (`SATOSHIS.BAG.TEST`) for a signet rehearsal |
| `bag.txt` | the short description inscribed alongside the rune |
| `build_payouts.py` | turns the pool ledger into `ord` split files that pay miners |
| `verify_find.py` | checks a reported find made with a Bitcoin signed message |

You need a synced Bitcoin Core node and the [`ord`](https://github.com/ordinals/ord)
wallet. Signet works for a free rehearsal of every step.

## 1. Create the rune

```bash
# check the name is free first: https://ordinals.com/rune/SATOSHIS%E2%80%A2BAG
ord --signet wallet batch --fee-rate 1 --batch etch-bag.yaml      # rehearsal
ord wallet batch --fee-rate <sats/vB> --batch etch-bag.yaml       # for real
```

- **Supply:** 1,000,000,000 BAG, 2 decimal places, all premined to the wallet
  that runs the batch. That wallet is the pool treasury.
- **No open mint.** An open mint would let anyone create BAG by paying fees,
  without mining. Here the only way to get new BAG is to mine it in the pool.
- `ord` waits for the etching commitment to mature (6 blocks) before it
  reveals the rune; keep `ord` running until it finishes.
- If the name is taken, change `rune:` in the YAML. Names are letters A–Z with
  `•` as an optional spacer.

## 2. Pay miners

```bash
python3 build_payouts.py build --ledger-url http://POOL_HOST:8080/ledger --network mainnet
ord wallet split --fee-rate <sats/vB> --splits payouts/epoch-0.splits-0.yaml
python3 build_payouts.py confirm --epoch 0 --txid <txid from ord>
```

- Each payout run ("epoch") pays only what miners earned since the last
  confirmed run. Totals are tracked per address in `payouts/state.json`.
- A new run can't be built while the previous one is unconfirmed, so a failed
  broadcast never counts as paid. If a split was never broadcast, delete its
  `.pending.json` and build again.
- `--rune` pays out a different rune name, e.g. `--rune SATOSHIS•BAG•TEST` for a
  signet rehearsal.
- Up to 100 recipients go in each transaction (`--max-per-tx`). Bigger pools
  get several split files per epoch.
- Ledger rows whose payout address isn't valid are skipped and reported. The
  pool already refuses invalid addresses at sign-up.
- Fees are paid in BTC from the treasury wallet. Each recipient output also
  needs a few hundred sats so it isn't dust. Pay in batches to keep this low.

## 3. A reported find

If a miner ever finds the puzzle key, the pool's rule is that the prize is
split among miners by work (see `GET /prize-split` and `pool/README.md`). BAG
is not involved. A finder can prove they hold the key without revealing it:

1. Sign this exact message with the puzzle key, in any Bitcoin wallet that
   can sign messages:
   `Satoshi's Bag find report | puzzle 71 | reported by <your BTC address>`
2. Publish the message and the signature, **only after the prize coins have
   moved**. A signature reveals the address's public key, and with it the
   key in a 2^70 range can be found in minutes.
3. Anyone checks it:
   ```bash
   python3 verify_find.py --puzzle 71 --reporter <their address> --signature <base64>
   ```

This uses Bitcoin's standard signed-message format. It was checked in both
directions against an independent library (python-bitcoinlib): signatures it
makes verify here, and signatures made here verify there. Forged and
wrong-address reports are rejected.

## Trust

Bitcoin has no smart contracts, so the operator sends the payouts. The ledger
and every payout are public and checkable, but miners are trusting the
operator to actually pay.

## The boundary

Nothing here signs or sends a transaction for anyone else's coins. The pool
searches only the public puzzle keyspace, `verify_find.py` only reads public
data, and payouts come only from the project's own treasury.

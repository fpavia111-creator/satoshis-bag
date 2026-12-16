# pool — mine BAG

The Satoshi's Bag mining pool. People run a miner, contribute compute to a
public search of the Bitcoin puzzle keyspace, and earn BAG (a Bitcoin rune) for
the work they deliver.

## How mining works

1. **Sign up.** A miner registers with the Bitcoin address its BAG should go to
   (a Runes-aware wallet; a Taproot `bc1p…` address is the usual choice). The
   pool rejects addresses that aren't valid on its network.
2. **Get a slice.** The pool hands each miner its own chunk of the puzzle's key
   range (default 2²⁴ keys). Chunks never overlap, so no two miners redo the
   same work.
3. **Scan.** The miner walks its chunk key by key. For each key it:
   - checks whether the key hits the puzzle address (odds ≈ 0; a hit is reported, never spent, and earns nothing extra);
   - checks whether the key is a **share**: its proof-of-work hash
     (double-SHA256 of the public key) starts with at least `share_bits` zero
     bits.
4. **Submit shares.** Each share goes to the pool, which re-checks it with one
   hash. Accepted shares go into the ledger at `reward-per-share` BAG each.
5. **Get paid.** The operator turns the ledger into BAG rune transfers with
   `runes/build_payouts.py`.

## Why shares are a fair measure of work

A share can't be faked: the only way to find a key whose hash clears the bar is
to compute keys and look. On average a miner finds one share per 2^`share_bits`
keys, so share count tracks compute delivered. In testing at `share_bits=10`,
two miners each scanned about 92,000 keys and earned about 90 shares, which is
what 92,000 / 1,024 predicts. The pool also rejects keys outside the miner's
own chunk, keys below the difficulty bar, and duplicate submissions.

What it doesn't stop: someone running many miners (that's just more compute,
and it's paid fairly), or the operator shorting payouts (see "Trust" below).

## Run it

```bash
pip install -r ../grinder/requirements.txt

# coordinator
python3 server.py --puzzle 71 --share-bits 16 --reward-per-share 10 --network mainnet

# a miner (any number, anywhere that can reach the pool)
python3 miner.py --pool http://POOL_HOST:8080 --payout bc1pYourAddress
```

| server flag | meaning | default |
|---|---|---|
| `--puzzle` | which puzzle keyspace to search (71–75) | 71 |
| `--share-bits` | share difficulty; each +1 halves how often shares appear | 12 |
| `--reward-per-share` | BAG paid per accepted share | 10 |
| `--chunk-size` | keys per assigned chunk | 2²⁴ |
| `--network` | network for payout addresses (`mainnet`, `signet`, `testnet`) | mainnet |
| `--db` | SQLite ledger file (keep it on local disk) | pool.sqlite |

Endpoints: `POST /register`, `POST /work`, `POST /submit`, `GET /stats`,
`GET /ledger`. `/ledger` is public on purpose so anyone can audit payouts.

Before running it for the public: put it behind HTTPS and add rate limiting.
The server here is a small stdlib server, fine for a demo or a trusted group.

## Trust

Runes has no smart contracts, so the pool operator holds the BAG treasury and
sends the payouts. Everything it pays from is public: the `/ledger` endpoint
and the on-chain transfers. Anyone can rerun `build_payouts.py` against the
ledger and check that the operator paid what the ledger says.

## The boundary

The pool only assigns keyspace for the public Bitcoin puzzle addresses, which
their creator set up to be claimed by whoever finds the keys. A miner that hits
a key reports it to the pool and prints it. Nothing in the pool or the miner
signs or broadcasts a Bitcoin transaction, so neither can move anyone's coins.

## The odds, again

The pure-Python miner does roughly 20,000–30,000 keys a second. Puzzle #71 has
2⁷⁰ keys. Ten thousand fast GPUs together would need about four years to cover it, and
it's the easiest puzzle on this pool's list. BAG is paid for the work, not for
winning.

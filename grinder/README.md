# grinder — the real compute

A working secp256k1 key-search worker. It is the honest machine behind the
theme: it really does draw private keys, really does derive Bitcoin addresses,
and really does check them against a target list. It just has no survivable
chance of hitting, and it is built so that a hit can only ever be *reported*,
never used to take anyone's funds.

## Run it

```bash
pip install -r requirements.txt
python3 grinder.py                 # run until Ctrl-C, against targets.txt
python3 grinder.py --duration 30   # run for 30 seconds
python3 grinder.py --targets my_funded_addrs.txt   # your own addresses
```

Sample output:

```
Loaded 9 public target address(es).
Search mode: random. Press Ctrl-C to stop.

  checked 57,184 keys | 28,591 keys/sec | elapsed 2s | hits: 0
  ...
No match, as expected. The expected number of random hits over
any human timescale is effectively zero.
```

## What it does, step by step

1. Draws a fresh 32-byte private key from a CSPRNG (`os.urandom`). Every draw
   is an independent, uniform sample of the whole keyspace — there is no
   "getting warmer."
2. Derives the secp256k1 public key with [`coincurve`](https://github.com/ofek/coincurve)
   (libsecp256k1 under the hood), in both compressed and uncompressed form.
3. Computes the P2PKH address: `base58check(0x00 ‖ RIPEMD160(SHA256(pubkey)))`.
4. Compares against the in-memory target set. On a match it prints the key and
   address and stops. **It never signs or broadcasts anything.**

Address derivation is checked against the canonical test vector (private key
`1` → `1BgGZ9tcN4rm9KBzDn7KprQz87SZ26SAMH`).

## The targets

`targets.txt` ships with the lowest unsolved **Bitcoin puzzle** addresses
(#71–#79). These are keys their creator deliberately placed in known, bounded
ranges and announced publicly as a bruteforce contest. Whoever finds a key may
claim it — that is their designed purpose. They are not anyone's personal
savings.

You can point `--targets` at a file of addresses **you** funded, to watch the
machine work against something you own. Do not point it at third parties'
wallets with any intent to sweep them; see the boundary below.

## The odds (the honest part)

| quantity | value |
|---|---|
| full keyspace | 2²⁵⁶ ≈ 1.16 × 10⁷⁷ |
| smallest shipped target range (#71) | 2⁷⁰ ≈ 1.18 × 10²¹ |
| this pure-Python worker | ~30,000 keys/sec |
| an optimized GPU rig | ~10⁹ keys/sec |
| time to exhaust 2⁷⁰ at 10⁹ keys/sec | ~37,000 years |
| expected hits on a human timescale | ≈ 0 |

This worker is intentionally simple and single-threaded — it is a spectacle and
a benchmark, not an optimized cracking rig. Making it 10,000× faster still
leaves the odds at effectively zero. That gap *is* the product.

## The boundary (non-negotiable)

- Targets only the public puzzle list, or addresses you fund yourself.
- Never signs or broadcasts a transaction — it cannot move coins.
- A match on anything *not* legitimately claimable is a thing to **report**,
  not to spend. Using a found key to move someone else's coins is unauthorized
  access to their property, full stop. Satoshi's address is the theme only,
  never a target.

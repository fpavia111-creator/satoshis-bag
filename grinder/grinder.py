#!/usr/bin/env python3
"""
prize-grinder: a demonstration key-search worker.

WHAT THIS IS
    An honest spectacle. It draws random private keys from the secp256k1
    keyspace, derives the corresponding Bitcoin P2PKH addresses, and checks
    them against a small list of PUBLIC, legitimately-claimable "puzzle"
    addresses (keys deliberately placed in a known small range by their
    creator and claimable by whoever finds them). It reports its throughput
    and the astronomical odds as it runs.

WHAT THIS IS NOT
    This is NOT a tool for taking funds from anyone else's wallet. It targets
    only the public puzzle list in `targets.txt`, or addresses you fund
    yourself. If it ever derived a key that matched any OTHER live address,
    the correct and only action is to STOP and REPORT it. Using a found key
    to move someone else's coins is unauthorized access to their property.
    This script therefore never signs or broadcasts a transaction. It only
    searches and reports.

THE ODDS (read this)
    A single Bitcoin private key is a number in a space of size 2**256, about
    1.16e77. Even the "easy" unsolved puzzle keys live in ranges of 2**70 or
    larger. A fast GPU rig does perhaps 1e9 keys/sec. At that rate, sweeping a
    2**70 range by brute force takes on the order of 37,000 years, and a full
    2**256 search outlasts the universe many times over. The expected number
    of hits from random guessing, over any human timescale, is effectively
    zero. That is the whole point of the theme. This worker makes the real
    machinery run; it does not make the odds survivable.
"""

import argparse
import os
import sys
import time
import hashlib

try:
    from coincurve import PrivateKey
except ImportError:
    sys.exit("Missing dependency. Run: pip install -r requirements.txt")

try:
    from Crypto.Hash import RIPEMD160  # pycryptodome, optional fast path

    def ripemd160(b: bytes) -> bytes:
        h = RIPEMD160.new()
        h.update(b)
        return h.digest()
except Exception:  # fall back to hashlib if it still carries ripemd160
    def ripemd160(b: bytes) -> bytes:
        return hashlib.new("ripemd160", b).digest()


_B58 = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58check(payload: bytes) -> str:
    chk = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    data = payload + chk
    n = int.from_bytes(data, "big")
    out = bytearray()
    while n > 0:
        n, r = divmod(n, 58)
        out.append(_B58[r])
    for byte in data:
        if byte == 0:
            out.append(_B58[0])
        else:
            break
    return bytes(reversed(out)).decode()


def p2pkh_address(pubkey: bytes) -> str:
    h160 = ripemd160(hashlib.sha256(pubkey).digest())
    return b58check(b"\x00" + h160)


def load_targets(path: str) -> set:
    targets = set()
    if not os.path.exists(path):
        return targets
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            # accept either "addr" or "index,addr"
            addr = line.split(",")[-1].strip()
            targets.add(addr)
    return targets


def run(targets: set, mode: str, report_every: float, duration: float) -> None:
    if not targets:
        print("No targets loaded. Nothing to search against. Exiting.")
        return

    print(f"Loaded {len(targets)} public target address(es).")
    print(f"Search mode: {mode}. Press Ctrl-C to stop.\n")

    count = 0
    start = time.time()
    last = start
    hit = None

    try:
        while True:
            # Draw a fresh 32-byte key. os.urandom is a CSPRNG, so each draw
            # is an independent, uniform sample of the full keyspace. There is
            # no "getting warmer" here; every guess is the first guess.
            raw = os.urandom(32)
            pk = PrivateKey(raw)

            # Check both compressed and uncompressed encodings, since puzzle
            # addresses were generated in both historical styles.
            for pub in (pk.public_key.format(True), pk.public_key.format(False)):
                addr = p2pkh_address(pub)
                count += 1
                if addr in targets:
                    hit = (raw.hex(), addr)
                    break
            if hit:
                break

            now = time.time()
            if now - last >= report_every:
                rate = count / (now - start)
                # Odds framing: against the smallest unsolved puzzle range.
                print(
                    f"  checked {count:,} keys | {rate:,.0f} keys/sec | "
                    f"elapsed {now - start:,.0f}s | hits: 0"
                )
                last = now
            if duration and now - start >= duration:
                break

    except KeyboardInterrupt:
        pass

    elapsed = time.time() - start
    rate = count / elapsed if elapsed else 0
    print(f"\nStopped. Checked {count:,} keys in {elapsed:,.1f}s "
          f"(~{rate:,.0f} keys/sec).")

    if hit:
        key_hex, addr = hit
        print("\n" + "=" * 60)
        print("MATCH FOUND against a PUBLIC target address.")
        print(f"  address:     {addr}")
        print(f"  private key: {key_hex}")
        print("=" * 60)
        print(
            "\nThis address is on the public, legitimately-claimable puzzle\n"
            "list. If instead you ever see a match NOT on that list, do not\n"
            "move the funds: stop and report it. This tool never signs or\n"
            "broadcasts a transaction."
        )
    else:
        # The honest sign-off.
        print(
            "\nNo match, as expected. The expected number of random hits over\n"
            "any human timescale is effectively zero. The machinery is real;\n"
            "the odds are not survivable. That is the point."
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="Demonstration key-search worker.")
    ap.add_argument("--targets", default=os.path.join(os.path.dirname(__file__), "targets.txt"),
                    help="file of public target addresses (default: targets.txt)")
    ap.add_argument("--mode", default="random", choices=["random"],
                    help="search mode (only honest random-keyspace search is supported)")
    ap.add_argument("--report-every", type=float, default=2.0,
                    help="seconds between progress lines")
    ap.add_argument("--duration", type=float, default=0.0,
                    help="stop after N seconds (0 = run until Ctrl-C)")
    args = ap.parse_args()

    run(load_targets(args.targets), args.mode, args.report_every, args.duration)


if __name__ == "__main__":
    main()

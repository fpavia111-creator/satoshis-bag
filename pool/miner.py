#!/usr/bin/env python3
"""
Satoshi's Bag — pool miner (worker client).

Joins the pool with a BAG payout address, then loops: ask for a keyspace chunk,
scan it key by key, and submit proof-of-work shares as they turn up. Each
accepted share earns BAG in the pool ledger. Scanning is sequential, so the
miner genuinely searches its slice of the puzzle keyspace for the (astronomically
unlikely) puzzle_hit while it mines.

    python3 miner.py --pool http://127.0.0.1:8080 \
        --payout bc1pYourTaprootAddress --duration 20

The payout address is the Bitcoin address your BAG rune rewards are sent to.
Use a Runes-aware wallet (a Taproot "bc1p..." address is the usual choice).
The miner never needs a private key to mine.

Boundary: on the near-impossible event of a real hit, the miner REPORTS it to
the pool and prints it. It never signs or broadcasts a Bitcoin transaction and
cannot move any coins.
"""

import argparse
import json
import time
import urllib.error
import urllib.request

import pool_common as pc


def rpc(base, path, payload=None):
    url = base.rstrip("/") + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:  # pool answered with an error body
        return json.loads(e.read() or b"{}")


def mine(base, payout, duration, batch_report):
    reg = rpc(base, "/register", {"payout_address": payout})
    if "miner_id" not in reg:
        raise SystemExit(f"Pool refused registration: {reg.get('error')}")
    miner_id = reg["miner_id"]
    print(f"Registered. miner_id={miner_id[:8]}…  payout={payout}")

    start_t = time.time()
    scanned = 0
    accepted = 0
    chunk = rpc(base, "/work", {"miner_id": miner_id})
    k = int(chunk["start"])
    end = int(chunk["end"])
    target = chunk["target_hash160"]
    share_bits = chunk["share_bits"]
    print(f"Chunk {chunk['chunk_id'][:8]}… range {hex(k)}..{hex(end)} "
          f"(puzzle #{chunk['puzzle']}, share_bits={share_bits})")

    last = start_t
    try:
        while True:
            if k >= end:
                chunk = rpc(base, "/work", {"miner_id": miner_id})
                k = int(chunk["start"]); end = int(chunk["end"])
                target = chunk["target_hash160"]; share_bits = chunk["share_bits"]

            comp, uncomp = pc.pubkeys_for(k)
            scanned += 1

            # Puzzle hit check (near-zero probability) — report only, never sweep.
            if pc.hash160(comp) == bytes.fromhex(target) or pc.hash160(uncomp) == bytes.fromhex(target):
                print("\n" + "!" * 60)
                print(f"POSSIBLE HIT on {chunk['puzzle']} at key {hex(k)} — REPORTING, not sweeping.")
                print("!" * 60)
                rpc(base, "/submit", {"miner_id": miner_id, "chunk_id": chunk["chunk_id"], "key": str(k)})

            # Share check.
            if pc.leading_zero_bits(pc.share_hash(comp)) >= share_bits:
                res = rpc(base, "/submit",
                          {"miner_id": miner_id, "chunk_id": chunk["chunk_id"], "key": str(k)})
                if res.get("accepted"):
                    accepted += 1

            k += 1
            now = time.time()
            if now - last >= batch_report:
                rate = scanned / (now - start_t)
                print(f"  scanned {scanned:,} | shares {accepted} | {rate:,.0f} keys/sec")
                last = now
            if duration and now - start_t >= duration:
                break
    except KeyboardInterrupt:
        pass

    elapsed = time.time() - start_t
    print(f"\nDone. scanned {scanned:,} keys in {elapsed:,.1f}s, "
          f"earned {accepted} shares.")
    try:
        st = rpc(base, "/stats")
        print(f"Pool now: {st['total_shares']} shares across {st['miners']} miner(s), "
              f"{st['bag_owed_total']} BAG owed.")
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description="Satoshi's Bag pool miner.")
    ap.add_argument("--pool", default="http://127.0.0.1:8080")
    ap.add_argument("--payout", required=True, help="your Bitcoin address for BAG rune payouts")
    ap.add_argument("--duration", type=float, default=0.0, help="seconds to mine (0 = until Ctrl-C)")
    ap.add_argument("--report-every", type=float, default=2.0)
    args = ap.parse_args()
    mine(args.pool, args.payout, args.duration, args.report_every)


if __name__ == "__main__":
    main()

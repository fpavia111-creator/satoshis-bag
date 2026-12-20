#!/usr/bin/env python3
"""
Satoshi's Bag — pool miner.

Joins the pool with your Bitcoin payout address, then loops: ask for a slice of
the puzzle #71 keyspace, scan it key by key, and submit proof-of-work shares.
Each accepted share earns BAG and counts as work toward the puzzle prize split.

    python3 miner.py --payout bc1pYourTaprootAddress
    python3 miner.py --pool http://127.0.0.1:8080 --payout bc1p... --duration 60

Run it with no arguments and it asks for your payout address.

The payout address is where your BAG (a Bitcoin rune) is sent, so use a
Runes-aware wallet; a Taproot "bc1p..." address is the usual choice. The miner
never needs your private key.

If this machine finds the puzzle key (astronomically unlikely), the miner:
  * saves the key to a local file and prints it, on THIS machine only;
  * sends the pool a hash commitment, never the key itself;
  * stops mining.
It never signs or broadcasts a Bitcoin transaction and cannot move any coins.
"""

import argparse
import json
import multiprocessing as mp
import os
import sys
import time
import urllib.error
import urllib.request

import pool_common as pc

DEFAULT_POOL = os.environ.get("SATOSHISBAG_POOL", "https://pool.satoshisbag.com")
VERSION = "1.4"
FLUSH_SECONDS = 10


class PoolDown(Exception):
    pass


def rpc(base, path, payload=None, retries=8):
    url = base.rstrip("/") + path
    data = json.dumps(payload).encode() if payload is not None else None
    delay = 2
    for attempt in range(retries):
        last = attempt == retries - 1
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": f"satoshisbag-miner/{VERSION}"},
                                     method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if (e.code == 429 or e.code >= 500) and not last:
                pass  # back off and retry
            else:
                return json.loads(e.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError):
            if last:
                break
        if last:
            break
        time.sleep(delay)
        delay = min(delay * 2, 60)
    raise PoolDown(f"can't reach the pool at {base}")


def save_hit(k, puzzle, miner_id):
    """Write the found key to a local file. It never leaves this machine."""
    path = os.path.abspath(f"PUZZLE-{puzzle}-KEY-FOUND-KEEP-PRIVATE.txt")
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"puzzle {puzzle}\nprivate key (hex): {k:064x}\nminer_id: {miner_id}\n"
                f"found: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n")
    return path


def _note(counters, wid, text):
    """Send a line to the window app's activity log (no-op for the console miner)."""
    q = counters.get("log")
    if q is not None:
        try:
            q.put_nowait((time.time(), wid, text))
        except Exception:  # noqa
            pass


def worker(base, payout, duration, report_every, wid, counters, stop):
    _note(counters, wid, "registering with the pool")
    reg = rpc(base, "/register", {"payout_address": payout})
    if "miner_id" not in reg:
        print(f"Pool refused registration: {reg.get('error')}", flush=True)
        if "error" in counters:
            counters["error"].value = 1
        stop.set()
        return
    miner_id = reg["miner_id"]
    per = counters.get("per")
    _note(counters, wid, f"registered as miner {miner_id[:8]}")
    start_t = time.time()
    chunk_id = None
    last_report = start_t
    local = 0
    try:
        while not stop.is_set():
            chunk = rpc(base, "/work", {"miner_id": miner_id})
            if "chunk_id" not in chunk:
                print(f"[w{wid}] pool said: {chunk.get('error')}", flush=True)
                time.sleep(30)
                continue
            if chunk["chunk_id"] == chunk_id:
                time.sleep(5)  # finished early; the pool hands out new chunks every ~30s
                continue
            chunk_id = chunk["chunk_id"]
            k, end = int(chunk["start"]), int(chunk["end"])
            target = bytes.fromhex(chunk["target_hash160"])
            share_bits = chunk["share_bits"]
            _note(counters, wid, f"new chunk {chunk_id[:8]}: {end - k:,} keys")  # no key range: the log may be shared
            if wid == 0:
                print(f"Chunk {chunk_id[:8]}: keys {hex(k)}..{hex(end)} "
                      f"(puzzle #{chunk['puzzle']}, share difficulty {share_bits})", flush=True)

            pending = []
            last_flush = time.time()

            def flush():
                nonlocal pending, last_flush
                res = rpc(base, "/submit", {"miner_id": miner_id, "chunk_id": chunk_id,
                                            "keys": pending})
                got = int(res.get("accepted", 0))
                with counters["shares"].get_lock():
                    counters["shares"].value += got
                _note(counters, wid, f"sent {len(pending)} share(s), {got} accepted")
                pending, last_flush = [], time.time()

            while k < end and not stop.is_set():
                comp, uncomp = pc.pubkeys_for(k)
                local += 1
                if local >= 2048:
                    with counters["scanned"].get_lock():
                        counters["scanned"].value += local
                    if per is not None:
                        per[wid] += local
                    local = 0

                if pc.hash160(comp) == target or pc.hash160(uncomp) == target:
                    path = save_hit(k, chunk["puzzle"], miner_id)
                    if pending:
                        flush()
                    commit = pc.hit_commitment(k, miner_id)
                    try:
                        rpc(base, "/report-hit", {"miner_id": miner_id, "chunk_id": chunk_id,
                                                  "commitment": commit})
                    except PoolDown:
                        pass
                    print("\n" + "!" * 64, flush=True)
                    print(f"PUZZLE #{chunk['puzzle']} KEY FOUND on this machine.", flush=True)
                    print(f"Saved to: {path}", flush=True)
                    print("The key was NOT sent anywhere. Keep that file private and", flush=True)
                    print("contact the pool operator. The pool's prize split is now frozen.", flush=True)
                    print("!" * 64, flush=True)
                    if "hit" in counters:
                        counters["hit"].value = 1
                    stop.set()
                    return

                if pc.leading_zero_bits(pc.share_hash(comp)) >= share_bits:
                    pending.append(str(k))
                k += 1
                if pending and (len(pending) >= 100 or k >= end
                                or time.time() - last_flush >= FLUSH_SECONDS):
                    flush()

                if wid == 0:
                    now = time.time()
                    if now - last_report >= report_every:
                        rate = counters["scanned"].value / (now - start_t)
                        print(f"  scanned {counters['scanned'].value:,} | shares "
                              f"{counters['shares'].value} | {rate:,.0f} keys/sec", flush=True)
                        last_report = now
                if duration and time.time() - start_t >= duration:
                    stop.set()
            if pending:
                flush()
    except PoolDown as e:
        print(f"[w{wid}] {e}; stopping.", flush=True)
        if "error" in counters:
            counters["error"].value = 2
        stop.set()
    except KeyboardInterrupt:
        stop.set()
    finally:
        with counters["scanned"].get_lock():
            counters["scanned"].value += local
        if per is not None:
            per[wid] += local
        _note(counters, wid, "stopped")


def main():
    ap = argparse.ArgumentParser(description="Satoshi's Bag pool miner.")
    ap.add_argument("--pool", default=DEFAULT_POOL, help=f"pool URL (default {DEFAULT_POOL})")
    ap.add_argument("--payout", help="your Bitcoin address for BAG payouts and any prize share")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1),
                    help="CPU cores to use (default: all but one)")
    ap.add_argument("--duration", type=float, default=0.0, help="seconds to mine (0 = until Ctrl-C)")
    ap.add_argument("--report-every", type=float, default=5.0)
    ap.add_argument("--claim", action="store_true",
                    help="request your BAG: shows the small BTC claim fee to pay, then exits")
    args = ap.parse_args()

    print(f"Satoshi's Bag miner {VERSION} — pool {args.pool}")
    payout = args.payout
    while not payout:
        payout = input("Your Bitcoin payout address (bc1p... recommended): ").strip()
    if not pc.valid_address(payout, "mainnet") and not pc.valid_address(payout, "signet"):
        sys.exit("That doesn't look like a valid Bitcoin address.")

    # Started by double-click (no options given): offer a simple menu.
    if len(sys.argv) == 1:
        print("\n  1  Mine")
        print("  2  Claim my BAG (shows the small BTC fee to pay)")
        choice = ""
        while choice not in ("1", "2"):
            choice = input("Choose 1 or 2: ").strip()
        args.claim = choice == "2"

    if args.claim:
        c = rpc(args.pool, "/claim", {"payout_address": payout}, retries=3)
        if "pay_to" not in c:
            sys.exit(f"Pool said: {c.get('error')}")
        print(f"\nTo receive your BAG, send exactly {c['amount_sats']:,} sats "
              f"({c['amount_btc']} BTC)\nto {c['pay_to']}\nin a single payment.\n")
        print("The exact amount is how the pool recognises your payment. It covers the cost")
        print("of sending your BAG. Once it confirms, your BAG goes out in the next payout round.")
        print(f"Check it at {args.pool.rstrip('/')}/claim-status?address={payout}")
        if getattr(sys, "frozen", False):
            input("Press Enter to close.")
        return

    try:
        st = rpc(args.pool, "/stats", retries=3)
        print(f"Pool: puzzle #{st['puzzle']}, {st['miners']} miner address(es), "
              f"{st['total_shares']:,} shares so far.")
    except PoolDown as e:
        sys.exit(str(e))

    counters = {"scanned": mp.Value("q", 0), "shares": mp.Value("q", 0)}
    stop = mp.Event()
    print(f"Mining with {args.workers} worker(s). Press Ctrl-C to stop.\n", flush=True)
    start_t = time.time()
    procs = [mp.Process(target=worker,
                        args=(args.pool, payout, args.duration, args.report_every, i, counters, stop),
                        daemon=True)
             for i in range(args.workers)]
    for p in procs:
        p.start()
    try:
        for p in procs:
            p.join()
    except KeyboardInterrupt:
        stop.set()
        for p in procs:
            p.join(timeout=5)

    elapsed = time.time() - start_t
    print(f"\nDone. Scanned {counters['scanned'].value:,} keys in {elapsed:,.0f}s, "
          f"{counters['shares'].value} shares accepted.")
    if getattr(sys, "frozen", False):
        input("Press Enter to close.")


def run():
    """Entry point. In the downloadable app, keep the window open on any exit so
    people can read what happened instead of seeing the window vanish."""
    frozen = getattr(sys, "frozen", False)
    try:
        main()
    except SystemExit as e:
        if frozen and e.code not in (None, 0):
            if isinstance(e.code, str):
                print(e.code)
            input("Press Enter to close.")
        raise
    except Exception as e:  # noqa
        if not frozen:
            raise
        print(f"Error: {e}")
        input("Press Enter to close.")


if __name__ == "__main__":
    mp.freeze_support()
    run()

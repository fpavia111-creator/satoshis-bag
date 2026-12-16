#!/usr/bin/env python3
"""
Satoshi's Bag — mining pool coordinator.

A distributed-compute pool, distributed.net-style. Miners run the grinder,
scan assigned slices of a legally-claimable puzzle keyspace, and submit
proof-of-work "shares." The pool verifies each share in O(1), records accepted
shares per miner in a public ledger, and that ledger is what pays out BAG, a Bitcoin rune (see runes/build_payouts.py).

Boundary (unchanged from the rest of the project): the pool only ever assigns
legally-claimable puzzle keyspace, and if a miner ever reports a hit on a
non-claimable target it is recorded as REPORT-ONLY. The pool never sweeps and
never tells a miner to sweep. It cannot move anyone's coins.

Stdlib only (plus coincurve/pycryptodome for crypto) — no web framework needed.

    python3 server.py --puzzle 71 --share-bits 12 --reward-per-share 10

Endpoints (JSON over HTTP):
  POST /register   {payout_address}            -> {miner_id}   (must be a valid BTC address)
  POST /work       {miner_id}                  -> chunk assignment
  POST /submit     {miner_id, chunk_id, key}   -> {accepted, bits, puzzle_hit}
  GET  /stats                                  -> pool + ledger summary
  GET  /ledger                                 -> full per-miner share ledger
"""

import argparse
import json
import sqlite3
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pool_common as pc

# Well-known public Bitcoin puzzle addresses (same set as grinder/targets.txt).
PUZZLES = {
    71: "1PWo3JeB9jrGwfHDNpdGK54CRas7fsVzXU",
    72: "1JTK7s9YVYywfm5XUH7RNhHJH1LshCaRFR",
    73: "12VVRNPi4SJqUTsp6FmqDqY5sGosDtysn4",
    74: "1FWGcVDK3JGzCC3WtkYetULPszMaK2Jksv",
    75: "1J36UjUByGroXcCvmj13U6uwaVv9caEeAt",
}


class Pool:
    """Thread-safe pool state backed by SQLite."""

    def __init__(self, db_path, puzzle, share_bits, reward_per_share, chunk_size, network="mainnet"):
        self.lock = threading.Lock()
        self.network = network
        self.puzzle = puzzle
        self.share_bits = share_bits
        self.reward_per_share = reward_per_share
        self.chunk_size = chunk_size

        addr = PUZZLES[puzzle]
        self.target_hash160 = pc.address_to_hash160_hex(addr)
        self.target_address = addr
        # Puzzle #N lives in [2**(N-1), 2**N).
        self.range_start = 1 << (puzzle - 1)
        self.range_end = 1 << puzzle
        # Next un-assigned offset within the range (monotonic chunk cursor).
        self.cursor = self.range_start

        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS miners(
                miner_id TEXT PRIMARY KEY, payout_address TEXT, joined REAL);
            CREATE TABLE IF NOT EXISTS chunks(
                chunk_id TEXT PRIMARY KEY, miner_id TEXT, start TEXT, end TEXT, assigned REAL);
            CREATE TABLE IF NOT EXISTS shares(
                key TEXT PRIMARY KEY, miner_id TEXT, chunk_id TEXT, bits INTEGER, ts REAL);
            CREATE TABLE IF NOT EXISTS hits(
                key TEXT PRIMARY KEY, miner_id TEXT, address TEXT, ts REAL);
            """
        )
        self.db.commit()

    def register(self, payout_address):
        if not pc.valid_address(payout_address, self.network):
            raise ValueError(f"payout_address is not a valid {self.network} Bitcoin address")
        miner_id = uuid.uuid4().hex
        with self.lock:
            self.db.execute(
                "INSERT INTO miners VALUES(?,?,?)", (miner_id, payout_address, time.time())
            )
            self.db.commit()
        return miner_id

    def assign_chunk(self, miner_id):
        with self.lock:
            start = self.cursor
            end = min(start + self.chunk_size, self.range_end)
            self.cursor = end
            chunk_id = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO chunks VALUES(?,?,?,?,?)",
                (chunk_id, miner_id, str(start), str(end), time.time()),
            )
            self.db.commit()
        return {
            "chunk_id": chunk_id,
            "start": str(start),
            "end": str(end),
            "puzzle": self.puzzle,
            "target_hash160": self.target_hash160,
            "share_bits": self.share_bits,
        }

    def submit(self, miner_id, chunk_id, key_int):
        with self.lock:
            row = self.db.execute(
                "SELECT start,end FROM chunks WHERE chunk_id=? AND miner_id=?",
                (chunk_id, miner_id),
            ).fetchone()
            if not row:
                return {"accepted": False, "reason": "unknown chunk"}
            start, end = int(row[0]), int(row[1])

            res = pc.verify_share(key_int, start, end, self.share_bits, self.target_hash160)

            if res["puzzle_hit"]:
                # Near-impossible. Record it; it is REPORT-ONLY, never swept.
                self.db.execute(
                    "INSERT OR IGNORE INTO hits VALUES(?,?,?,?)",
                    (str(key_int), miner_id, self.target_address, time.time()),
                )
                self.db.commit()

            if not res["in_range"]:
                return {"accepted": False, "reason": "out of range", "puzzle_hit": res["puzzle_hit"]}
            if not res["is_share"]:
                return {"accepted": False, "reason": "below difficulty", "bits": res["bits"]}

            try:
                self.db.execute(
                    "INSERT INTO shares VALUES(?,?,?,?,?)",
                    (str(key_int), miner_id, chunk_id, res["bits"], time.time()),
                )
                self.db.commit()
            except sqlite3.IntegrityError:
                return {"accepted": False, "reason": "duplicate share"}

            return {"accepted": True, "bits": res["bits"], "puzzle_hit": res["puzzle_hit"]}

    def ledger(self):
        rows = self.db.execute(
            """SELECT m.payout_address, COUNT(s.key)
               FROM miners m LEFT JOIN shares s ON s.miner_id=m.miner_id
               GROUP BY m.miner_id""",
        ).fetchall()
        out = []
        for addr, n in rows:
            out.append({
                "payout_address": addr,
                "shares": n,
                "bag_owed": n * self.reward_per_share,
            })
        return out

    def stats(self):
        total_shares = self.db.execute("SELECT COUNT(*) FROM shares").fetchone()[0]
        miners = self.db.execute("SELECT COUNT(*) FROM miners").fetchone()[0]
        hits = self.db.execute("SELECT COUNT(*) FROM hits").fetchone()[0]
        return {
            "puzzle": self.puzzle,
            "target_address": self.target_address,
            "range": [hex(self.range_start), hex(self.range_end)],
            "keyspace_scanned_through": hex(self.cursor),
            "share_bits": self.share_bits,
            "reward_per_share": self.reward_per_share,
            "miners": miners,
            "total_shares": total_shares,
            "bag_owed_total": total_shares * self.reward_per_share,
            "puzzle_hits": hits,
        }


def make_handler(pool):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            if self.path == "/stats":
                self._send(pool.stats())
            elif self.path == "/ledger":
                self._send({"reward_per_share": pool.reward_per_share, "ledger": pool.ledger()})
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self):
            try:
                b = self._body()
                if self.path == "/register":
                    self._send({"miner_id": pool.register(b["payout_address"])})
                elif self.path == "/work":
                    self._send(pool.assign_chunk(b["miner_id"]))
                elif self.path == "/submit":
                    self._send(pool.submit(b["miner_id"], b["chunk_id"], int(b["key"])))
                else:
                    self._send({"error": "not found"}, 404)
            except Exception as e:  # noqa
                self._send({"error": str(e)}, 400)

    return Handler


def main():
    ap = argparse.ArgumentParser(description="Satoshi's Bag mining pool coordinator.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--puzzle", type=int, default=71, choices=sorted(PUZZLES))
    ap.add_argument("--share-bits", type=int, default=12,
                    help="share difficulty in leading zero bits (lower = more shares)")
    ap.add_argument("--reward-per-share", type=int, default=10, help="BAG per accepted share")
    ap.add_argument("--chunk-size", type=lambda s: int(s, 0), default=1 << 24,
                    help="keys per assigned chunk (default 2**24)")
    ap.add_argument("--db", default="pool.sqlite")
    ap.add_argument("--network", choices=["mainnet", "signet", "testnet"], default="mainnet",
                    help="Bitcoin network miners' BAG payout addresses must be on")
    args = ap.parse_args()

    pool = Pool(args.db, args.puzzle, args.share_bits, args.reward_per_share, args.chunk_size, args.network)
    print(f"Satoshi's Bag pool: puzzle #{args.puzzle} ({pool.target_address})")
    print(f"  range {hex(pool.range_start)}..{hex(pool.range_end)}  "
          f"share_bits={args.share_bits}  reward={args.reward_per_share} BAG/share")
    print(f"  listening on http://{args.host}:{args.port}")
    ThreadingHTTPServer((args.host, args.port), make_handler(pool)).serve_forever()


if __name__ == "__main__":
    main()

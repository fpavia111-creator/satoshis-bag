#!/usr/bin/env python3
"""
Satoshi's Bag — mining pool coordinator.

A distributed-compute pool, distributed.net-style. Miners scan assigned slices
of the public Bitcoin puzzle #71 keyspace and submit proof-of-work "shares."
The pool verifies each share with one hash and records it in a public ledger.
That ledger does two jobs:

  * BAG rewards: each accepted share earns `reward-per-share` BAG, paid by the
    operator with runes/build_payouts.py.
  * Puzzle prize split: if the pool ever finds the puzzle key, the puzzle's
    BTC is split among miners by their share of the work (GET /prize-split).
    BAG holdings play no part in that split; only work done does.

Boundary: the pool only assigns legally-claimable puzzle keyspace. A hit is
REPORT-ONLY: the miner keeps the key on its own machine and sends the pool a
hash commitment, never the key. Nothing here signs or broadcasts a Bitcoin
transaction, and nothing here can move anyone's coins.

Stdlib only (plus coincurve/pycryptodome for crypto).

    python3 server.py --puzzle 71 --share-bits 16 --reward-per-share 10

Endpoints (JSON over HTTP):
  POST /register    {payout_address}                  -> {miner_id}
  POST /work        {miner_id}                        -> chunk assignment
  POST /submit      {miner_id, chunk_id, key}         -> {accepted, bits}
                    {miner_id, chunk_id, keys:[...]}  -> {accepted: n, results}  (batch, <=200)
  POST /report-hit  {miner_id, chunk_id, commitment}  -> {recorded, split_frozen}
  GET  /stats                                         -> pool summary
  GET  /ledger                                        -> per-address shares, work, BAG owed
  GET  /prize-split                                   -> work-weighted split of the puzzle prize
  POST /claim       {payout_address}                  -> BTC amount + address to pay the claim fee
  GET  /claim-status?address=...                      -> that address's claims
"""

import argparse
import json
import re
import sqlite3
import threading
import time
import urllib.request
import uuid
from collections import defaultdict, deque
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
# Puzzle #N was funded with N/10 BTC (after the 2017/2023 top-ups).
SATS_PER_BTC = 100_000_000

MAX_BATCH = 200
MAX_BODY = 32768
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def split_sats(weights, total_sats):
    """Split total_sats by integer weights; largest-remainder so it sums exactly."""
    total_w = sum(weights.values())
    if total_w == 0:
        return {}
    base = {a: total_sats * w // total_w for a, w in weights.items()}
    left = total_sats - sum(base.values())
    by_rem = sorted(weights, key=lambda a: (-(total_sats * weights[a] % total_w), a))
    for a in by_rem[:left]:
        base[a] += 1
    return base


class RateLimiter:
    """Sliding-window counter per key (e.g. client IP)."""

    def __init__(self, limit, window_s):
        self.limit, self.window = limit, window_s
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key):
        now = time.time()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


class Pool:
    """Thread-safe pool state backed by SQLite."""

    def __init__(self, db_path, puzzle, share_bits, reward_per_share, chunk_size,
                 network="mainnet", prize_btc=None, min_chunk_seconds=30,
                 bag_budget=None, treasury_address=None, claim_fee_sats=1500,
                 claim_min_confirmations=1, claim_ttl_hours=72):
        self.lock = threading.Lock()
        self.network = network
        self.puzzle = puzzle
        self.share_bits = share_bits
        self.reward_per_share = reward_per_share
        self.chunk_size = chunk_size
        self.min_chunk_seconds = min_chunk_seconds
        # BAG mining allocation: once this much BAG has been credited, later
        # shares still count as work (prize split) but earn no more BAG.
        self.bag_budget = bag_budget
        # Claim fees: a miner pays a small, uniquely-sized BTC amount to the
        # treasury to have their BAG included in the next payout. It covers the
        # rune output's postage and its share of the network fee.
        self.treasury_address = treasury_address
        self.claim_fee_sats = claim_fee_sats
        self.claim_min_conf = claim_min_confirmations
        self.claim_ttl = claim_ttl_hours * 3600
        if treasury_address and not pc.valid_address(treasury_address, network):
            raise SystemExit(f"--treasury-address is not a valid {network} address")
        self.prize_sats = round((prize_btc if prize_btc is not None else puzzle / 10) * SATS_PER_BTC)

        addr = PUZZLES[puzzle]
        self.target_hash160 = pc.address_to_hash160_hex(addr)
        self.target_address = addr
        # Puzzle #N lives in [2**(N-1), 2**N).
        self.range_start = 1 << (puzzle - 1)
        self.range_end = 1 << puzzle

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
            CREATE TABLE IF NOT EXISTS hit_reports(
                commitment TEXT PRIMARY KEY, miner_id TEXT, chunk_id TEXT, ts REAL,
                split_snapshot TEXT);
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS claims(
                claim_id TEXT PRIMARY KEY, payout_address TEXT, amount_sats INTEGER,
                created REAL, status TEXT, txid TEXT, paid_at REAL);
            CREATE INDEX IF NOT EXISTS claims_open ON claims(status, amount_sats);
            CREATE INDEX IF NOT EXISTS chunks_by_miner ON chunks(miner_id, assigned);
            CREATE INDEX IF NOT EXISTS shares_by_miner ON shares(miner_id);
            """
        )
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(shares)")]
        if "difficulty" not in cols:
            # Difficulty the share was accepted at. Older rows were accepted at
            # the server's share_bits at the time; assume the current setting.
            self.db.execute("ALTER TABLE shares ADD COLUMN difficulty INTEGER")
            self.db.execute("UPDATE shares SET difficulty=? WHERE difficulty IS NULL", (share_bits,))
        self.db.commit()

        # One pool database searches one puzzle, so chunks never overlap.
        row = self.db.execute("SELECT v FROM meta WHERE k='puzzle'").fetchone()
        if row and int(row[0]) != puzzle:
            raise SystemExit(f"{db_path} belongs to puzzle #{row[0]}; use a separate --db for #{puzzle}")
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('puzzle',?)", (str(puzzle),))
        self.db.commit()

        # Resume the chunk cursor after a restart so no keyspace is handed out twice.
        ends = [int(r[0]) for r in self.db.execute("SELECT end FROM chunks")]
        self.cursor = max(ends) if ends else self.range_start

    # ---- miners and work ----

    def register(self, payout_address):
        payout_address = str(payout_address).strip()
        if not pc.valid_address(payout_address, self.network):
            raise ValueError(f"payout_address is not a valid {self.network} Bitcoin address")
        miner_id = uuid.uuid4().hex
        with self.lock:
            self.db.execute(
                "INSERT INTO miners VALUES(?,?,?)", (miner_id, payout_address, time.time())
            )
            self.db.commit()
        return miner_id

    def _chunk_dict(self, chunk_id, start, end):
        return {
            "chunk_id": chunk_id,
            "start": str(start),
            "end": str(end),
            "puzzle": self.puzzle,
            "target_hash160": self.target_hash160,
            "share_bits": self.share_bits,
        }

    def assign_chunk(self, miner_id):
        with self.lock:
            if not self.db.execute("SELECT 1 FROM miners WHERE miner_id=?", (miner_id,)).fetchone():
                raise ValueError("unknown miner_id; register first")
            # A miner asking again too soon gets its current chunk back. This
            # stops a script from draining the keyspace cursor or bloating the DB.
            last = self.db.execute(
                "SELECT chunk_id,start,end,assigned FROM chunks WHERE miner_id=? "
                "ORDER BY assigned DESC LIMIT 1", (miner_id,)).fetchone()
            if last and time.time() - last[3] < self.min_chunk_seconds:
                return self._chunk_dict(last[0], int(last[1]), int(last[2]))
            if self.cursor >= self.range_end:
                raise ValueError("keyspace exhausted")
            start = self.cursor
            end = min(start + self.chunk_size, self.range_end)
            self.cursor = end
            chunk_id = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO chunks VALUES(?,?,?,?,?)",
                (chunk_id, miner_id, str(start), str(end), time.time()),
            )
            self.db.commit()
        return self._chunk_dict(chunk_id, start, end)

    def submit(self, miner_id, chunk_id, key_int):
        with self.lock:
            row = self.db.execute(
                "SELECT start,end FROM chunks WHERE chunk_id=? AND miner_id=?",
                (chunk_id, miner_id),
            ).fetchone()
            if not row:
                return {"accepted": False, "reason": "unknown chunk"}
            start, end = int(row[0]), int(row[1])
            if not start <= key_int < end:
                return {"accepted": False, "reason": "out of range"}

            res = pc.verify_share(key_int, start, end, self.share_bits, self.target_hash160)

            if res["puzzle_hit"]:
                # The miner should never send a winning key (it sends a
                # commitment to /report-hit instead). If an old miner does,
                # don't store or echo the key; record only its commitment.
                commitment = pc.hit_commitment(key_int, miner_id)
                self._record_hit(miner_id, chunk_id, commitment)
                return {"accepted": False, "reason": "puzzle hit: keep the key private",
                        "puzzle_hit": True}
            if not res["is_share"]:
                return {"accepted": False, "reason": "below difficulty", "bits": res["bits"]}

            try:
                self.db.execute(
                    "INSERT INTO shares(key,miner_id,chunk_id,bits,ts,difficulty) "
                    "VALUES(?,?,?,?,?,?)",
                    (str(key_int), miner_id, chunk_id, res["bits"], time.time(), self.share_bits),
                )
                self.db.commit()
            except sqlite3.IntegrityError:
                return {"accepted": False, "reason": "duplicate share"}

            return {"accepted": True, "bits": res["bits"]}

    # ---- puzzle hit (report-only) ----

    def _record_hit(self, miner_id, chunk_id, commitment):
        """Record a hit report and freeze the prize split as of this moment."""
        exists = self.db.execute(
            "SELECT 1 FROM hit_reports WHERE commitment=?", (commitment,)).fetchone()
        if exists:
            return False
        snapshot = json.dumps(self._split_now())
        self.db.execute(
            "INSERT INTO hit_reports VALUES(?,?,?,?,?)",
            (commitment, miner_id, chunk_id, time.time(), snapshot),
        )
        self.db.commit()
        print(f"!!! PUZZLE HIT REPORTED by miner {miner_id[:8]} in chunk {chunk_id[:8]}; "
              f"prize split frozen. See GET /prize-split.", flush=True)
        return True

    def report_hit(self, miner_id, chunk_id, commitment):
        commitment = str(commitment).lower()
        if not _HEX64.match(commitment):
            raise ValueError("commitment must be 64 hex chars (sha256)")
        with self.lock:
            if not self.db.execute(
                    "SELECT 1 FROM chunks WHERE chunk_id=? AND miner_id=?",
                    (chunk_id, miner_id)).fetchone():
                raise ValueError("unknown chunk for this miner")
            new = self._record_hit(miner_id, chunk_id, commitment)
        return {"recorded": True, "new": new, "split_frozen": True}

    # ---- accounting ----

    def _work_by_address(self):
        """Expected keys searched per payout address: sum of 2**difficulty per share."""
        rows = self.db.execute(
            """SELECT m.payout_address, s.difficulty, COUNT(s.key)
               FROM miners m JOIN shares s ON s.miner_id=m.miner_id
               GROUP BY m.payout_address, s.difficulty""").fetchall()
        work, shares = defaultdict(int), defaultdict(int)
        for addr, diff, n in rows:
            work[addr] += n << diff
            shares[addr] += n
        return work, shares

    def _split_now(self):
        work, shares = self._work_by_address()
        total = sum(work.values())
        sats = split_sats(work, self.prize_sats)
        rows = [{
            "payout_address": a,
            "shares": shares[a],
            "work_keys": work[a],
            "work_fraction": (work[a] / total) if total else 0.0,
            "prize_sats": sats.get(a, 0),
        } for a in sorted(work, key=lambda a: (-work[a], a))]
        return {
            "puzzle": self.puzzle,
            "puzzle_address": self.target_address,
            "prize_sats": self.prize_sats,
            "total_work_keys": total,
            "as_of": time.time(),
            "split": rows,
        }

    def prize_split(self):
        with self.lock:
            hit = self.db.execute(
                "SELECT ts, split_snapshot FROM hit_reports ORDER BY ts LIMIT 1").fetchone()
            if hit:
                out = json.loads(hit[1])
                out["status"] = "frozen: a puzzle hit was reported at this time"
                return out
            out = self._split_now()
        out["status"] = "live: no hit reported; this is what each address would get today"
        out["note"] = ("Gross amounts before network fees. The puzzle key stays with the miner "
                       "who found it; this table is the pool's rule for sharing the prize.")
        return out

    def _bag_shares(self):
        """Shares that earn BAG: all of them, or the earliest ones up to the budget."""
        if self.bag_budget is None:
            return None
        return self.bag_budget // self.reward_per_share

    def _bag_by_address(self):
        cap = self._bag_shares()
        if cap is None:
            q = """SELECT m.payout_address, COUNT(*) FROM shares s
                   JOIN miners m ON m.miner_id=s.miner_id GROUP BY m.payout_address"""
            rows = self.db.execute(q).fetchall()
        else:
            q = """SELECT m.payout_address, COUNT(*) FROM
                     (SELECT miner_id FROM shares ORDER BY rowid LIMIT ?) s
                   JOIN miners m ON m.miner_id=s.miner_id GROUP BY m.payout_address"""
            rows = self.db.execute(q, (cap,)).fetchall()
        return {a: n * self.reward_per_share for a, n in rows}

    def ledger(self):
        with self.lock:
            rows = self.db.execute(
                """SELECT m.payout_address, COUNT(s.key)
                   FROM miners m LEFT JOIN shares s ON s.miner_id=m.miner_id
                   GROUP BY m.payout_address""").fetchall()
            work, _ = self._work_by_address()
            bag = self._bag_by_address()
            claims = dict(self.db.execute(
                "SELECT payout_address, COUNT(*) FROM claims WHERE status='paid' "
                "GROUP BY payout_address").fetchall())
        return [{
            "payout_address": addr,
            "shares": n,
            "work_keys": work.get(addr, 0),
            "bag_owed": bag.get(addr, 0),
            "claims_paid": claims.get(addr, 0),
        } for addr, n in rows]

    # ---- claim fees ----

    def create_claim(self, payout_address):
        if not self.treasury_address:
            raise ValueError("claims are not open yet")
        payout_address = str(payout_address).strip()
        with self.lock:
            if not self.db.execute("SELECT 1 FROM miners WHERE payout_address=?",
                                   (payout_address,)).fetchone():
                raise ValueError("no mining recorded for this address")
            now = time.time()
            self.db.execute("UPDATE claims SET status='expired' WHERE status='open' AND created<?",
                            (now - self.claim_ttl,))
            row = self.db.execute(
                "SELECT claim_id, amount_sats, created FROM claims "
                "WHERE payout_address=? AND status='open'", (payout_address,)).fetchone()
            if row:
                claim_id, amount, created = row
            else:
                # A unique amount identifies the payment: fee + 1..999 sats.
                taken = {r[0] for r in self.db.execute(
                    "SELECT amount_sats FROM claims WHERE status='open'")}
                free = [self.claim_fee_sats + t for t in range(1, 1000)
                        if self.claim_fee_sats + t not in taken]
                if not free:
                    raise ValueError("too many open claims right now; try again later")
                amount = free[uuid.uuid4().int % len(free)]
                claim_id, created = uuid.uuid4().hex, now
                self.db.execute("INSERT INTO claims VALUES(?,?,?,?, 'open', NULL, NULL)",
                                (claim_id, payout_address, amount, created))
            self.db.commit()
        return {
            "claim_id": claim_id,
            "payout_address": payout_address,
            "pay_to": self.treasury_address,
            "amount_sats": amount,
            "amount_btc": f"{amount / SATS_PER_BTC:.8f}",
            "expires": created + self.claim_ttl,
            "note": ("Send exactly this amount, in one payment, to pay_to. It covers the cost "
                     "of sending your BAG (the rune output's postage and network fee). Once it "
                     "confirms, your BAG is included in the next payout round."),
        }

    def claim_status(self, payout_address):
        with self.lock:
            rows = self.db.execute(
                "SELECT claim_id, amount_sats, status, txid, created FROM claims "
                "WHERE payout_address=? ORDER BY created DESC LIMIT 10",
                (str(payout_address).strip(),)).fetchall()
        return {"payout_address": payout_address, "claims": [
            {"claim_id": c, "amount_sats": a, "status": st, "txid": tx, "created": cr}
            for c, a, st, tx, cr in rows]}

    def match_payments(self, txs):
        """Mark open claims paid from a list of treasury transactions.

        txs: [{"txid", "confirmations", "outputs": [(address, sats), ...]}]
        A claim is paid by one output to the treasury of exactly its amount,
        with enough confirmations, in a tx not already used for a claim.
        """
        newly = []
        with self.lock:
            used = {r[0] for r in self.db.execute(
                "SELECT txid FROM claims WHERE txid IS NOT NULL")}
            open_by_amount = {a: c for c, a in self.db.execute(
                "SELECT claim_id, amount_sats FROM claims WHERE status='open'")}
            for tx in txs:
                if tx["txid"] in used or tx["confirmations"] < self.claim_min_conf:
                    continue
                for addr, sats in tx["outputs"]:
                    if addr == self.treasury_address and sats in open_by_amount:
                        cid = open_by_amount.pop(sats)
                        self.db.execute(
                            "UPDATE claims SET status='paid', txid=?, paid_at=? WHERE claim_id=?",
                            (tx["txid"], time.time(), cid))
                        used.add(tx["txid"])
                        newly.append(cid)
                        break
            self.db.commit()
        return newly

    def stats(self):
        with self.lock:
            total_shares = self.db.execute("SELECT COUNT(*) FROM shares").fetchone()[0]
            miners = self.db.execute(
                "SELECT COUNT(DISTINCT payout_address) FROM miners").fetchone()[0]
            active = self.db.execute(
                "SELECT COUNT(DISTINCT miner_id) FROM chunks WHERE assigned>?",
                (time.time() - 3600,)).fetchone()[0]
            hits = self.db.execute("SELECT COUNT(*) FROM hit_reports").fetchone()[0]
            work, _ = self._work_by_address()
            bag_total = sum(self._bag_by_address().values())
            cursor = self.cursor
        return {
            "puzzle": self.puzzle,
            "target_address": self.target_address,
            "range": [hex(self.range_start), hex(self.range_end)],
            "keyspace_assigned_through": hex(cursor),
            "keyspace_assigned_fraction": (cursor - self.range_start) / (self.range_end - self.range_start),
            "share_bits": self.share_bits,
            "reward_per_share": self.reward_per_share,
            "miners": miners,
            "active_miners_last_hour": active,
            "total_shares": total_shares,
            "total_work_keys": sum(work.values()),
            "bag_owed_total": bag_total,
            "prize_sats": self.prize_sats,
            "puzzle_hits_reported": hits,
            "bag_budget": self.bag_budget,
            "bag_credited": bag_total,
            "bag_remaining": (None if self.bag_budget is None
                              else max(0, self.bag_budget - bag_total)),
            "claims_open": bool(self.treasury_address),
            "claim_fee_sats": self.claim_fee_sats,
            "treasury_address": self.treasury_address,
        }


def fetch_treasury_txs(api, address):
    """Recent transactions paying the treasury, from a mempool.space-style API."""
    def get(path):
        req = urllib.request.Request(api.rstrip("/") + path,
                                     headers={"User-Agent": "satoshisbag-pool"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    tip = int(get("/blocks/tip/height"))
    out = []
    for tx in get(f"/address/{address}/txs"):
        st = tx.get("status", {})
        conf = (tip - st["block_height"] + 1) if st.get("confirmed") else 0
        out.append({"txid": tx["txid"], "confirmations": conf,
                    "outputs": [(o.get("scriptpubkey_address"), o["value"]) for o in tx["vout"]]})
    return out


def watch_claims(pool, api, every):
    while True:
        try:
            paid = pool.match_payments(fetch_treasury_txs(api, pool.treasury_address))
            if paid:
                print(f"claims paid: {len(paid)}", flush=True)
        except Exception as e:  # noqa
            print(f"claim watcher: {e}", flush=True)
        time.sleep(every)


def make_handler(pool, register_limiter, request_limiter, trust_proxy):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SatoshisBagPool/1.1"

        def log_message(self, *a):  # quiet
            pass

        def _ip(self):
            if trust_proxy:
                fwd = self.headers.get("X-Forwarded-For", "")
                if fwd:
                    # The last entry is the one our own proxy/tunnel added;
                    # anything before it was supplied by the client.
                    return fwd.split(",")[-1].strip()
            return self.client_address[0]

        def _send(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length", 0))
            if n > MAX_BODY:
                raise ValueError("request too large")
            b = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(b, dict):
                raise ValueError("expected a JSON object")
            return b

        def do_GET(self):
            if not request_limiter.allow(self._ip()):
                return self._send({"error": "slow down"}, 429)
            path = self.path.split("?")[0]
            if path in ("/", "/stats"):
                self._send(pool.stats())
            elif path == "/ledger":
                self._send({"reward_per_share": pool.reward_per_share, "ledger": pool.ledger()})
            elif path == "/prize-split":
                self._send(pool.prize_split())
            elif path == "/claim-status":
                from urllib.parse import parse_qs, urlparse
                addr = parse_qs(urlparse(self.path).query).get("address", [""])[0]
                self._send(pool.claim_status(addr))
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self):
            ip = self._ip()
            if not request_limiter.allow(ip):
                return self._send({"error": "slow down"}, 429)
            try:
                b = self._body()
                if self.path == "/register":
                    if not register_limiter.allow(ip):
                        return self._send({"error": "too many registrations from this address"}, 429)
                    self._send({"miner_id": pool.register(b["payout_address"])})
                elif self.path == "/work":
                    self._send(pool.assign_chunk(str(b["miner_id"])))
                elif self.path == "/submit":
                    mid, cid = str(b["miner_id"]), str(b["chunk_id"])
                    if "keys" in b:  # batch: up to MAX_BATCH shares in one request
                        keys = b["keys"]
                        if not isinstance(keys, list) or len(keys) > MAX_BATCH:
                            raise ValueError(f"keys must be a list of at most {MAX_BATCH}")
                        results = [pool.submit(mid, cid, int(k)) for k in keys]
                        self._send({"accepted": sum(1 for r in results if r["accepted"]),
                                    "results": results})
                    else:
                        self._send(pool.submit(mid, cid, int(b["key"])))
                elif self.path == "/claim":
                    self._send(pool.create_claim(b["payout_address"]))
                elif self.path == "/report-hit":
                    self._send(pool.report_hit(str(b["miner_id"]), str(b["chunk_id"]), b["commitment"]))
                else:
                    self._send({"error": "not found"}, 404)
            except (KeyError, ValueError, TypeError) as e:
                self._send({"error": str(e) or "bad request"}, 400)
            except Exception:  # noqa
                self._send({"error": "server error"}, 500)

    return Handler


def main():
    ap = argparse.ArgumentParser(description="Satoshi's Bag mining pool coordinator.")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (keep 127.0.0.1 behind a tunnel or reverse proxy)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--puzzle", type=int, default=71, choices=sorted(PUZZLES))
    ap.add_argument("--share-bits", type=int, default=16,
                    help="share difficulty in leading zero bits (lower = more shares)")
    ap.add_argument("--reward-per-share", type=int, default=10, help="BAG per accepted share")
    ap.add_argument("--chunk-size", type=lambda s: int(s, 0), default=1 << 24,
                    help="keys per assigned chunk (default 2**24)")
    ap.add_argument("--prize-btc", type=float, default=None,
                    help="puzzle prize to split by work (default: puzzle number / 10, e.g. 7.1)")
    ap.add_argument("--min-chunk-seconds", type=float, default=30,
                    help="a miner gets a new chunk at most this often")
    ap.add_argument("--register-limit", type=int, default=20,
                    help="registrations allowed per client IP per hour")
    ap.add_argument("--request-limit", type=int, default=600,
                    help="requests allowed per client IP per minute")
    ap.add_argument("--trust-proxy", action="store_true",
                    help="read the client IP from X-Forwarded-For (only behind your own proxy/tunnel)")
    ap.add_argument("--bag-budget", type=int, default=None,
                    help="total BAG the pool may credit for mining (the mining allocation)")
    ap.add_argument("--treasury-address", default=None,
                    help="BTC address that receives claim fees (opens claims when set)")
    ap.add_argument("--claim-fee-sats", type=int, default=1500,
                    help="base claim fee in sats; each claim adds 1-999 sats to make it unique")
    ap.add_argument("--claim-confirmations", type=int, default=1)
    ap.add_argument("--chain-api", default="https://mempool.space/api",
                    help="mempool.space-compatible API used to spot claim payments")
    ap.add_argument("--db", default="pool.sqlite")
    ap.add_argument("--network", choices=["mainnet", "signet", "testnet"], default="mainnet",
                    help="Bitcoin network miners' payout addresses must be on")
    args = ap.parse_args()

    pool = Pool(args.db, args.puzzle, args.share_bits, args.reward_per_share, args.chunk_size,
                args.network, args.prize_btc, args.min_chunk_seconds,
                args.bag_budget, args.treasury_address, args.claim_fee_sats,
                args.claim_confirmations)
    if args.treasury_address:
        threading.Thread(target=watch_claims, args=(pool, args.chain_api, 60), daemon=True).start()
    handler = make_handler(pool, RateLimiter(args.register_limit, 3600),
                           RateLimiter(args.request_limit, 60), args.trust_proxy)
    print(f"Satoshi's Bag pool: puzzle #{args.puzzle} ({pool.target_address})")
    print(f"  range {hex(pool.range_start)}..{hex(pool.range_end)}  resume at {hex(pool.cursor)}")
    print(f"  share_bits={args.share_bits}  reward={args.reward_per_share} BAG/share  "
          f"prize split pool={pool.prize_sats / SATS_PER_BTC} BTC")
    print(f"  listening on http://{args.host}:{args.port}", flush=True)
    print(f"  BAG budget: {args.bag_budget if args.bag_budget is not None else 'uncapped'}  "
          f"claims: {'open, fee ' + str(args.claim_fee_sats) + ' sats' if args.treasury_address else 'closed'}",
          flush=True)
    ThreadingHTTPServer((args.host, args.port), handler).serve_forever()


if __name__ == "__main__":
    main()

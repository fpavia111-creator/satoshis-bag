#!/usr/bin/env python3
"""
End-to-end tests for the pool: a real server on localhost, the real miner.

    python3 test_pool.py
"""

import json
import multiprocessing as mp
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import miner  # noqa: E402
import pool_common as pc  # noqa: E402
import server  # noqa: E402

ADDR_A = "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"
ADDR_B = "1BgGZ9tcN4rm9KBzDn7KprQz87SZ26SAMH"


def start(pool, reg_limit=100, req_limit=100000):
    h = server.make_handler(pool, server.RateLimiter(reg_limit, 3600),
                            server.RateLimiter(req_limit, 60), False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def get(base, path):
    with urllib.request.urlopen(base + path) as r:
        return json.loads(r.read())


def find_share(start, end, bits):
    k = start
    while pc.leading_zero_bits(pc.share_hash(pc.pubkeys_for(k)[0])) < bits:
        k += 1
    assert k < end
    return k


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "pool.sqlite")

    def mkpool(self, **kw):
        args = dict(db_path=self.db, puzzle=71, share_bits=8, reward_per_share=10,
                    chunk_size=1 << 16, min_chunk_seconds=0)
        args.update(kw)
        return server.Pool(**args)

    def test_split_sats_sums_exactly(self):
        s = server.split_sats({"a": 1, "b": 1, "c": 1}, 710_000_000)
        self.assertEqual(sum(s.values()), 710_000_000)
        self.assertEqual(sorted(s.values()), [236_666_666, 236_666_667, 236_666_667])
        self.assertEqual(server.split_sats({}, 5), {})

    def test_share_rules(self):
        p = self.mkpool()
        m = p.register(ADDR_A)
        c = p.assign_chunk(m)
        s, e = int(c["start"]), int(c["end"])
        k = find_share(s, e, 8)
        self.assertTrue(p.submit(m, c["chunk_id"], k)["accepted"])
        self.assertEqual(p.submit(m, c["chunk_id"], k)["reason"], "duplicate share")
        self.assertEqual(p.submit(m, c["chunk_id"], e)["reason"], "out of range")
        other = p.register(ADDR_B)
        self.assertEqual(p.submit(other, c["chunk_id"], k)["reason"], "unknown chunk")
        with self.assertRaises(ValueError):
            p.register("bc1qnotanaddress")
        with self.assertRaises(ValueError):
            p.assign_chunk("nope")

    def test_cursor_survives_restart_and_no_overlap(self):
        p = self.mkpool()
        m = p.register(ADDR_A)
        c1 = p.assign_chunk(m)
        c2 = p.assign_chunk(m)
        self.assertEqual(c1["end"], c2["start"])
        p2 = self.mkpool()
        c3 = p2.assign_chunk(m)
        self.assertEqual(c3["start"], c2["end"])

    def test_chunk_throttle(self):
        p = self.mkpool(min_chunk_seconds=60)
        m = p.register(ADDR_A)
        self.assertEqual(p.assign_chunk(m)["chunk_id"], p.assign_chunk(m)["chunk_id"])

    def test_prize_split_weights_by_work_not_bag(self):
        p = self.mkpool()
        a, b = p.register(ADDR_A), p.register(ADDR_B)
        for miner_id, n in ((a, 3), (b, 1)):
            c = p.assign_chunk(miner_id)
            k, e = int(c["start"]), int(c["end"])
            for _ in range(n):
                k = find_share(k, e, 8)
                self.assertTrue(p.submit(miner_id, c["chunk_id"], k)["accepted"])
                k += 1
        # Raise the difficulty: one share at 10 bits is worth 4 shares at 8 bits.
        p.share_bits = 10
        c = p.assign_chunk(b)
        k = find_share(int(c["start"]), int(c["end"]), 10)
        self.assertTrue(p.submit(b, c["chunk_id"], k)["accepted"])

        split = {r["payout_address"]: r for r in p.prize_split()["split"]}
        self.assertEqual(split[ADDR_A]["work_keys"], 3 * 256)
        self.assertEqual(split[ADDR_B]["work_keys"], 256 + 1024)
        self.assertEqual(split[ADDR_A]["prize_sats"] + split[ADDR_B]["prize_sats"], 710_000_000)
        self.assertEqual(split[ADDR_A]["prize_sats"], 710_000_000 * 768 // 2048)
        # BAG is still per share, unaffected by the prize rule.
        led = {r["payout_address"]: r for r in p.ledger()}
        self.assertEqual(led[ADDR_A]["bag_owed"], 30)
        self.assertEqual(led[ADDR_B]["bag_owed"], 20)

    def test_hit_report_freezes_split_and_never_stores_key(self):
        p = self.mkpool()
        a = p.register(ADDR_A)
        c = p.assign_chunk(a)
        k = find_share(int(c["start"]), int(c["end"]), 8)
        p.submit(a, c["chunk_id"], k)
        p.report_hit(a, c["chunk_id"], pc.hit_commitment(k + 1, a))
        before = p.prize_split()
        self.assertTrue(before["status"].startswith("frozen"))
        # More work after the hit doesn't change the frozen split.
        k2 = find_share(k + 1, int(c["end"]), 8)
        p.submit(a, c["chunk_id"], k2)
        self.assertEqual(p.prize_split()["split"], before["split"])
        with self.assertRaises(ValueError):
            p.report_hit(a, c["chunk_id"], "not-hex")

    def test_end_to_end_real_miner_and_hit(self):
        """Server over HTTP + the real miner process. The 'puzzle' target is
        swapped for a key inside the first chunk so the hit path runs."""
        p = self.mkpool(chunk_size=1 << 14)
        secret = p.range_start + 9000
        p.target_hash160 = pc.hash160(pc.pubkeys_for(secret)[0]).hex()
        httpd, base = start(p)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            counters = {"scanned": mp.Value("q", 0), "shares": mp.Value("q", 0)}
            stop = mp.Event()
            miner.worker(base, ADDR_A, 120, 999, 0, counters, stop)
        finally:
            os.chdir(cwd)
        self.assertTrue(stop.is_set())
        self.assertEqual(counters["scanned"].value, 9001)
        found = open(os.path.join(self.tmp, "PUZZLE-71-KEY-FOUND-KEEP-PRIVATE.txt")).read()
        self.assertIn(f"{secret:064x}", found)

        st = get(base, "/stats")
        self.assertEqual(st["puzzle_hits_reported"], 1)
        self.assertGreater(st["total_shares"], 15)          # ~9001/256 ≈ 35 expected
        self.assertEqual(st["total_shares"], counters["shares"].value)
        split = get(base, "/prize-split")
        self.assertTrue(split["status"].startswith("frozen"))
        self.assertEqual(split["split"][0]["payout_address"], ADDR_A)
        self.assertEqual(split["split"][0]["prize_sats"], 710_000_000)
        # The key itself is nowhere in the pool's database.
        raw = open(self.db, "rb").read() + open(self.db + "-wal", "rb").read()
        self.assertNotIn(str(secret).encode(), raw)
        self.assertNotIn(f"{secret:064x}".encode(), raw)
        httpd.shutdown()

    def test_http_limits(self):
        p = self.mkpool()
        httpd, base = start(p, reg_limit=2)
        for _ in range(2):
            self.assertIn("miner_id", miner.rpc(base, "/register", {"payout_address": ADDR_A}))
        self.assertIn("too many", miner.rpc(base, "/register", {"payout_address": ADDR_A},
                                            retries=1)["error"])
        req = urllib.request.Request(base + "/work", data=b"x" * 5000, method="POST",
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 400)
        httpd.shutdown()


class ClaimAndBudgetTests(unittest.TestCase):
    TREASURY = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def mkpool(self, **kw):
        args = dict(db_path=os.path.join(self.tmp, "p.sqlite"), puzzle=71, share_bits=8,
                    reward_per_share=10, chunk_size=1 << 16, min_chunk_seconds=0,
                    treasury_address=self.TREASURY, claim_fee_sats=1500)
        args.update(kw)
        return server.Pool(**args)

    def mine(self, p, miner_id, n):
        c = p.assign_chunk(miner_id)
        k, e = int(c["start"]), int(c["end"])
        for _ in range(n):
            k = find_share(k, e, 8)
            self.assertTrue(p.submit(miner_id, c["chunk_id"], k)["accepted"])
            k += 1

    def test_budget_caps_bag_not_work(self):
        p = self.mkpool(bag_budget=45)          # 4 shares' worth (4.5 rounds down)
        a, b = p.register(ADDR_A), p.register(ADDR_B)
        self.mine(p, a, 3)
        self.mine(p, b, 3)
        led = {r["payout_address"]: r for r in p.ledger()}
        self.assertEqual(led[ADDR_A]["bag_owed"], 30)   # earliest shares get BAG first
        self.assertEqual(led[ADDR_B]["bag_owed"], 10)
        self.assertEqual(led[ADDR_B]["shares"], 3)       # work still recorded
        st = p.stats()
        self.assertEqual((st["bag_credited"], st["bag_remaining"]), (40, 5))
        split = {r["payout_address"]: r["work_keys"] for r in p.prize_split()["split"]}
        self.assertEqual(split[ADDR_A], split[ADDR_B])   # prize split unaffected

    def test_claim_flow(self):
        p = self.mkpool()
        with self.assertRaises(ValueError):
            p.create_claim(ADDR_A)                       # hasn't mined
        a, b = p.register(ADDR_A), p.register(ADDR_B)
        ca, cb = p.create_claim(ADDR_A), p.create_claim(ADDR_B)
        self.assertEqual(p.create_claim(ADDR_A)["claim_id"], ca["claim_id"])  # reused
        self.assertNotEqual(ca["amount_sats"], cb["amount_sats"])
        self.assertTrue(1501 <= ca["amount_sats"] <= 2499)
        self.assertEqual(ca["pay_to"], self.TREASURY)
        txs = [
            {"txid": "t0", "confirmations": 0, "outputs": [(self.TREASURY, ca["amount_sats"])]},
            {"txid": "t1", "confirmations": 3, "outputs": [(ADDR_B, ca["amount_sats"])]},
            {"txid": "t2", "confirmations": 2, "outputs": [(self.TREASURY, ca["amount_sats"] + 1)]},
        ]
        self.assertEqual(p.match_payments(txs), [])      # unconfirmed / wrong addr / wrong amt
        txs[0]["confirmations"] = 1
        self.assertEqual(p.match_payments(txs), [ca["claim_id"]])
        self.assertEqual(p.match_payments(txs), [])      # same tx can't pay twice
        led = {r["payout_address"]: r for r in p.ledger()}
        self.assertEqual((led[ADDR_A]["claims_paid"], led[ADDR_B]["claims_paid"]), (1, 0))
        self.assertEqual(p.claim_status(ADDR_A)["claims"][0]["status"], "paid")
        self.assertNotEqual(p.create_claim(ADDR_A)["claim_id"], ca["claim_id"])  # next round

    def test_claims_closed_without_treasury(self):
        p = self.mkpool(treasury_address=None)
        p.register(ADDR_A)
        with self.assertRaises(ValueError):
            p.create_claim(ADDR_A)

    def test_payout_script_only_pays_claimed(self):
        import subprocess
        runes = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "runes")
        work = tempfile.mkdtemp()
        led = {"reward_per_share": 10, "ledger": [
            {"payout_address": ADDR_A, "shares": 5, "bag_owed": 50, "claims_paid": 1},
            {"payout_address": ADDR_B, "shares": 5, "bag_owed": 50, "claims_paid": 0}]}
        lf = os.path.join(work, "l.json")
        json.dump(led, open(lf, "w"))
        script = os.path.join(runes, "build_payouts.py")
        env = dict(os.environ, SATOSHISBAG_PAYOUT_DIR=os.path.join(work, "payouts"))
        out = subprocess.run([sys.executable, script, "build", "--ledger-file", lf],
                             capture_output=True, text=True, env=env).stdout
        self.assertIn("1 miner(s), 50.00", out)
        self.assertIn("waiting for a claim fee", out)
        csv = open(os.path.join(work, "payouts", "epoch-0.unisat-0.csv")).read()
        self.assertEqual(csv, f"{ADDR_A},50.00\n")
        subprocess.run([sys.executable, script, "confirm", "--epoch", "0", "--txid", "x"],
                       capture_output=True, text=True, env=env, check=True)
        led["ledger"][0]["bag_owed"] = 80           # more mining, but no new claim
        json.dump(led, open(lf, "w"))
        out = subprocess.run([sys.executable, script, "build", "--ledger-file", lf],
                             capture_output=True, text=True, env=env).stdout
        self.assertIn("Nothing new to pay", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)

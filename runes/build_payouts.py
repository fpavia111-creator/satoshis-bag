#!/usr/bin/env python3
"""
Satoshi's Bag — turn the pool's share ledger into BAG rune payouts.

The pool (pool/server.py) counts accepted proof-of-work shares per miner. This
script reads that ledger and writes `ord` split files that send each miner the
BAG they have earned since the last payout, from the treasury wallet that
etched the rune. It also writes a plain address,amount list for UniSat's batch
send (unisat.io/utxo → Runes → Send), for operators without ord.

Two steps, so a failed broadcast never marks anyone as paid:

  1. build    — writes payouts/epoch-N.splits-K.yaml (one file per transaction)
                and payouts/epoch-N.pending.json
                Then the operator broadcasts each split file:
                  ord wallet split --fee-rate <sats/vB> --splits payouts/epoch-N.splits-K.yaml
  2. confirm  — after the transactions confirm, record them:
                  python3 build_payouts.py confirm --epoch N --txid <txid> [--txid ...]
                This folds the epoch into payouts/state.json (cumulative paid per
                address), so the next build only pays new shares.

Usage:
  python3 build_payouts.py build --ledger-url http://127.0.0.1:8080/ledger --network mainnet
  python3 build_payouts.py build --ledger-file ledger.json --network signet --rune SATOSHIS•BAG•TEST
  python3 build_payouts.py confirm --epoch 0 --txid abcd...

Trust model (Runes has no smart contracts): payouts are made by the operator,
but every input is public. Anyone can pull /ledger, rerun this script, and
check that the on-chain transfers match.
"""

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pool"))
from pool_common import valid_address  # noqa: E402  (shared with the pool server)

# The real rune, etched on mainnet 2026-12-19 (block 980832, tx index 1540).
# https://ordinals.com/rune/980832:1540
# etching tx 622816e9dacf42acfd80d4364ca78ea1d8b181c111a5a494b139c5faacb22195
RUNE = "SATOSHIS•BAG"
RUNE_ID = "980832:1540"
DIVISIBILITY = 2
SUPPLY = Decimal("1111111111")  # all premined to the treasury; no open mint
HERE = os.path.dirname(os.path.abspath(__file__))
PAYOUT_DIR = os.environ.get("SATOSHISBAG_PAYOUT_DIR", os.path.join(HERE, "payouts"))
STATE = os.path.join(PAYOUT_DIR, "state.json")

# ---------------------------------- payouts ----------------------------------

def load_ledger(url, path):
    if url:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read())
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def fmt(amount):
    return f"{Decimal(amount):.{DIVISIBILITY}f}"


def build(args):
    os.makedirs(PAYOUT_DIR, exist_ok=True)
    ledger = load_ledger(args.ledger_url, args.ledger_file)["ledger"]
    paid = load_json(STATE, {"paid": {}, "epochs": []})

    if any(n.startswith("epoch-") and n.endswith(".pending.json") for n in os.listdir(PAYOUT_DIR)):
        sys.exit("An earlier epoch is still pending. Confirm it first (or delete its .pending.json "
                 "if those transactions were never broadcast).")

    owed = {}
    claims = {}
    skipped = []
    for row in ledger:
        addr = row["payout_address"]
        if not valid_address(addr, args.network):
            if row["bag_owed"] > 0:
                skipped.append((addr, row["bag_owed"]))
            continue
        owed[addr] = owed.get(addr, 0) + row["bag_owed"]
        claims[addr] = claims.get(addr, 0) + row.get("claims_paid", 0)

    deltas = {a: total - paid["paid"].get(a, 0) for a, total in owed.items()}
    deltas = {a: d for a, d in deltas.items() if d > 0}

    # Claim fees: each payout to an address uses up one paid claim, so an
    # address is paid only if it has paid more claims than it has had payouts.
    # The claim fee covers that address's postage and share of the network fee.
    if not args.ignore_claims:
        counts = paid.setdefault("payouts_count", {})
        waiting = {a: d for a, d in deltas.items() if claims.get(a, 0) <= counts.get(a, 0)}
        deltas = {a: d for a, d in deltas.items() if a not in waiting}
        if waiting:
            print(f"  {len(waiting)} address(es) owed {fmt(sum(waiting.values()))} BAG are waiting "
                  f"for a claim fee and are left out of this run.")

    for addr, amt in skipped:
        print(f"  skipping {addr!r}: not a valid {args.network} address ({amt} BAG held in ledger)")

    if not deltas:
        print("Nothing new to pay.")
        return

    paid_before = sum(paid["paid"].values())
    if args.rune == RUNE and paid_before + sum(deltas.values()) > SUPPLY:
        sys.exit(f"Refusing: this would pay {fmt(paid_before + sum(deltas.values()))} BAG in "
                 f"total, more than the {fmt(SUPPLY)} that exist.")

    epoch = len(paid["epochs"])
    items = sorted(deltas.items())
    files, files_unisat = [], []
    for k in range(0, len(items), args.max_per_tx):
        chunk = items[k:k + args.max_per_tx]
        name = os.path.join(PAYOUT_DIR, f"epoch-{epoch}.splits-{k // args.max_per_tx}.yaml")
        with open(name, "w", encoding="utf-8") as f:
            f.write(f"# Satoshi's Bag payout, epoch {epoch}, part {k // args.max_per_tx}\n")
            f.write(f"# ord wallet split --fee-rate <sats/vB> --splits {os.path.basename(name)}\n")
            f.write("outputs:\n")
            for addr, amt in chunk:
                f.write(f"- address: {addr}\n  runes:\n    {args.rune}: {fmt(amt)}\n")
        files.append(name)

    # Same payouts as address,amount lines for UniSat batch send, split into the
    # same transaction groups.
    for k in range(0, len(items), args.max_per_tx):
        part = k // args.max_per_tx
        name = os.path.join(PAYOUT_DIR, f"epoch-{epoch}.unisat-{part}.csv")
        with open(name, "w", encoding="utf-8", newline="\n") as f:
            for addr, amt in items[k:k + args.max_per_tx]:
                f.write(f"{addr},{fmt(amt)}\n")
        files_unisat.append(name)

    rune_id = RUNE_ID if args.rune == RUNE else None
    with open(os.path.join(PAYOUT_DIR, f"epoch-{epoch}.pending.json"), "w", encoding="utf-8") as f:
        json.dump({"epoch": epoch, "network": args.network, "rune": args.rune, "rune_id": rune_id,
                   "payouts": deltas, "files": [os.path.basename(x) for x in files],
                   "unisat_files": [os.path.basename(x) for x in files_unisat]}, f, indent=2)

    total = sum(deltas.values())
    print(f"Epoch {epoch}: {len(deltas)} miner(s), {fmt(total)} {args.rune}"
          f"{f' (rune {RUNE_ID})' if args.rune == RUNE else ''} in {len(files)} transaction(s).")
    for x in files + files_unisat:
        print("  wrote", os.path.relpath(x, HERE))
    print("Send each part with `ord wallet split --splits <yaml>`, or paste the matching "
          ".csv into UniSat batch send (unisat.io/utxo, Runes tab, pick "
          f"{args.rune}). Then run: python3 build_payouts.py confirm --epoch {epoch} --txid <txid> ...")


def confirm(args):
    pend_path = os.path.join(PAYOUT_DIR, f"epoch-{args.epoch}.pending.json")
    if not os.path.exists(pend_path):
        sys.exit(f"No pending epoch {args.epoch}.")
    pend = load_json(pend_path, None)
    if len(args.txid) != len(pend["files"]):
        sys.exit(f"Epoch {args.epoch} has {len(pend['files'])} transaction(s); "
                 f"got {len(args.txid)} txid(s).")
    state = load_json(STATE, {"paid": {}, "epochs": []})
    counts = state.setdefault("payouts_count", {})
    for addr, amt in pend["payouts"].items():
        state["paid"][addr] = state["paid"].get(addr, 0) + amt
        counts[addr] = counts.get(addr, 0) + 1
    state["epochs"].append({"epoch": args.epoch, "txids": args.txid, "payouts": pend["payouts"]})
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.rename(pend_path, pend_path.replace(".pending.json", ".confirmed.json"))
    print(f"Epoch {args.epoch} recorded as paid ({len(pend['payouts'])} miner(s)).")


def main():
    ap = argparse.ArgumentParser(description="Build BAG rune payouts from the pool ledger.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    src = b.add_mutually_exclusive_group(required=True)
    src.add_argument("--ledger-url")
    src.add_argument("--ledger-file")
    b.add_argument("--network", choices=["mainnet", "signet", "testnet"], default="mainnet")
    b.add_argument("--max-per-tx", type=int, default=100, help="recipients per split transaction")
    b.add_argument("--ignore-claims", action="store_true",
                   help="pay every address owed BAG, whether or not it paid a claim fee")
    b.add_argument("--rune", default=RUNE, help=f"rune to pay out (default {RUNE}; e.g. a signet test rune)")
    c = sub.add_parser("confirm")
    c.add_argument("--epoch", type=int, required=True)
    c.add_argument("--txid", action="append", required=True)
    args = ap.parse_args()
    build(args) if args.cmd == "build" else confirm(args)


if __name__ == "__main__":
    main()

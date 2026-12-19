#!/usr/bin/env python3
"""
Satoshi's Bag — verify a reported find, Bitcoin-native.

This lets anyone confirm that a reported find is real. (The pool's rule for a
find is that the prize is split by work; see GET /prize-split. BAG plays no
part in it.) The proof uses Bitcoin's own standard
signed-message format (the one wallets produce with "Sign message" and
`bitcoin-cli verifymessage` checks):

  1. The finder signs this exact message with the key for the puzzle address:
         Satoshi's Bag find report | puzzle <N> | reported by <their BTC address>
     (Any wallet holding the key can do this, e.g. Bitcoin Core:
      bitcoin-cli signmessagewithprivkey <WIF> "<message>")
  2. They publish the message and the base64 signature, only after the prize
     coins have moved: the signature reveals the public key, and with it the
     key in a small puzzle range can be found quickly.
  3. Anyone runs this script. If it verifies, the report is proven: the signer
     holds the puzzle key. The find is logged.

The key itself is never revealed. This script only reads public data; it holds
no keys and moves no coins.

Scope: puzzle addresses are legacy P2PKH ("1..."), so that is the only
signature type accepted here.

    python3 verify_find.py --puzzle 71 --reporter bc1q... --signature <base64>
"""

import argparse
import base64
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pool"))
import pool_common as pc  # noqa: E402
from coincurve import PublicKey  # noqa: E402

PUZZLES = {
    71: "1PWo3JeB9jrGwfHDNpdGK54CRas7fsVzXU",
    72: "1JTK7s9YVYywfm5XUH7RNhHJH1LshCaRFR",
    73: "12VVRNPi4SJqUTsp6FmqDqY5sGosDtysn4",
    74: "1FWGcVDK3JGzCC3WtkYetULPszMaK2Jksv",
    75: "1J36UjUByGroXcCvmj13U6uwaVv9caEeAt",
}


def find_message(puzzle, reporter):
    return f"Satoshi's Bag find report | puzzle {puzzle} | reported by {reporter}"


def _varint(n):
    if n < 0xFD:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + n.to_bytes(2, "little")
    return b"\xfe" + n.to_bytes(4, "little")


def message_hash(message: str) -> bytes:
    m = message.encode()
    data = b"\x18Bitcoin Signed Message:\n" + _varint(len(m)) + m
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def recover_address(message: str, sig_b64: str):
    """Return the P2PKH address that produced this signature, or None."""
    try:
        sig = base64.b64decode(sig_b64, validate=True)
    except Exception:
        return None
    if len(sig) != 65:
        return None
    header = sig[0]
    if 27 <= header <= 30:
        compressed, recid = False, header - 27
    elif 31 <= header <= 34:
        compressed, recid = True, header - 31
    else:
        return None  # segwit/other signature types are not puzzle addresses
    try:
        pub = PublicKey.from_signature_and_message(sig[1:] + bytes([recid]),
                                                   message_hash(message), hasher=None)
    except Exception:
        return None
    return pc.p2pkh_address(pub.format(compressed))


def verify(puzzle, reporter, sig_b64):
    target = PUZZLES[puzzle]
    msg = find_message(puzzle, reporter)
    signer = recover_address(msg, sig_b64)
    return signer == target, msg, signer, target


def main():
    ap = argparse.ArgumentParser(description="Verify a reported Satoshi's Bag find.")
    ap.add_argument("--puzzle", type=int, required=True, choices=sorted(PUZZLES))
    ap.add_argument("--reporter", required=True, help="the BTC address named in the report")
    ap.add_argument("--signature", required=True, help="base64 signed-message signature")
    a = ap.parse_args()
    ok, msg, signer, target = verify(a.puzzle, a.reporter, a.signature)
    print(f"message : {msg}")
    print(f"target  : {target}")
    print(f"signer  : {signer}")
    print("VALID REPORT: signer holds the puzzle key."
          if ok else "INVALID: signature does not come from the puzzle key for this exact message.")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

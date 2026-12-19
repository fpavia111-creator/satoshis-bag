"""
Shared primitives for the Satoshi's Bag mining pool.

The pool pays BAG for *contributed compute*. Compute is measured with the same
probabilistic proof-of-work that real Bitcoin pools use: a "share" is a key
whose derived hash clears a difficulty bar far easier than the real puzzle_hit.
Finding a share is cheap to verify (one hash) but is statistical evidence that
the miner did ~2**share_bits hashes of real work. No share can be forged
without actually computing keys, so accepted-share count is a sound proxy for
compute delivered.

This module is chain-agnostic: it is the same whether BAG settles as an ERC-20,
a Bitcoin Rune, or anything else. Only the *payout rail* differs by chain.

Address derivation here matches grinder/grinder.py (verified against the
canonical secp256k1 test vector: key 1 -> 1BgGZ9tcN4rm9KBzDn7KprQz87SZ26SAMH).
"""

import hashlib

from coincurve import PrivateKey

try:
    from Crypto.Hash import RIPEMD160

    def _ripemd160(b: bytes) -> bytes:
        h = RIPEMD160.new()
        h.update(b)
        return h.digest()
except Exception:
    def _ripemd160(b: bytes) -> bytes:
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


def pubkeys_for(key_int: int):
    """Return (compressed, uncompressed) SEC public keys for a private scalar."""
    pk = PrivateKey(key_int.to_bytes(32, "big"))
    return pk.public_key.format(True), pk.public_key.format(False)


def hash160(pubkey: bytes) -> bytes:
    return _ripemd160(hashlib.sha256(pubkey).digest())


def p2pkh_address(pubkey: bytes) -> str:
    return b58check(b"\x00" + hash160(pubkey))


def leading_zero_bits(digest: bytes) -> int:
    """Number of leading zero bits in a byte string (the share's 'difficulty')."""
    n = 0
    for byte in digest:
        if byte == 0:
            n += 8
            continue
        # count leading zeros in this byte
        n += 8 - byte.bit_length()
        break
    return n


def share_hash(compressed_pubkey: bytes) -> bytes:
    """
    The proof-of-work hash for a share. Double-SHA256 over the compressed
    public key — cheap for the pool to recheck, unpredictable for the miner, so
    the only way to find one below the difficulty bar is to actually compute
    keys and look.
    """
    return hashlib.sha256(hashlib.sha256(compressed_pubkey).digest()).digest()


def verify_share(key_int: int, start: int, end: int, share_bits: int, target_hash160_hex: str):
    """
    Re-verify a submitted share. Returns a dict describing the result:
      - in_range: key falls inside the assigned chunk
      - is_share: share_hash clears the difficulty bar
      - bits: the share's actual leading-zero-bit count
      - puzzle_hit: True if this key actually hits the committed target (near-zero
        probability) — the pool records it and the miner is told to REPORT, not
        sweep.
    A share is accepted iff in_range and is_share.
    """
    in_range = start <= key_int < end
    comp, uncomp = pubkeys_for(key_int)
    bits = leading_zero_bits(share_hash(comp))
    is_share = bits >= share_bits
    target = bytes.fromhex(target_hash160_hex) if target_hash160_hex else b""
    puzzle_hit = bool(target) and (hash160(comp) == target or hash160(uncomp) == target)
    return {
        "in_range": in_range,
        "is_share": is_share,
        "bits": bits,
        "puzzle_hit": puzzle_hit,
    }


# Convenience: hash160 of a known address, by base58check-decoding it.
def address_to_hash160_hex(addr: str) -> str:
    n = 0
    for c in addr.encode():
        n = n * 58 + _B58.index(c)
    full = n.to_bytes((n.bit_length() + 7) // 8, "big")
    pad = len(addr) - len(addr.lstrip("1"))
    data = b"\x00" * pad + full
    return data[1:-4].hex()  # strip version byte + 4-byte checksum


# ---------- Bitcoin address validation (base58check + bech32/bech32m) ----------

_B58_STR = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BECH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _b58check_version(addr):
    n = 0
    for c in addr:
        if c not in _B58_STR:
            return None
        n = n * 58 + _B58_STR.index(c)
    full = n.to_bytes((n.bit_length() + 7) // 8, "big")
    data = b"\x00" * (len(addr) - len(addr.lstrip("1"))) + full
    if len(data) != 25:
        return None
    if hashlib.sha256(hashlib.sha256(data[:-4]).digest()).digest()[:4] != data[-4:]:
        return None
    return data[0]


def _bech32_polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((b >> i) & 1) else 0
    return chk


def _bech32_hrp(addr):
    a = addr.lower()
    if addr != a and addr != addr.upper():
        return None
    pos = a.rfind("1")
    if pos < 1 or pos + 7 > len(a):
        return None
    hrp, data = a[:pos], a[pos + 1:]
    if any(c not in _BECH for c in data):
        return None
    vals = [_BECH.index(c) for c in data]
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    const = _bech32_polymod(expanded + vals)
    witver = vals[0]
    if (witver == 0 and const != 1) or (witver > 0 and const != 0x2BC830A3):
        return None
    return hrp


def valid_address(addr, network):
    if network == "mainnet":
        return _bech32_hrp(addr) == "bc" or _b58check_version(addr) in (0x00, 0x05)
    return _bech32_hrp(addr) == "tb" or _b58check_version(addr) in (0x6F, 0xC4)


def hit_commitment(key_int: int, miner_id: str) -> str:
    """
    Commitment a miner sends instead of a winning key. It proves nothing on its
    own and reveals nothing about the key (or its public key, which would let
    anyone search the rest of the small puzzle range). Later the finder can open
    it by showing the key, or prove the find with runes/verify_find.py.
    """
    msg = f"satoshisbag-hit|{miner_id}|{key_int:064x}".encode()
    return hashlib.sha256(msg).hexdigest()

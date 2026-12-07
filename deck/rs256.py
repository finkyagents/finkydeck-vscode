"""RS256 signatures and JSON Web Tokens from an RSA private key in PEM, on the standard library alone: RSASSA-PKCS1-v1_5
with SHA-256 (RFC 8017), the signature a GitHub App signs its JWT with. The key is read from its PEM for each signing
and kept nowhere. The private exponent is applied to a blinded value, so how long a signing takes says nothing of the
key, and every signature is checked with the public exponent before it is given out."""
import base64
import binascii
import collections
import hashlib
import json
import secrets

SEQUENCE, INTEGER, OCTETS, OID = 0x30, 0x02, 0x04, 0x06
RSA = bytes.fromhex("2a864886f70d010101")  # the object identifier rsaEncryption, which a PKCS #8 key names
SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")  # DigestInfo up to the SHA-256 digest itself
LEAST_BITS = 2048
Key = collections.namedtuple("Key", "n e d p q dp dq qinv")  # an RSA private key's numbers, as PKCS #1 lists them


def element(data, at=0):
    """(tag, contents, where the next element starts) of the DER element at `at`."""
    if at + 2 > len(data):
        raise ValueError("DER cut short")
    tag, size, at = data[at], data[at + 1], at + 2
    if size & 0x80:
        count = size & 0x7F
        if not 1 <= count <= 4 or at + count > len(data):
            raise ValueError("DER length out of range")
        size, at = int.from_bytes(data[at:at + count], "big"), at + count
    if at + size > len(data):
        raise ValueError("DER cut short")
    return tag, data[at:at + size], at + size


def elements(data):
    """The (tag, contents) of each DER element in `data`, which they fill."""
    found, at = [], 0
    while at < len(data):
        tag, contents, at = element(data, at)
        found.append((tag, contents))
    return found


def der_of(pem):
    """The DER bytes of a PEM block: its lines between BEGIN and END, base64."""
    lines = [line.strip() for line in pem.strip().splitlines()]
    if len(lines) < 3 or not (lines[0].startswith("-----BEGIN ") and lines[-1].startswith("-----END ")):
        raise ValueError("not a PEM block")
    try:
        return base64.b64decode("".join(lines[1:-1]), validate=True)
    except binascii.Error:
        raise ValueError("not base64") from None


def key_of(der):
    """The RSA private key in a PKCS #1 RSAPrivateKey, or in the PKCS #8 PrivateKeyInfo that wraps one."""
    tag, contents, end = element(der)
    if tag != SEQUENCE or end != len(der):
        raise ValueError("not a DER sequence")
    parts = elements(contents)
    if len(parts) >= 3 and parts[1][0] == SEQUENCE and parts[2][0] == OCTETS:  # PKCS #8
        if elements(parts[1][1])[:1] != [(OID, RSA)]:
            raise ValueError("not an RSA key")
        return key_of(parts[2][1])
    if len(parts) != 9 or any(tag != INTEGER for tag, _ in parts):  # two primes only: version 0
        raise ValueError("not a two-prime RSA private key")
    version, *numbers = (int.from_bytes(value, "big", signed=True) for _, value in parts)
    key = Key(*numbers)
    if version != 0 or min(key) <= 0 or key.p * key.q != key.n or key.n.bit_length() < LEAST_BITS:
        raise ValueError(f"not a consistent RSA key of {LEAST_BITS} bits or more")
    return key


def private(key, value):
    """value ** d mod n, by the Chinese remainder theorem, on value blinded by a random r ** e."""
    r = secrets.randbelow(key.n - 2) + 2
    blinded = value * pow(r, key.e, key.n) % key.n
    m1, m2 = pow(blinded, key.dp, key.p), pow(blinded, key.dq, key.q)
    signed = (m2 + key.qinv * (m1 - m2) % key.p * key.q) * pow(r, -1, key.n) % key.n
    if pow(signed, key.e, key.n) != value:  # a fault in the arithmetic would give away a factor of n
        raise ValueError("the signature does not check")
    return signed


def sign(pem, message):
    """The RS256 signature of the bytes `message` with the RSA private key in `pem`: a ValueError that names no
    part of the key when it is not one."""
    key = key_of(der_of(pem))
    size = (key.n.bit_length() + 7) // 8
    digest = SHA256 + hashlib.sha256(message).digest()
    encoded = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return private(key, int.from_bytes(encoded, "big")).to_bytes(size, "big")


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwt(pem, claims):
    """A JSON Web Token of `claims`, signed RS256 with the key in `pem`."""
    head, body = (b64url(json.dumps(part, separators=(",", ":")).encode()) for part in ({"alg": "RS256", "typ": "JWT"}, claims))
    return f"{head}.{body}.{b64url(sign(pem, f'{head}.{body}'.encode()))}"

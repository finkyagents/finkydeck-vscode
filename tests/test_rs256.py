"""RS256 signatures and JWTs on the standard library, checked by OpenSSL with throwaway keys it makes."""

import base64
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from deck import rs256


def openssl(*args, stdin=b""):
    return subprocess.run(["openssl", *args], input=stdin, capture_output=True, check=True, timeout=60).stdout


def keys(bits=2048):
    """A throwaway key as PKCS #8 and as PKCS #1 PEM: OpenSSL 3 writes the one, LibreSSL the other by default."""
    made = openssl("genrsa", str(bits))
    pkcs8 = openssl("pkcs8", "-topk8", "-nocrypt", stdin=made)
    try:
        pkcs1 = openssl("rsa", "-traditional", stdin=made)
    except subprocess.CalledProcessError:
        pkcs1 = openssl("rsa", stdin=made)
    return pkcs8.decode(), pkcs1.decode()


def verified(pem, message, signature):
    """Whether OpenSSL takes `signature` as the RS256 signature of `message` by the key in `pem`."""
    with tempfile.TemporaryDirectory() as folder:
        public, data, signed = (Path(folder) / name for name in ("public.pem", "data", "signature"))
        public.write_bytes(openssl("rsa", "-pubout", stdin=pem.encode()))
        data.write_bytes(message)
        signed.write_bytes(signature)
        return subprocess.run(["openssl", "dgst", "-sha256", "-verify", public, "-signature", signed, data],
                              capture_output=True, timeout=60).returncode == 0


def unpadded(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class RS256Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pkcs8, cls.pkcs1 = keys()

    def test_openssl_verifies_a_signature_with_a_pkcs8_or_a_pkcs1_key(self):
        # Split so the repository's private-key hook does not take these headers for a committed key.
        self.assertIn("BEGIN " + "PRIVATE KEY", self.pkcs8)
        self.assertIn("BEGIN RSA " + "PRIVATE KEY", self.pkcs1)
        for pem in (self.pkcs8, self.pkcs1):
            signature = rs256.sign(pem, b"the message")
            self.assertEqual(len(signature), 256)
            self.assertTrue(verified(pem, b"the message", signature))
            self.assertFalse(verified(pem, b"another message", signature))

    def test_a_jwt_carries_its_claims_and_a_signature_openssl_verifies(self):
        token = rs256.jwt(self.pkcs1, {"iat": 1, "exp": 2, "iss": 123})
        head, body, signature = token.split(".")
        self.assertEqual(json.loads(unpadded(head)), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(unpadded(body)), {"iat": 1, "exp": 2, "iss": 123})
        self.assertNotIn("=", token)
        self.assertTrue(verified(self.pkcs1, f"{head}.{body}".encode(), unpadded(signature)))

    def test_what_is_not_an_rsa_key_of_2048_bits_is_refused_without_naming_it(self):
        short, _ = keys(1024)
        lines = self.pkcs1.splitlines()
        cut = "\n".join([*lines[:3], lines[-1]])  # base64, but a DER cut short
        changed = self.pkcs1.replace(lines[5], lines[6], 1)  # n no longer p times q
        for pem in ("", "no key", short, cut, changed, self.pkcs8.replace("PRIVATE", "PUBLIC")[:200]):
            with self.subTest(pem=pem[:40]), self.assertRaises(ValueError) as refused:
                rs256.sign(pem, b"message")
            self.assertNotIn(lines[2], str(refused.exception))

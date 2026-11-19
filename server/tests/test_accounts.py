"""Password hashing and login tokens.

Two things are worth pinning with tests here:

* the same password hashes differently every time (the salt is random), and
  both hashes still verify -- otherwise a leaked database lets one rainbow
  table crack every account at once;
* a token is stored as its SHA-256, never in the clear, so reading the database
  file does not give anyone a working login.

scrypt parameters are the defaults from the Python docs for `n=2**14`; they
take a few milliseconds per hash, which is the point.
"""

import unittest

from heurena_server.core.accounts import (
    hash_password,
    hash_token,
    issue_token,
    verify_password,
)


class TestPassword(unittest.TestCase):
    def test_verifies_the_right_password(self):
        stored = hash_password("correct horse battery staple")
        self.assertTrue(verify_password("correct horse battery staple", stored))

    def test_rejects_the_wrong_password(self):
        stored = hash_password("correct horse")
        self.assertFalse(verify_password("correct hors", stored))
        self.assertFalse(verify_password("", stored))
        self.assertFalse(verify_password("correct horse ", stored))

    def test_the_same_password_hashes_differently_each_time(self):
        # Random salt. Two identical passwords must not produce equal hashes,
        # or one leaked table cracks every account that shares a password.
        a = hash_password("same")
        b = hash_password("same")
        self.assertNotEqual(a, b)
        self.assertTrue(verify_password("same", a))
        self.assertTrue(verify_password("same", b))

    def test_format_is_salt_dollar_hash(self):
        stored = hash_password("x")
        salt_hex, _, hash_hex = stored.partition("$")
        self.assertEqual(len(salt_hex), 32, "16-byte salt, hex")
        self.assertEqual(len(hash_hex), 128, "64-byte scrypt output, hex")

    def test_a_malformed_stored_value_is_rejected_not_crashed(self):
        # Direct database edits happen (L12/L31). A broken value should read as
        # "wrong password", not as a 500 that reveals the account exists.
        for broken in ("", "no-dollar", "zz$zz", "abc$def"):
            with self.subTest(broken=broken):
                self.assertFalse(verify_password("anything", broken))


class TestToken(unittest.TestCase):
    def test_tokens_are_unique_and_long(self):
        tokens = {issue_token() for _ in range(50)}
        self.assertEqual(len(tokens), 50)
        for token in tokens:
            self.assertGreaterEqual(len(token), 32)

    def test_token_is_stored_hashed(self):
        token = issue_token()
        digest = hash_token(token)
        self.assertNotEqual(digest, token)
        self.assertEqual(len(digest), 64, "SHA-256 hex")
        self.assertEqual(digest, hash_token(token), "hashing is deterministic")

    def test_different_tokens_hash_differently(self):
        self.assertNotEqual(hash_token(issue_token()), hash_token(issue_token()))


if __name__ == "__main__":
    unittest.main()
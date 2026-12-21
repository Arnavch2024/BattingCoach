import unittest

from auth import create_session_token, verify_session_token

SECRET = "unit-test-secret"


class TestSessionTokens(unittest.TestCase):
    def test_round_trip(self):
        token = create_session_token("a@b.com", SECRET)
        self.assertEqual(verify_session_token(token, SECRET), "a@b.com")

    def test_wrong_secret_rejected(self):
        token = create_session_token("a@b.com", SECRET)
        self.assertIsNone(verify_session_token(token, "other-secret"))

    def test_tampered_payload_rejected(self):
        token = create_session_token("a@b.com", SECRET)
        forged = create_session_token("victim@b.com", "attacker-secret")
        body = forged.split(".")[0]
        self.assertIsNone(verify_session_token(f"{body}.{token.split('.')[1]}", SECRET))

    def test_expired_rejected(self):
        token = create_session_token("a@b.com", SECRET, ttl=60, now=1000.0)
        self.assertIsNone(verify_session_token(token, SECRET, now=1061.0))
        self.assertEqual(verify_session_token(token, SECRET, now=1059.0), "a@b.com")

    def test_garbage_rejected(self):
        for bad in ["", "abc", "a.b", "....", "e30.e30"]:
            self.assertIsNone(verify_session_token(bad, SECRET))


if __name__ == "__main__":
    unittest.main()

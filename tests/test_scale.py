"""The scale finder's code gate: the agent proposes, code decides. Every bad shape must be rejected for the right reason."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import src_scale as s

CFG = {"tokens_per_request_floor": 500}
BASE = {"found": True, "url": "https://example.com", "quote": "We now process 2 billion tokens every day across our product",
        "quantity": 2e9, "unit": "tokens", "period": "day", "published": "2026-09", "what": "tokens processed"}


class Gate(unittest.TestCase):
    def why(self, **kw):
        r = s.check(dict(BASE, **kw), CFG)
        self.assertFalse(r["checked"])
        return r["why"]

    def test_money(self): self.assertIn("money", self.why(quote="We raised $50M and process 2 billion tokens a day"))
    def test_funding_url(self): self.assertIn("funding", self.why(url="https://x.com/blog/acme-raises-50m-series-b"))
    def test_cumulative(self): self.assertIn("cumulative", self.why(period="cumulative"))
    def test_training(self): self.assertIn("training", self.why(what="tokens used for training"))
    def test_old(self): self.assertIn("24 months", self.why(published="2023-01"))
    def test_users(self): self.assertIn("unit", self.why(unit="users"))
    def test_not_found(self): self.assertEqual(s.check({"found": False}, CFG), {"found": False})

    def test_request_floor_converts(self):
        s.quote_on_page = lambda q, u: True  # page check stubbed: this test is about the conversion only
        r = s.check(dict(BASE, quantity=1e6, unit="requests", period="day", quote="We handle 1 million AI requests a day"), CFG)
        self.assertTrue(r["checked"]); self.assertEqual(r["tokens_month"], 1e6 * 30 * 500)


if __name__ == "__main__":
    unittest.main(verbosity=1)

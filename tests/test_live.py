"""Live scorer and display-safety regressions found in the 2026-11-10 end-to-end QA."""
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import live
from common import money_url, scrub_money_text


class Handler(live.H):
    """Drive the request handler without a socket."""
    def __init__(self, body, path="/api/score"):
        self.path, self.headers = path, {"Content-Length": str(len(body))}
        self.rfile, self.wfile, self.sent = io.BytesIO(body), io.BytesIO(), None

    def send_response(self, code, message=None):
        self.sent = code

    def send_header(self, *a):
        pass

    def end_headers(self):
        pass


class Api(unittest.TestCase):
    def post(self, body):
        h = Handler(body if isinstance(body, bytes) else json.dumps(body).encode())
        h.do_POST()
        return h.sent, json.loads(h.wfile.getvalue() or b"{}")

    def test_non_object_bodies_are_400_not_a_dropped_connection(self):
        for b in ([], "x", None, {"domain": 123}, {"domain": ["a.com"]}, b"not json"):
            code, out = self.post(b)
            self.assertEqual(code, 400, b)
            self.assertIn("error", out)


class Lookup(unittest.TestCase):
    def test_account_row_wins_over_a_person_at_the_same_domain(self):
        rows = json.loads((ROOT / "site" / "scores_list.json").read_text())["rows"]
        acct = {x["domain"] for x in rows if x["kind"] == "account" and x.get("domain") and x["lane"] != "am" and not x.get("not_buyer")}
        dom = next((r["domain"] for r in rows if r["kind"] == "person" and r.get("domain") in acct), None)
        if not dom:
            self.skipTest("no domain with both a person and an account row")
        _, rid = live.find_existing(dom)
        self.assertFalse(rid.startswith("p:"))

    def test_openrouter_match_is_the_apps_own_domain_only(self):
        # an app without a domain must never be credited to the host of its URL (github.com <- Roo Code's repo)
        src = (ROOT / "pipeline" / "live.py").read_text()
        self.assertIn('x.get("domain") and norm(x["domain"])', src)
        self.assertNotIn('x.get("domain") or x.get("url")', src)

    def test_only_settled_runs_are_reused(self):
        step = lambda **st: [{"name": k, "status": v} for k, v in st.items()]
        self.assertTrue(live.reusable({"status": "done", "steps": step(workload="done", enrich="done")}))
        self.assertFalse(live.reusable({"status": "done", "steps": step(workload="failed", enrich="done")}))
        self.assertTrue(live.reusable({"status": "stopped", "steps": step(lookup="stopped")}))
        self.assertFalse(live.reusable({"status": "stopped", "steps": step(lookup="done", site="stopped")}))


class Evidence(unittest.TestCase):
    def test_agent_evidence_must_be_about_the_company(self):
        import route
        a = {"domain": "diffusion.studio", "name": "Diffusion Studio"}
        self.assertTrue(route.about_company(a, "https://diffusion.studio/docs"))            # its own site
        self.assertTrue(route.about_company(a, "https://github.com/diffusionstudio/editor")) # its own org
        route.about_company.__globals__["OFFSITE"]["dropped"].clear()


class Money(unittest.TestCase):
    def test_funding_and_revenue_sentences_are_cut_prices_redacted(self):
        self.assertEqual(scrub_money_text("Suno has raised $125 million to build music."), "")
        self.assertNotIn("$", scrub_money_text("grew a product from $5M to $60M revenue, then left."))
        self.assertEqual(scrub_money_text("Pro is $11.99 / mo, cancel anytime."), "Pro is [price], cancel anytime.")
        self.assertEqual(scrub_money_text("The Gemini app passed 1 billion monthly users"), "The Gemini app passed 1 billion monthly users")

    def test_funding_pages_are_not_sources(self):
        for u in ("https://suno.com/blog/fundraising-announcement-may-2024", "https://elevenlabs.io/blog/tender-22bn",
                  "https://x.com/blog/acme-raises-series-a"):
            self.assertTrue(money_url(u), u)
        self.assertFalse(money_url("https://modal.com/blog/suno-case-study"))


if __name__ == "__main__":
    unittest.main(verbosity=1)

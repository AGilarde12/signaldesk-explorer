"""The agentic machinery: durable workflow runs, the approval gate, scheduled re-checks."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import route
import workflow as wf

LEAD = {"id": "p:test", "kind": "person", "motion": "inbound", "name": "Test Person", "company": "Acme", "intent": 10, "product": 0,
        "priority": 5, "evidence": {"text": "Forked a Fireworks repo", "url": "https://example.com", "date": "2026-11-01"}}
RESEARCH = {"identified": "yes", "role": "buyer", "hand_raise": False, "signal": "forked a repo",
            "person": {"name": "Test Person", "title": "CTO", "company": "Acme", "domain": "acme-test.example", "proof_url": "https://example.com/p"},
            "company": {"ai_product": True, "pays_inference": True, "open_models": True, "evidence": []}}


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        wf.RUNS = Path(self.tmp.name)
        wf.CTX.clear()
        wf.CTX.update({"acc": {}, "lead": {}})
        self.calls = {"research": 0}
        self.orig = dict(wf.FNS)

    def tearDown(self):
        wf.FNS.clear()
        wf.FNS.update(self.orig)
        self.tmp.cleanup()

    def test_failed_step_resumes_without_redoing_finished_steps(self):
        def flaky(run):
            self.calls["research"] += 1
            if self.calls["research"] <= 3:  # fails every retry on the first pass
                raise RuntimeError("agent timed out")
            return RESEARCH
        wf.FNS["research"] = flaky
        wf.RETRY["research"] = 3
        wf.time.sleep = lambda s: None
        run = wf.start(LEAD)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["steps"]["receive"]["status"], "done")
        receive_finished = run["steps"]["receive"]["finished"]
        for s in run["steps"].values():
            if s["status"] == "failed":
                s["status"] = "pending"
        run = wf.advance(run)
        self.assertEqual(run["steps"]["receive"]["finished"], receive_finished)  # not re-run
        self.assertEqual(run["steps"]["research"]["status"], "done")
        self.assertEqual(self.calls["research"], 4)

    def test_same_event_twice_is_one_run(self):
        wf.FNS["research"] = lambda run: RESEARCH
        a, b = wf.start(LEAD), wf.start(LEAD)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len([f for f in wf.RUNS.glob("*.json")]), 1)

    def test_sales_lane_waits_for_a_person_then_writes_crm(self):
        wf.FNS["research"] = lambda run: RESEARCH
        wf.FNS["verify"] = lambda run: {"identity": "verified", "facts": {}, "account": None, "notes": []}
        wf.FNS["score"] = lambda run: {"fit": 90, "intent": 40, "product": 0, "priority": 70, "hand_raise": False, "fit_from": "test"}
        wf.FNS["route"] = lambda run: {"route": "nurture", "lane": "sdr_ai_native"}
        wf.FNS["draft"] = lambda run: {"text": "Hi."}
        run = wf.start(LEAD)
        self.assertEqual(run["status"], "waiting_approval")
        self.assertNotIn("crm", {k for k, v in run["steps"].items() if v["status"] == "done"})
        run["decision"] = {"status": "approved", "by": "tester", "at": "2026-11-10"}
        run["steps"]["approval"]["status"] = "pending"
        run = wf.advance(run)
        self.assertEqual(run["status"], "done")
        self.assertTrue(run["steps"]["crm"]["output"]["preview_only"])

    def test_customer_is_suppressed_before_any_agent_call(self):
        wf.CTX["acc"] = {"cust.example": {"name": "Cust", "domain": "cust.example", "existing_customer": True}}
        wf.FNS["research"] = lambda run: self.fail("research must not run for a customer")
        run = wf.start(dict(LEAD, id="p:cust", account="cust.example"))
        self.assertEqual(run["status"], "stopped")
        self.assertEqual(run["stopped_at"], "suppress")

    def test_unverified_identity_never_reaches_a_rep(self):
        wf.FNS["research"] = lambda run: RESEARCH
        wf.FNS["verify"] = lambda run: {"identity": "unverified", "facts": {"ai_product": True, "pays_inference": True, "open_models": True}, "account": None, "notes": []}
        wf.FNS["score"] = lambda run: {"fit": 90, "intent": 40, "product": 0, "priority": 70, "hand_raise": False, "fit_from": "test"}
        run = wf.start(dict(LEAD, id="p:unv"))
        self.assertNotIn(run["steps"]["route"]["output"]["lane"], wf.SALES)


    def test_crm_write_has_a_stable_idempotency_key(self):
        wf.FNS["research"] = lambda run: RESEARCH
        wf.FNS["verify"] = lambda run: {"identity": "verified", "facts": {}, "account": None, "notes": []}
        wf.FNS["score"] = lambda run: {"fit": 90, "intent": 40, "product": 0, "priority": 70, "hand_raise": False, "fit_from": "test"}
        wf.FNS["route"] = lambda run: {"route": "nurture", "lane": "nurture"}
        run = wf.start(dict(LEAD, id="p:idem"))
        self.assertEqual(run["steps"]["crm"]["output"]["idempotency_key"], f"{run['id']}:crm")

    def test_run_on_old_rules_is_stale_and_rerun_redecides_without_research(self):
        wf.FNS["research"] = lambda run: RESEARCH
        wf.FNS["verify"] = lambda run: {"identity": "verified", "facts": {}, "account": None, "notes": []}
        wf.FNS["score"] = lambda run: {"fit": 90, "intent": 40, "product": 0, "priority": 70, "hand_raise": False, "fit_from": "test"}
        wf.FNS["route"] = lambda run: {"route": "nurture", "lane": "nurture"}
        run = wf.start(dict(LEAD, id="p:ver"))
        run["version"] = "old"; wf.save_run(run)
        self.assertFalse(wf.index()["p:ver"]["current"])
        wf.FNS["research"] = lambda run: self.fail("rerun must reuse the saved research")
        wf.FNS["route"] = lambda run: {"route": "self_serve", "lane": "self_serve"}
        run = wf.rerun(wf.load_run(run["id"]))
        self.assertEqual(run["version"], wf.VERSION)
        self.assertEqual(run["steps"]["route"]["output"]["lane"], "self_serve")
        self.assertTrue(wf.index()["p:ver"]["current"])


class Gate(unittest.TestCase):
    def acct(self, by_agent):
        return {"domain": "gate.example", "fit": 0, "inputs": {
            "ai_product": {"state": "yes", "by": "agent" if "ai_product" in by_agent else "code"},
            "pays_inference": {"state": "yes", "by": "code"}, "open_models": {"state": "yes", "by": "code"},
            "scale": {"state": "yes", "by": "agent" if "scale" in by_agent else "code"}}}

    def ft(self):
        return {"ai_product": True, "workload_band": 3, "pays_inference": True, "open_models": True, "scale_band": 1}

    def test_decisive_agent_fact_waits(self):
        route.APPROVALS.clear(); route.APPROVALS["_"] = {}
        a, ft = self.acct({"ai_product"}), self.ft()
        a["fit"] = route.fit_of(ft)
        route.gate(a, ft, ai_pre=False)
        self.assertEqual(a["inputs"]["ai_product"]["state"], "pending")
        self.assertLess(a["fit"], route.S["fit_cut"])

    def test_approved_fact_counts(self):
        route.APPROVALS.clear(); route.APPROVALS["gate.example|ai_product"] = {"status": "approved", "by": "x", "at": "2026-11-10"}
        a, ft = self.acct({"ai_product"}), self.ft()
        a["fit"] = route.fit_of(ft)
        route.gate(a, ft, ai_pre=False)
        self.assertEqual(a["inputs"]["ai_product"]["state"], "yes")
        self.assertGreaterEqual(a["fit"], route.S["fit_cut"])

    def test_non_decisive_agent_fact_needs_no_approval(self):
        route.APPROVALS.clear(); route.APPROVALS["_"] = {}
        ft = dict(self.ft(), scale_band=3)  # clears the cut on code facts alone
        a = self.acct({"scale"}) | {}
        a["inputs"]["scale"]["by"] = "code"
        a["inputs"]["open_models"]["by"] = "agent"
        a["fit"] = route.fit_of(ft)
        route.gate(a, ft, ai_pre=False)
        self.assertEqual(a["inputs"]["open_models"]["state"], "yes")


class Recheck(unittest.TestCase):
    def test_due(self):
        import recheck
        from datetime import date
        self.assertTrue(recheck.due(None, date(2026, 11, 10)))
        self.assertTrue(recheck.due({"next": "2026-11-10"}, date(2026, 11, 10)))
        self.assertFalse(recheck.due({"next": "2026-12-10"}, date(2026, 11, 10)))


if __name__ == "__main__":
    unittest.main(verbosity=1)

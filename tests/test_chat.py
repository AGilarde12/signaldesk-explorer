"""Ask SignalDesk: the code checks that decide whether a chat reply can be shown, and the tools it calls."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import chat


class Tools(unittest.TestCase):
    def test_search_matches_the_page_ranking(self):
        top = chat.search_leads(limit=3)["leads"]
        rows = sorted([r for r in chat.data()["rows"] if chat.visible(r) and not r.get("not_buyer")], key=lambda r: -r["score"])
        self.assertEqual([x["id"] for x in top], [r["id"] for r in rows[:3]])

    def test_customers_never_come_back_as_leads(self):
        ids = {x["id"] for x in chat.search_leads(limit=10, text="")["leads"]}
        self.assertFalse(any(not chat.visible(r) for r in chat.data()["rows"] if r["id"] in ids))

    def test_get_lead_prefers_the_account(self):
        r = chat.get_lead("mira.tg")
        self.assertTrue(r["found"])
        self.assertEqual(r["kind"], "account")

    def test_unknown_tools_are_dropped(self):
        res = chat.run_tools([{"tool": "search_leads", "args": {"limit": 2, "nonsense": 1}}])
        self.assertIn("error", res[0]["result"])  # bad arguments are reported, not executed loosely


    def test_get_lead_carries_the_comparisons_the_reply_may_state(self):
        r = chat.get_lead("cline.bot")
        for k in ("rank", "of", "neighbors", "top5", "upside", "score_from", "sales_cut_is_on"):
            self.assertIn(k, r)
        self.assertEqual(r["neighbors"]["above"]["points_ahead"], r["neighbors"]["above"]["score"] - r["score"])

    def test_visuals_only_show_tool_numbers(self):
        res = chat.run_tools([{"tool": "get_lead", "args": {"query": "mira.tg"}}, {"tool": "get_lead", "args": {"query": "cline.bot"}},
                              {"tool": "search_leads", "args": {"awaiting_approval": True}}])
        blob = str(res)
        V = chat.visuals(res)
        self.assertTrue({"cut", "compare", "scatter", "table", "ledger"} <= {v["type"] for v in V.values()})
        for v in V.values():
            for it in v.get("items") or v.get("segments") or []:
                if "value" in it:  # event rows carry dates and points, checked by the same blob below
                    self.assertIn(str(it["value"]), blob)
            for row in v.get("rows") or []:
                for cell in row["cells"][1:4]:
                    self.assertIn(str(cell), blob)

    def test_approval_what_if_is_computed_not_guessed(self):
        r = next(x for x in chat.ranked() if chat.pending(x))
        w = chat.if_approved(r)
        self.assertEqual(w["fit_if_approved"], min(100, r["fit"] + sum(p["would_add"] for p in chat.pending(r))))
        self.assertEqual(w["clears_cut_if_approved"], w["fit_if_approved"] >= 80)

    def test_buttons_are_validated(self):
        res = chat.run_tools([{"tool": "search_leads", "args": {"limit": 2}}])
        ok = chat.actions_ok([{"type": "open", "arg": "mira.tg"}, {"type": "open", "arg": "nope.example"},
                              {"type": "show", "arg": "0"}, {"type": "score", "arg": "javascript:alert(1)"}], res)
        self.assertEqual([a["type"] for a in ok], ["open", "show"])

    def test_show_on_page_maps_to_real_filters(self):
        v = chat.show_on_page(region="EMEA", has_contact=True)["view"]
        self.assertEqual((v["rg"], v["contact"]), ("EMEA", True))

    def test_fallback_states_only_tool_facts(self):
        res = chat.run_tools([{"tool": "get_lead", "args": {"query": "mira.tg"}}])
        self.assertEqual(chat.check(chat.fallback(res), res), [])


    def test_a_not_buyer_is_explained_not_ranked(self):
        r = chat.get_lead("fal.ai")
        self.assertTrue(r["not_a_buyer"])
        self.assertIsNone(r.get("rank"))

    def test_one_failing_tool_never_takes_down_the_reply(self):
        chat.TOOLS["boom"] = lambda **k: 1 / 0
        try:
            res = chat.run_tools([{"tool": "boom", "args": {}}, {"tool": "get_lead", "args": {"query": "mira.tg"}}])
        finally:
            chat.TOOLS.pop("boom")
        self.assertIn("error", res[0]["result"])
        self.assertTrue(res[1]["result"]["found"])

    def test_fit_room_adds_up_to_the_ceiling(self):
        for q in ("fish.audio", "cline.bot", "perplexity.ai"):
            r = chat.get_lead(q)
            self.assertEqual(r["fit"] + sum(x["could_add"] for x in r["upside"]["room"]), r["upside"]["fit_ceiling"] or r["fit"], q)


class Check(unittest.TestCase):
    def setUp(self):
        self.res = [{"tool": "get_lead", "args": {}, "result": chat.get_lead("mira.tg")}]
        self.r = self.res[0]["result"]

    def test_a_grounded_reply_passes(self):
        ok = f"[{self.r['name']}](#{self.r['id']}) scores {self.r['score']} with Fit {self.r['fit']}."
        self.assertEqual(chat.check(ok, self.res), [])

    def test_a_number_not_in_the_results_fails(self):
        self.assertTrue(chat.check(f"[{self.r['name']}](#{self.r['id']}) scores 97.", self.res))

    def test_a_made_up_lead_link_fails(self):
        self.assertTrue(chat.check("[Acme](#acme.example) is a great fit.", self.res))

    def test_field_names_fail(self):
        self.assertTrue(chat.check("None clear the cut (over_sales_cut 0).", self.res))

    def test_money_fails(self):
        self.assertTrue(chat.check("They raised $40M last year.", self.res))


if __name__ == "__main__":
    unittest.main(verbosity=1)

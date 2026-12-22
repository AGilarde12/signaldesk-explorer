"""Scoring review agent: marketing owns the scoring config; this agent is its weekly reviewer.

It reads every account where the routing rule and the research agent disagree, finds the pattern, and proposes a
change to config/scoring.json, in the config's own terms so the site can simulate it before anyone approves.
The agent never edits the config. Marketing clicks Approve; GTM Eng merges the diff.

Proposals are one of:
  set      {"path": "fit.open_models.points" | "fit_cut" | "white_glove_intent" | "nurture_fit" | "nurture_intent" |
            "signals.<id>.weight" | "half", "to": number}       -> simulated live on the Scoring page
  feature  {"name", "rule", "data"}                              -> a new input; needs data or a person to build it
Output: data/raw/rules_review.json
"""
import hashlib
import json

import llm
from common import RAW, SITE, load, save

V = "rules_review_v2"
RV = {"white_glove_pre": "pursue", "sales_now": "pursue", "activate": "pursue", "whale_watch": "pursue", "expansion": "pursue",
      "partner": "partner", "nurture": "nurture", "self_serve": "skip"}

ASK = """You review Fireworks AI's lead-scoring rules for the marketing team. Rules route accounts; a research agent reads
each account and gives its own verdict. Below are the accounts where they disagree, then the current config.

Disagreements:
{dis}

Current config (tunable values):
{cfg}

Routes: Fit >= fit_cut and not signed up -> white_glove_pre if intent >= white_glove_intent else nurture.
Fit >= nurture_fit or intent >= nurture_intent -> nurture. Else self_serve. Partner flag -> partner.

Identify up to four supported patterns; return fewer if the evidence doesn't support more. A disagreement may come from
missing evidence: don't force a winner. Treat the research agent's verdict as a claim to review, not as evidence. Name the
supplied fact that supports each recommendation. If evidence is insufficient, propose no change and name what's missing.
A new input is not a weight change: say so. Keep pattern at most 14 words, why at most 35, risk at most 25. Return ONE JSON object:
{{"patterns": [{{"pattern": "one plain sentence", "accounts": ["Name", ...],
   "recommend": "change_rule" | "keep_rule" | "need_evidence", "why": "one sentence: who is right and the deciding fact",
   "proposal": {{"kind": "set", "path": "...", "to": number}} | {{"kind": "feature", "name": "...", "rule": "one line", "data": "where the input comes from"}} | null,
   "risk": "one line: what this could break"}}]}}
Prefer a new feature when no single weight fixes it without moving unrelated accounts. If the rule is right, say so and
propose nothing. No dollar figures."""


def run():
    d = load(SITE / "data.json")
    S = d["scoring"]
    dis = [a for a in d["accounts"] if a.get("brief") and RV.get(a["route"]) and a["brief"]["verdict"] != RV[a["route"]]]
    rows = [f"- {a['name']} ({a.get('domain')}): rule says {RV[a['route']]} (route {a['route']}, fit {a['fit']}, intent {a['intent']}, "
            f"product {a['product']}; fit evidence: {'; '.join((a.get('fit_evidence') or {}).values())}). "
            f"Agent says {a['brief']['verdict']}: {a['brief'].get('reason', '')[:300]}" for a in dis]
    cfg = {"fit": {k: v["points"] for k, v in S["fit"].items() if isinstance(v, dict) and "points" in v},
           "fit_cut": S["fit_cut"], "white_glove_intent": S["white_glove_intent"], "nurture_fit": S["nurture_fit"],
           "nurture_intent": S["nurture_intent"], "half": S["intent"]["half_life_days"],
           "signals": {k: v["weight"] for k, v in d["signal_defs"].items()}}
    p = ASK.format(dis="\n".join(rows), cfg=json.dumps(cfg))
    r = llm.ask(f"{V}_{hashlib.sha1(p.encode()).hexdigest()[:12]}", p, tools=(), timeout=300)
    out = {"n_disagreements": len(dis), "patterns": (r or {}).get("patterns", []), "config_version": S["_version"]}
    save(RAW / "rules_review.json", out)
    print(f"[rules_review] {len(dis)} disagreements -> {len(out['patterns'])} patterns")
    return out


if __name__ == "__main__":
    run()

# SignalDesk

> © 2026 Alec Gilarde. All rights reserved. Public for viewing; not licensed for use, copying or distribution.

An exploration of which companies run open-source AI models in production, and how you'd target them. SignalDesk gathers
public data on companies and the people who run their AI, scores how well each fits, finds a reason to reach out now, and
routes it to the right team. It uses Fireworks AI, an inference provider, as the example seller. Every fact on the page is
checked by code before it's shown.

![Ranked lead list](docs/list.png)

| Evidence panel | Chat agent |
|---|---|
| ![Lead panel](docs/panel.png) | ![Chat agent](docs/chat.png) |

## Architecture

```mermaid
flowchart LR
    subgraph S["1 · Collect"]
        direction TB
        OR["OpenRouter rankings<br/>token volume, model mix"]
        GH["GitHub<br/>provider code, serving issues"]
        WEB["Company sites, job boards,<br/>Hugging Face, HN, talks"]
    end

    subgraph A["2 · Research"]
        direction TB
        AG["Sonnet agents<br/>workload, scale, contacts"]
        V{"Code verification<br/>quote on fetched page?<br/>money? live link?"}
        H["Human approval<br/>for facts that cross the cut"]
        AG --> V
        V -- "decides the cut" --> H
    end

    subgraph R["3 · Score and route"]
        direction TB
        SC["Fit · Intent · Product<br/>config/scoring.json"]
        RT["Route<br/>SDR · partners · nurture ·<br/>self-serve · account team"]
        SC --> RT
    end

    subgraph O["4 · Use"]
        direction TB
        UI["Lead list + evidence panel"]
        CH["Chat agent"]
        LS["Live scorer<br/>any domain"]
        CSV["HubSpot CSV"]
    end

    S --> A
    S --> R
    V -- "verified" --> R
    H -- "approved" --> R
    R --> O
```

**Rules the pipeline enforces**

- **Agents propose and code decides.** An agent's claim counts only if its verbatim quote is on a page that code fetches
  itself. A fact that would move a lead over the sales cut also waits for a person to approve it.
- **Numbers come from scrapers,** never from a model.
- **No prospect money is shown:** funding, revenue and valuation are cut from every visible field and link.
- **Fireworks staff and current customers are never leads.** Competitors, model labs and gateways are labelled and
  sink below the pipeline.
- **Every visible link is fetched before publishing.** Dead links are swapped for a fallback or dropped.
- **The build refuses to ship** if any score doesn't re-derive from its parts.

## Scoring

```
score = (0.5 × Fit + 0.3 × Intent + 0.2 × Product) / 0.8      while Product is unmeasured
```

| Part | What it measures | Source |
|---|---|---|
| **Fit** (0–100) | Runs a workload Fireworks wins · pays for inference · runs open models · scale | Sites, OpenRouter, provider customer stories, production case studies, engineering blogs and the Evidently ML system design database, verified agent findings |
| **Intent** | Dated events: a model switch, a usage surge, an AI-infra hire, a launch. Halves every 30 days | OpenRouter series, job boards, HF, blogs |
| **Product** | Fireworks usage events | Public proxies until first-party events are wired |

The sales cut is **Fit ≥ 80**. Weights, cut-offs and routes live in `config/scoring.json`.

**Who to contact first** depends on company size, following who Fireworks' own customer stories quote (`docs/entry_playbook.json`): the founder at 20 people or fewer; above that, the engineer who owns inference, with the CTO or Head of AI as the signer. Warmest of all is the engineer who committed Fireworks code in the company's own repo; a later commit that moved the work to another provider is shown as a win-back. Below that, people are found from public work, not titles: engineers whose own commits in the company's repos touch model and provider code (`src_code_owners.py`), and, at companies over 200 people, authors whose papers on LLM serving or fine-tuning carry the company's name as their affiliation (`src_papers.py`, OpenAlex). Every one is checked for their current job before it shows; a person found by more than one source ranks first.

## Chat agent

The chat answers questions in plain English, for example *"Why now for Mira?"*, *"Compare Cline and Letta"* or *"Is the
#1 spot robust to the weights?"*. Each answer combines text, charts and action buttons.

```mermaid
flowchart LR
    Q["Question"] --> P["Plan<br/>code fast path or Sonnet"]
    P --> T["Tools in parallel<br/>search · lead · stats · score · filter"]
    T --> VZ["Charts built by code<br/>from tool results"]
    T --> W["Sonnet writes the answer"]
    VZ --> W
    W --> C{"Checks<br/>numbers in results? leads real?<br/>no money? reviewer agent"}
    C -- pass --> OUT["Answer + charts + buttons"]
    C -- "fail (≤ 2 corrections)" --> W
    C -- "still failing" --> FB["Code states the facts"]
```

- **Code computes the analysis** the agent is allowed to state: rank under other weightings, model-mix shifts, distance to
  the cut, and what approving a pending fact would change.
- **Charts are drawn from tool results only:** daily tokens by model, Fit vs Intent across all leads, workload cohort,
  weight sensitivity.
- **Eval:** `pipeline/eval_chat.py` runs 27 end-to-end cases. Code grades links, numbers, views and money; a separate
  judge grades accuracy, insight and charts. Last run: 26/27 passed, median 16 s.

## Live scorer

`POST /api/score {"domain": "..."}` runs one durable workflow:

```
lookup → site → OpenRouter → [workload ∥ enrichment ∥ scale agents] → score → route
```

Each step is saved as it finishes, so a failure resumes at that step. Runs are idempotent and versioned: changing the
scoring code or config marks earlier runs stale. The page streams step status as the run progresses. The design follows
Vercel's lead-agent pattern, with code verification in place of trusting the agent.

## Quick start

Requirements: Python 3.9+ (standard library only), Node 18+ for the page test. The agents also need the
[Claude Code](https://docs.anthropic.com/en/docs/claude-code) CLI, logged in.

```bash
make serve     # page on http://localhost:8000 from the shipped data
make api       # chat agent + live scorer on :8787 (proxy /api/ to it)
make test      # unit tests + page logic
make eval      # chat eval (calls the agent)
make refresh   # full rebuild from public sources (long; writes data/)
```

## Repository layout

```
pipeline/
  src_*.py          one module per source or agent (OpenRouter, GitHub, sites, jobs, workload, scale, contacts…)
  route.py          Fit, Intent, Product and routing
  build_scores.py   re-derives every score, cleans visible text, writes the two files the page serves
  chat.py           chat agent: planner, tools, charts, checks
  live.py           HTTP API: chat and live scoring
  workflow.py       durable per-lead workflow
  approve.py        human approval for facts that cross the cut
  linkcheck.py      fetches every visible link
  eval_chat.py      chat eval
  run_all.py        the full pipeline in order
config/             scoring, plays, customers, reviewed non-buyers, approvals
site/               index.html (the whole UI) + scores_list.json, scores_detail.json
tests/              scoring, workflow, live API, chat checks, page logic
deploy/             nginx container and launchd job
docs/               screenshots
```

## Limits

- Product usage is unmeasured (there's no first-party data), so the score is normalized over Fit and Intent.
- OpenRouter shows the apps that send traffic, not who pays the bill. Payer status counts only with separate evidence.
- The CRM records in the HubSpot/Salesforce reconciliation demo (`src_reconcile.py`) are synthetic.
- Raw scrape caches and the agent cache aren't committed; `make refresh` rebuilds them.

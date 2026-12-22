"""One command for the whole desk.

  python3 pipeline/run_all.py            # refresh every source (caches respected), merge, score, write site/
  python3 pipeline/run_all.py --rescore  # only re-merge + re-score from cached raw data (edit config/plays.json, then this)

Sources: OpenRouter apps · GitHub (code search, serving issues, Fireworks stars, integration authors) · HN operators ·
competitor customer stories · production case studies and engineering blogs · Federal Register + bills sweep · researched people for top spenders ·
customer stories (ICP) · Reddit/HN/Bluesky · account websites (sitemap, pricing, security, llms.txt) · Fireworks model
catalog · careers boards · agent-written account briefs.
"""
import sys
import time

import plays
import route


def main(argv):
    t0 = time.time()
    if "--rescore" not in argv:
        import src_competitors
        import src_github
        import src_hn_people
        import src_legislation
        import src_openrouter
        import src_people_research
        src_openrouter.run()
        import src_openrouter_add
        src_openrouter_add.run()  # apps listed only on OpenRouter's category pages
        src_github.run()
        src_github.code_authors()
        src_hn_people.run()
        src_competitors.run()
        import src_zenml, src_engblogs
        src_zenml.run()         # production case studies (ZenML LLMOps Database) quoting an open model
        src_engblogs.run()      # company engineering blogs quoting an open model
        import src_writeups, src_hn_hiring
        src_writeups.run()      # Databricks / Anyscale customer stories, vLLM and LMSYS blogs
        import src_evidently
        src_evidently.run()     # Evidently AI's ML/LLM system design database (company posts)
        src_hn_hiring.run()     # HN 'Who is hiring' posts asking for open-model serving
        src_legislation.run()
        import src_icp
        import src_social
        import src_fwcatalog
        import src_site
        src_icp.run()
        src_social.run()
        src_fwcatalog.run()
        plays.main()
        src_people_research.run()
    plays.main()
    route.main()
    if "--rescore" not in argv:
        import src_brief
        import src_site
        import src_jobs
        src_site.run()          # needs account domains from the first pass
        src_jobs.run()
        route.main()
        src_brief.run()         # agent briefs for every routed account (top 40 with web research)
        import src_vendors
        import src_champions
        import src_ways
        import src_hf
        import src_domains
        src_domains.run()       # free-text company names -> a verified, live root domain (or quarantine)
        route.main()
        src_site.run()          # re-read sites for the newly resolved domains
        src_jobs.run()
        import src_jobtext, src_status, src_bundles, src_scale, src_or_trends
        src_jobtext.run()       # job descriptions name the stack: providers, serving engines, open models, fine-tuning
        src_status.run()        # own status page dependencies + incumbents' incident history
        src_bundles.run()       # inference API hosts in the account's frontend JavaScript
        src_scale.run()         # audience proxies (Tranco rank, App Store ratings) for the lowest scale band
        src_or_trends.run()     # 30-day OpenRouter series: surges, model switches, models dropped
        src_vendors.run()       # AI vendors named on each account's own subprocessor / privacy / trust page
        import src_cloud
        src_cloud.run()          # where the product runs: AWS Marketplace / Microsoft Foundry procurement route
        import src_gtm
        src_gtm.run()            # how each account sells: motion, metered AI pricing, compliance, community
        import src_history
        src_history.run()        # 12 months of dated history for the panel timeline (never scored)
        import src_stage
        src_stage.run()          # AI Engineer + Sched conference talks: speakers as contacts, what they said (never scored)
        import src_offers
        src_offers.run()         # the models its own docs let users pick (never scored)
        import src_authors
        src_authors.run()        # who wrote its AI engineering posts, name checked on the post
        src_hf.run()            # verified Hugging Face orgs that publish open-model fine-tunes
        src_champions.run()     # where the champions in Fireworks' case studies work now
        route.main()
        src_ways.run(45, which="top")   # Pathfinder: buying center + public path in, for the top accounts
        src_ways.run(35, which="sdr")   # ... and for the high-fit accounts with nobody named
        route.main()
        import src_verify
        src_verify.run()        # nothing reaches a rep unverified: confirm current role + artifact, or drop the path
        route.main()
        import src_drafts
        src_drafts.run()        # drafts LAST: addressed to the top-ranked person, using only checked facts
        route.main()
        import src_inbound
        import src_reconcile
        import src_rules_review
        src_inbound.run(60)     # triage agent: who each engager is; code scores and routes them
        src_reconcile.run()     # HubSpot <-> Salesforce breaks: agent says what's true, code decides what's applied
        src_rules_review.run()  # weekly scoring review: rule-vs-agent disagreements -> proposed config changes
        route.main()
    if "--rescore" not in argv:
        import src_yc, src_firmo, src_events, src_series, src_workload_fit, src_enrich, src_contacts_fill
        src_yc.run()            # YC directory: batch, industry, team size
        src_firmo.run()         # region and headcount band
        src_events.run()        # dated Intent events: HF uploads, AI blog posts, new AI roles, launches
        src_series.run()        # panel time series: web rank, HN attention, hiring, commits (never scored)
        src_workload_fit.run()  # agent: main production workload, kept only if its quote is on the page
        src_enrich.run()        # agent: unknown Fit inputs for accounts whose ceiling clears the cut
        src_scale.run()         # agent: published usage figures, code-checked into scale bands
        src_contacts_fill.run() # agent: a named, sourced contact where none was found
        import src_entry, src_fw_commits
        src_entry.run()         # agent: the hands-on inference owner to call first, by company stage
        src_fw_commits.run()    # who committed Fireworks code in the account's repos, and any later switch away
        import src_code_owners, src_papers
        src_code_owners.run()   # engineers whose own commits touch model/provider code
        src_papers.run()        # in-house model team by paper affiliation (200+ people)
        route.main()
    import build_desk
    build_desk.main()           # per-account detail: people, signals, drafts
    import build_scores
    build_scores.main()         # site/scores_list.json + scores_detail.json: what the page serves
    if "--rescore" not in argv:
        import linkcheck
        linkcheck.run()         # every visible link fetched; dead ones swapped or dropped
        build_scores.main()
    print(f"[done] {time.time() - t0:.0f}s → site/scores_list.json + site/scores_detail.json")


if __name__ == "__main__":
    main(sys.argv[1:])

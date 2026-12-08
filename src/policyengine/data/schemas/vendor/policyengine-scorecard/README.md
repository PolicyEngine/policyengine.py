# Vendored policyengine-scorecard schemas

Copied unchanged from PolicyEngine/policyengine-scorecard, `main` at commit
`71cad306f37f7f9bfb4b58497ff9ddd78b396e00` (the merge of scorecard#183, which
added `diff.base_events` and the corpus grid lists;
`docs/uk_replay/schemas/`). `qualification_request.v1.json` is the schema
of the replay request each release sends the scorecard:
`scripts/release_consumers.py` checks every request against it before
printing it. The receipt and status schemas were removed with the UK
qualification pipeline, which read them. Refresh by copying from a newer
scorecard commit and updating the commit above; never edit it by hand.

# UK replay interface golden fixtures

Vendored unchanged from PolicyEngine/policyengine-scorecard at commit
`dc040de` (`tests/fixtures/uk_replay/`), the W6 side of the pre-promotion
replay interface. The scorecard computes digests with `rfc8785==0.1.4`;
`tests/test_canonical_json.py` checks that
`policyengine.provenance.canonical` produces the same bytes and digests.

`tests/test_release_consumers.py` also reads the request's
`expected_release_bundle`.

Refresh by copying the files from a newer scorecard commit and updating the
commit above; never edit them by hand.

The real replay requests and receipts once kept here (`receipt_6.4.1_attempt1/`
and `receipt_6.5.0/`) were removed with the UK qualification pipeline, whose
tests were the only ones that read them.

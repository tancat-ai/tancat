# Parity run fixture (t-1973)

One recorded run in the product's run layout:

```
runs/20261216-133759-generate/
  run.json      run id, wall time, outcome counts (assembled for the fixture)
  package/      package_manifest.json, test file matching the sidecars, and the
                canonical package companions (conftest.py, scrape_manifest.json,
                coverage_summary.json, verification_strength.json) as stubs
  evidence/     sidecars and screenshots copied unchanged from the t-1951
                recorded run evidence set (fixtures/evidence_visuals_fresh_run)
```

The four evidence sidecars and their screenshots are recorded run evidence (a
pass, a skip, and two failures). `run.json`, the manifest and the test function
stubs exist so `PipelineReportService`, the evidence index and every export can
render the run offline; the catalogue of facts comes only from the sidecars.

Used by `scripts/parity_check.py` (facts set S across every format, surface
table vs actual artefacts, CI default no-fix check). The live leg
(`scripts/parity_gate.py --live`) records its own rows under
`fixtures/parity/gates/<UTC-date>-live.json`.

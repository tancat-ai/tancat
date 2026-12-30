# Staging UAT leg: opencode-go / deepseek-v4.1-flash

Configuration record for the staging UAT route (`.github/workflows/staging-uat.yml`).
This is **not a measured leg yet**: `baseline.json` is marked `pending`, and no paid
model call was made when the route was added on 2026-12-24. The OIDC exchange and
`.access_token` / Go-endpoint compatibility are also unverified live until the first
workflow dispatch.

| Field | Value |
|---|---|
| Provider | `opencode-go` |
| Model | `deepseek-v4.1-flash` (pinned in `STAGING_UAT_MODEL`) |
| Endpoint | `https://opencode.ai/inference/go/openai/v1` |
| Authentication | GitHub OIDC token exchange; repository secret `OPENCODE_CLIENT_ID` (OpenCode Console service-account OIDC setup, `API > Service accounts > Tancat CI`); masked short-lived `OPENCODE_GO_API_KEY` exported for the run (never printed) |
| Eval | `scripts/eval/eval_harness.py run --mode e2e --repeats 1` via `scripts/eval/staging_uat.py` |
| Trigger run | `mode=smoke`, story `eval-007` only |
| Weekly / release-candidate | `mode=full`, all 9 stories in `scripts/eval/dataset` |
| Dataset | `9:f618e7b1155f`, 114 placeholders, public mock/eval sites only |
| Wall cap | 600 s smoke / 2700 s full (script), 45 min step timeout, 60 min job timeout |
| Current baseline | `fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json` (`pending`) |

## Recording the first baseline

1. Dispatch **Staging UAT** with `mode=full` after repository secret
   `OPENCODE_CLIENT_ID` is set and the OpenCode Console service-account OIDC setup is
   in place.
2. Read the run report and evidence artifact. A healthy full run ends as
   `BASELINE PENDING` (or a drift status once a baseline exists).
3. Record it deliberately and commit the result:

```bash
python scripts/eval/staging_uat.py record-baseline \
  --run-dir <downloaded evidence directory> \
  --out fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json \
  --mode full
```

The recorded fixture stores model, endpoint, commit, dataset key, overall metrics and
per-story metrics. A score-only change on the same code and model name is reported as
`POSSIBLE MODEL UPDATE` (exit 0), never as a failed build. A crash, missed condition,
test-error increase or false-positive jump is `BROKEN` (exit 2); a model, endpoint or
dataset change is `NOT COMPARABLE` (exit 6).

Full instructions, drift rules and the same-code pre/post comparison command are in
`docs/eval.md`.

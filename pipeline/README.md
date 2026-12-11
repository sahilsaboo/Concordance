# Concordance pipeline

Python 3.12 (uv). `uv run pytest` runs the tests.

| Module | Does |
|---|---|
| `studies.py` | Study list (`data/glp1_studies_draft.json` + CSV): build, sync review edits, audit shared trials, `add` new studies as pending |
| `score.py` | Rules-based scorer: rubric v0.1 as code. `score_inputs` (facts) in, bias and quality scores with a rule-by-rule rationale out |
| `discover.py` | Weekly PubMed search for studies not yet in the list |
| `build_matrix.py` | Builds `data/claim_matrix.json` for the web app from approved studies and claims |

## Scoring new studies

Scores come from rules, not from an LLM's judgment. An LLM (or a person) records facts about a paper in `score_inputs`:
who funded it, what the funder controlled, author conflicts, design, size, duration, comparator, RoB 2 domains and imprecision.
`score.py` turns those facts into scores. The same facts always give the same score, and drug names are never inputs.

```bash
uv run python -m concordance_pipeline.score calibrate   # rules vs the 99 reviewed scores
```

Calibration (rules-0.1, in-sample) against the 99 reviewed studies:
- Bias: 99% within 0.05
- Quality: 83% within 0.05 and 97% within 0.10

These numbers are in-sample: the rules were tuned on the same studies, so expect new studies to fit somewhat worse.
Calibration reads facts back out of the old free-text fields, because those studies predate `score_inputs`.
A test fails if a rule change drops agreement below 95%.

## Weekly search

A scheduled cloud agent follows [AGENT_WEEKLY.md](AGENT_WEEKLY.md):
1. `discover search` lists new PubMed records.
2. The agent triages them and fills `score_inputs`.
3. `studies add` scores the new studies and appends them as `pending`.
4. The agent opens a PR.

Every triage decision goes to `data/discovery_log.json`, so no paper is looked at twice.
New studies reach the claim matrix only after someone approves them in the Evidence Review page.

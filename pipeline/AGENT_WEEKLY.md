# Weekly study search: agent instructions

You are the weekly evidence agent for Concordance. Find GLP-1 studies published since the last run, decide which are in scope, record the facts the scorer needs, and open a pull request that adds them to the study list as **pending**. A person reviews every study before it can affect rankings. You never approve a study, and you never edit `data/claim_matrix.json`, `data/claims_draft.json` or any existing study.

Scores come from `concordance_pipeline/score.py`, not from you. Your job is to record **facts** in `score_inputs`. If you did not read something, write `"unknown"` or `null`. Never guess. An unknown lowers the score and flags the study for the reviewer, and that is the intended behavior.

## 1. Set up and search

```bash
cd pipeline
command -v uv || pip install uv
uv sync
uv run python -m concordance_pipeline.discover search --out /tmp/candidates.json
```

This lists PubMed records added since the last search, minus anything already in the study list or triaged in an earlier week. Each candidate has its title, abstract, journal, DOI and publication types. It also has `grants` (funders PubMed lists) and `coi_statement` (the authors' conflict statement), when PubMed has them.

## 2. Triage each candidate

Aim for the few studies that could change how an option compares, not everything that mentions a drug. A typical week adds 0 to 5 studies. A candidate is **in scope** only if all of these hold:
- Humans (adults, or adolescents if the study is about obesity treatment)
- It reports results for at least one option: semaglutide (injection or oral), tirzepatide, liraglutide or orforglipron. A class-wide GLP-1 analysis counts only if it reports results for one of these separately.
- It reports at least one questionnaire dimension:
  - `weight_loss`: body-weight change
  - `gi_tolerability`: nausea, vomiting, diarrhea or other stomach side effects
  - `serious_ae_risk`: serious adverse events, pancreatitis, gallbladder disease, stopping for side effects, eye (NAION), suicidality, fractures and similar harms
  - `cardiovascular`: MACE or other heart and stroke events
- Its design is one of the `design` values in section 3: a trial, meta-analysis, cohort, target-trial emulation, case-control, pharmacovigilance study, HTA or regulatory review.
- One of the four dimensions is a **main** outcome (primary or key secondary), not a side finding.
- The population is the general population the site serves: adults with overweight, obesity or type 2 diabetes, or adolescents with obesity. A population with high cardiovascular risk counts for `cardiovascular`.
- It is big enough to matter:
  - Randomized trials: at least 100 participants.
  - Observational studies and target-trial emulations: at least 1,000 people on the option drug.
  - Pharmacovigilance: only if it reports a safety signal for a serious harm.

**Out of scope:** narrative reviews, scoping reviews, bibliometric analyses, pharmacology or mechanism papers, case reports, protocols, cost and budget-impact models, surveys of clinicians, conference abstracts, and studies whose only outcomes fall outside the four dimensions (for example HbA1c alone, alcohol use, kidney function alone, body composition, ear or other single-organ findings, eating behavior). Also out: drugs not on the option list (dulaglutide, exenatide, CagriSema, retatrutide), except as a comparator. Also out: special populations, such as people with HIV, people fasting for Ramadan, surgical or trauma patients, and single-clinic service evaluations.

When unsure, **skip** it, and give the reason in `skipped`. The email lists every skip, so the reviewer can pull one back in.

## 3. Fill in each in-scope study

Read the abstract and the candidate's `grants` and `coi_statement`. For every added study, you **must** then try for the full text's funding, funder-role and conflict sections:
1. Europe PMC: `https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=EXT_ID:<pmid>&resultType=core&format=json`. This gives `pmcid`, `isOpenAccess`, and often `grantsList`.
2. If there is a PMCID, fetch `https://www.ebi.ac.uk/europepmc/webservices/rest/<PMCID>/fullTextXML` and read the funding, role-of-funder and competing-interests sections.
3. Otherwise, try the journal page from the DOI.

Record what you found, and in `notes` say which source each came from (PubMed record, Europe PMC full text, journal page) or that none could be opened. Only record what you actually read.

Study record fields (the same shape as `data/glp1_studies_draft.json`):

| Field | What to write |
|---|---|
| `pmid`, `doi`, `title`, `url`, `first_author`, `journal`, `year` | From the candidate |
| `trial_name` | Registered trial acronym (e.g. `SURMOUNT-5`), else `null` |
| `group` | Manufacturer-run trials go to the drug's group: `semaglutide_injection`, `semaglutide_oral`, `tirzepatide`, or `other_agents` (liraglutide, orforglipron). Meta-analyses, observational studies and regulatory or HTA reviews go to `independent_realworld`. |
| `molecule`, `route`, `brands` | Drug studied. If several, the main one. List the others in `notes`. |
| `design`, `comparator` | `comparator` in the existing style: `placebo`, `active: <drug>`, `none`, or a short description |
| `indication_population`, `primary_outcome` | Short phrases |
| `key_result` | Numbers copied from the abstract (effect sizes, CIs, arms). Do not interpret. |
| `safety_notes` | Notable harms from the abstract, else `""` |
| `dimensions` | List of the four dimension names this study reports |
| `funder`, `funder_role`, `author_coi` | Plain text as read. Add `(not read)` when you could not access it. |
| `notes` | Anything the reviewer should know: why scope was borderline, what you could not open |
| `verified` | `true` (the citation came from PubMed) |
| `score_inputs` | See below |

`score_inputs` must use exactly these values. `score.py` rejects anything else.

| Key | Values | Meaning |
|---|---|---|
| `design` | `rct_double_blind`, `rct_open_label`, `cvot`, `post_hoc`, `meta_analysis`, `network_meta_analysis`, `observational_cohort`, `target_trial_emulation`, `case_control`, `pharmacovigilance`, `hta_report`, `regulatory_review` | `cvot` = cardiovascular outcomes trial. `post_hoc` = secondary or pooled analysis of an RCT. |
| `funder_type` | `manufacturer`, `manufacturer_and_public`, `independent`, `data_company`, `regulator_or_hta`, `not_stated`, `unknown` | `manufacturer` = Novo Nordisk, Lilly or another GLP-1 maker. The Novo Nordisk Foundation is a charity, so it counts as `independent`. `data_company` = an EHR or claims vendor such as Truveta. `not_stated` = you read the paper's funding section and it names no funder. `unknown` = you could not read it. A non-empty `grants` list counts as reading it. |
| `funder_control` | `full`, `shared`, `none`, `unknown` | `full` = funder designed, ran and analyzed it. `shared` = an academic steering committee had full data access, or the analysis was independent. `none` = the funder had no role. |
| `employee_coauthors` | `true`, `false`, `null` | Manufacturer employees among the authors |
| `author_coi` | `none`, `unrelated`, `manufacturer_ties`, `unknown` | `manufacturer_ties` = any author paid by a GLP-1 maker |
| `peer_reviewed` | `true`, `false` | `false` for preprints, press releases and abstract-only reports |
| `preregistered` | `true`, `false`, `null` | Registered trial or review protocol (NCT, PROSPERO, OSF) |
| `n` | number or `null` | Participants analyzed. For syntheses, total pooled. |
| `duration_weeks` | number or `null` | Treatment or follow-up length |
| `comparator_type` | `placebo`, `active`, `usual_care`, `none` | `active` = a named drug. Mixed "any other drug" groups count as `usual_care`. |
| `evidence_base` | `rcts`, `mixed`, `observational`, `null` | Syntheses only: what was pooled |
| `rob2` | object, or `null` if not randomized | Randomized designs need all five domains, each `low`, `some`, `high` or `unknown`: `randomization`, `deviations`, `missing_data`, `measurement`, `selective_reporting` (Cochrane RoB 2). Use `unknown` when the abstract and full text you read don't let you judge a domain. Never fill in a placeholder. |
| `imprecise` | `true`, `false` | Few events, a small exposed group or very wide confidence intervals (GRADE imprecision) |

## 4. Add them

Write `/tmp/batch.json`:

```json
{"added": [<study records>], "skipped": [{"pmid": "...", "title": "...", "reason": "narrative review"}]}
```

List **every** candidate under `added` or `skipped`, so none come back next week. Then run:

```bash
uv run python -m concordance_pipeline.studies add /tmp/batch.json
uv run pytest -q
```

If a record prints `NOT ADDED`, fix its fields and run `add` again with only that record. A fix means correcting a fact you got wrong, or using `unknown`. Never invent a value to get past validation. Do not hand-edit scores.

## 5. Open the pull request

- Branch: `weekly-studies/<YYYY-MM-DD>`. Commit `data/glp1_studies_draft.json`, `data/glp1_studies_draft.csv` and `data/discovery_log.json`.
- Commit message and PR description: plain text. **Do not add `Co-Authored-By` trailers or "Generated with" lines.**
- Open a PR even if nothing was added, so the search log moves forward.
- PR title: `Weekly study search <date>: N added, M skipped`
- PR body:
  1. A table of added studies: id, first author and year, design, n, bias, quality, unverified inputs, one-line key result.
  2. Shared-participant warnings printed by `add`.
  3. Borderline scope calls.
  4. Skipped studies grouped by reason, with counts.
  5. Anything you could not open.
  6. A final line: "After merging, push the new pending studies to the Evidence Review page so they appear in the review queue."

Do not merge the PR.

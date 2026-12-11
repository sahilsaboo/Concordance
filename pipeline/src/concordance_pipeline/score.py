"""Rules-based study scorer: rubric v0.1 written as code, calibrated against the 100 reviewed studies.

An LLM (or a person) reads a paper and fills in `score_inputs`: plain facts such as who funded it,
what the funder controlled, sample size and risk-of-bias judgments. This module turns those facts into
the two scores. Code, not the LLM, assigns the numbers, so the same inputs always give the same score
and every point can be traced to a named rule. Drug and brand names are never inputs.

    uv run python -m concordance_pipeline.score calibrate   # compare rules to the reviewed scores
"""

import json
import re
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parents[3] / "data"
DRAFT = DATA / "glp1_studies_draft.json"
SCORER_VERSION = "rules-0.1"

# Allowed values for each input. The weekly agent must use exactly these; anything else is rejected.
INPUT_ENUMS = {
    "design": {
        "rct_double_blind", "rct_open_label", "cvot", "post_hoc", "meta_analysis", "network_meta_analysis",
        "observational_cohort", "target_trial_emulation", "case_control", "pharmacovigilance",
        "hta_report", "regulatory_review",
    },
    # manufacturer: a GLP-1 maker paid for it. manufacturer_and_public: co-funded with a public body.
    # independent: public, academic or non-profit money. data_company: an EHR or claims vendor.
    # not_stated: the paper was read and names no funder. unknown: the funding section was not read.
    "funder_type": {"manufacturer", "manufacturer_and_public", "independent", "data_company", "regulator_or_hta",
                    "not_stated", "unknown"},
    # full: funder designed, ran and analyzed it. shared: academic steering committee with full data access
    # or independent analysis. none: funder had no role (or there is no outside funder).
    "funder_control": {"full", "shared", "none", "unknown"},
    # manufacturer_ties: authors paid by a GLP-1 maker. unrelated: ties only to other companies or topics.
    "author_coi": {"none", "unrelated", "manufacturer_ties", "unknown"},
    "comparator_type": {"placebo", "active", "usual_care", "none"},
    # What a synthesis pooled. null for primary studies.
    "evidence_base": {"rcts", "mixed", "observational", None},
}
RANDOMIZED = {"rct_double_blind", "rct_open_label", "cvot", "post_hoc"}
SYNTHESES = {"meta_analysis", "network_meta_analysis"}
ROB_DOMAINS = ["randomization", "deviations", "missing_data", "measurement", "selective_reporting"]


def validate(inp: dict) -> list[str]:
    """Problems with a score_inputs record. Empty list means it can be scored."""
    errs = [f"{k}={inp.get(k)!r} not in {sorted(map(str, v))}" for k, v in INPUT_ENUMS.items() if inp.get(k) not in v]
    for k in ("n", "duration_weeks"):
        if inp.get(k) is not None and not (isinstance(inp[k], (int, float)) and inp[k] >= 0):
            errs.append(f"{k} must be a non-negative number or null")
    for k in ("employee_coauthors", "peer_reviewed", "preregistered", "imprecise"):
        if inp.get(k) not in (True, False, None):
            errs.append(f"{k} must be true, false or null")
    if inp.get("design") in RANDOMIZED:
        rob = inp.get("rob2") or {}
        errs += [f"rob2.{d} must be low, some, high or unknown" for d in ROB_DOMAINS
                 if rob.get(d) not in ("low", "some", "high", "unknown")]
    return errs


def _round(x: float) -> float:
    """Clamp to 0.1-1.0 and round to the 0.05 grid reviewers use."""
    return round(round(max(0.1, min(1.0, x)) * 20) / 20, 2)


def score_bias(inp: dict) -> tuple[float, list[str]]:
    """Source bias, 0-1, higher = less room for the funder to shape the result. Returns (score, rules that fired)."""
    ft, ctrl, coi, design = inp["funder_type"], inp["funder_control"], inp["author_coi"], inp["design"]
    why = []
    if ft == "regulator_or_hta":
        s = 0.8 if design == "hta_report" else 0.85
        why.append(f"{'HTA body' if design == 'hta_report' else 'regulator'}: {s}")
    elif ft in ("manufacturer", "manufacturer_and_public"):
        s = 0.40
        why.append("manufacturer-funded: 0.40")
        if ctrl == "full" and inp.get("employee_coauthors"):
            s -= 0.05
            why.append("funder designed, ran and analyzed it, with employee co-authors: -0.05")
        elif ctrl == "shared":
            s += 0.05
            why.append("academic steering committee or independent analysis: +0.05")
        if ft == "manufacturer_and_public" and ctrl == "shared":
            s += 0.05
            why.append("co-funded by a public body: +0.05")
        if design == "cvot" and ctrl == "unknown":
            s += 0.05
            why.append("outcomes trial with independent event adjudication: +0.05")
    elif ft == "data_company":
        s = 0.75
        why.append("data-company funded (no drug maker): 0.75")
    elif ft == "independent":
        s = {"none": 0.85, "unrelated": 0.85, "manufacturer_ties": 0.8, "unknown": 0.8}[coi]
        why.append(f"independent funding, author conflicts {coi}: {s}")
    else:  # not_stated, or unknown (not read): scored the same, but unknown is flagged for the reviewer
        s = {"none": 0.8, "unrelated": 0.8, "manufacturer_ties": 0.7, "unknown": 0.6}[coi]
        why.append(f"funding {'not read' if ft == 'unknown' else 'not stated'}, author conflicts {coi}: {s}")
    if inp.get("peer_reviewed") is False and ft != "regulator_or_hta":
        s = min(s, 0.2)
        why.append("not peer-reviewed: capped at 0.2")
    return _round(s), why


def _n_band(n: float | None) -> tuple[float, str]:
    for floor, val in ((1000, 0.85), (500, 0.80), (200, 0.70), (100, 0.60)):
        if n is not None and n >= floor:
            return val, f"n >= {floor:,}"
    return 0.50, "n < 100" if n is not None else "n not stated"


def score_quality(inp: dict) -> tuple[float, list[str]]:
    """Study quality, 0-1 (internal validity plus GRADE-style precision and directness). Returns (score, rules)."""
    design, n, why = inp["design"], inp.get("n"), []
    if design in RANDOMIZED:
        s, label = _n_band(n)
        why.append(f"randomized, {label}: {s}")
        rob = inp.get("rob2") or {}
        if design == "rct_open_label" or (design == "cvot" and rob.get("deviations") != "low"):
            s -= 0.15
            why.append("open-label: -0.15")
        counted = [d for d in ROB_DOMAINS if not (d == "deviations" and design == "rct_open_label")]
        # An unassessed domain counts as "some concerns" (as GRADE treats unclear risk) and is flagged.
        some = sum(rob.get(d) in ("some", "unknown") for d in counted)
        high = sum(rob.get(d) == "high" for d in counted)
        if some > 1:
            s -= 0.1 * (some - 1)
            why.append(f"{some} risk-of-bias domains with some concerns: -{0.1 * (some - 1):.2f}")
        if high:
            s -= 0.2 * high
            why.append(f"{high} high risk-of-bias domain(s): -{0.2 * high:.2f}")
        if design == "cvot" and n and n >= 5000:
            s += 0.05
            why.append("large event-driven outcomes trial (hard endpoint): +0.05")
        if design == "post_hoc":
            s -= 0.15
            why.append("post hoc analysis: -0.15")
        if inp.get("duration_weeks") is not None and inp["duration_weeks"] < 12:
            s -= 0.05
            why.append("under 12 weeks: -0.05")
    elif design in SYNTHESES:
        base = inp.get("evidence_base")
        if base == "rcts":
            s = 0.8 if n and n >= 10000 else 0.7
            why.append(f"synthesis of RCTs, {'n >= 10,000' if s == 0.8 else 'smaller or n not stated'}: {s}")
        else:
            s = 0.6
            why.append(f"synthesis of {base or 'unstated'} evidence: 0.6")
    elif design == "hta_report":
        s = 0.75
        why.append("HTA evidence review: 0.75")
    elif design == "regulatory_review":
        s = 0.65
        why.append("regulatory safety review: 0.65")
    elif design == "target_trial_emulation":
        s = 0.55
        why.append("target-trial emulation: 0.55")
    else:  # observational_cohort, case_control, pharmacovigilance
        s = {"observational_cohort": 0.4, "case_control": 0.35, "pharmacovigilance": 0.3}[design]
        why.append(f"{design.replace('_', ' ')}: {s}")
        if inp.get("comparator_type") == "active":
            s += 0.1
            why.append("active comparator (less confounding by indication): +0.1")
        if n is not None and n < 1000:
            s -= 0.1
            why.append("under 1,000 people: -0.1")
    if inp.get("imprecise"):
        s -= 0.1
        why.append("imprecise (few events, small exposed group or wide intervals): -0.1")
    if inp.get("peer_reviewed") is False and design not in ("regulatory_review", "hta_report"):
        s = min(s, 0.2)
        why.append("not peer-reviewed: capped at 0.2")
    return _round(s), why


def score(inp: dict) -> dict:
    """Score one study's inputs. Raises ValueError if the inputs are incomplete or out of range."""
    if errs := validate(inp):
        raise ValueError("; ".join(errs))
    bias, bias_why = score_bias(inp)
    qual, qual_why = score_quality(inp)
    unknowns = [k for k in ("funder_type", "funder_control", "author_coi") if inp[k] == "unknown"]
    unknowns += [f"rob2.{d}" for d, v in (inp.get("rob2") or {}).items() if v == "unknown"]
    return {
        "source_bias_score": bias,
        "quality_score": qual,
        "source_bias_rationale": "; ".join(bias_why) + ".",
        "quality_rationale": "; ".join(qual_why) + ".",
        "scorer_version": SCORER_VERSION,
        "unverified": unknowns,
    }


# ---------- calibration against the reviewed studies ----------

_MAKERS = re.compile(r"novo|lilly|astrazeneca|sanofi|amylin|boehringer", re.I)
_PUBLIC = re.compile(r"\bNIH\b|NCATS|NIDDK|NIAAA|national|council|institutes|foundation|society|university|research", re.I)
_UNREAD = re.compile(r"not read|not in pubmed|blocked|inaccessible|online|403", re.I)
_NONE = re.compile(r"^(none|no conflict|authors declare no|none reported|none declared)", re.I)


def inputs_from_record(s: dict) -> dict:
    """Best-effort score_inputs for a study reviewed before inputs were recorded (calibration only).

    Parses the free-text funder, role and COI fields. New studies get inputs from the agent instead.
    """
    # The Novo Nordisk Foundation is a charity, not the drug maker; reviewers scored it as independent money.
    strip = lambda t: re.sub(r"novo nordisk foundation", "charitable foundation", t or "", flags=re.I)
    funder, role, coi = strip(s.get("funder")), (s.get("funder_role") or "").lower(), strip(s.get("author_coi"))
    if s["design"] in ("regulatory_review", "hta_report"):
        ft = "regulator_or_hta"
    elif _MAKERS.search(funder):
        ft = "manufacturer_and_public" if _PUBLIC.search(funder.replace("Novo Nordisk", "")) else "manufacturer"
    elif re.search(r"truveta|iqvia|optum", funder, re.I):
        ft = "data_company"
    elif funder.strip():
        ft = "independent"
    else:
        ft = "not_stated"
    if "steering committee" in role:
        ctrl = "shared"
    elif role.startswith("none"):
        ctrl = "none"
    elif re.search(r"design|ran|conduct|analy", role) and not role.startswith("unknown"):
        ctrl = "full"
    else:
        ctrl = "unknown"
    if ft == "regulator_or_hta" or _NONE.search(coi.strip()):
        author = "none"
    elif _UNREAD.search(coi) or not coi.strip():
        author = "unknown"
    elif re.search(r"no GLP-1 manufacturer|unrelated;", coi, re.I):
        author = "unrelated"
    elif _MAKERS.search(coi) or re.search(r"employee|sponsor", coi, re.I):
        author = "manufacturer_ties"
    else:
        author = "unrelated"
    comp = (s.get("comparator") or "").lower()
    # Only a named active drug counts as an active comparator; "any other drug" or lifestyle is usual care.
    comp_type = ("placebo" if comp.startswith("placebo") else "none" if comp in ("", "none")
                 else "active" if comp.startswith("active") else "usual_care")
    rob = {d: v for d, v in (s.get("rob2") or {}).items() if d != "overall"}
    return {
        "design": s["design"], "funder_type": ft, "funder_control": ctrl,
        "employee_coauthors": bool(re.search(r"employee", coi + role, re.I)),
        "author_coi": author, "peer_reviewed": True, "preregistered": None,
        "n": s.get("n"), "duration_weeks": s.get("duration_weeks"), "comparator_type": comp_type,
        "rob2": rob if s["design"] in RANDOMIZED else None,
        "evidence_base": _EVIDENCE_BASE.get(s["id"]) if s["design"] in SYNTHESES else None,
    }


# What each existing synthesis pooled, read from its title and rationale (not derivable from the record's fields).
_EVIDENCE_BASE = {"st_034": "rcts", "st_078": "rcts", "st_079": "rcts", "st_080": "rcts", "st_082": "rcts",
                  "st_084": "mixed", "st_086": "rcts", "st_091": "rcts"}


def calibrate(studies: list[dict]) -> dict:
    """Score every reviewed (approved or edited) study with the rules and compare to its reviewed score."""
    rows = []
    for s in studies:
        if (s.get("review") or {}).get("status") not in ("approved", "edited"):
            continue
        out = score(inputs_from_record(s))
        rows.append({"id": s["id"], "design": s["design"], "human_edited": s.get("rater") == "human",
                     "bias": (s["source_bias_score"], out["source_bias_score"]),
                     "quality": (s["quality_score"], out["quality_score"])})
    report = {"n": len(rows)}
    for k in ("bias", "quality"):
        errs = [abs(r[k][0] - r[k][1]) for r in rows]
        report[k] = {
            "mean_abs_error": round(sum(errs) / len(errs), 3),
            "within_0.05": round(sum(e <= 0.05 + 1e-9 for e in errs) / len(errs), 2),
            "within_0.10": round(sum(e <= 0.10 + 1e-9 for e in errs) / len(errs), 2),
            "worst": sorted(((round(abs(r[k][0] - r[k][1]), 2), r["id"], r["design"], r[k][0], r[k][1]) for r in rows),
                            reverse=True)[:8],
        }
    report["human_edited"] = [(r["id"], r["bias"], r["quality"]) for r in rows if r["human_edited"]]
    return report


if __name__ == "__main__":
    if sys.argv[1:] == ["calibrate"]:
        rep = calibrate(json.loads(DRAFT.read_text())["studies"])
        print(f"{rep['n']} reviewed studies, rules {SCORER_VERSION}")
        for k in ("bias", "quality"):
            r = rep[k]
            print(f"\n{k}: mean abs error {r['mean_abs_error']}, within 0.05: {r['within_0.05']:.0%}, within 0.10: {r['within_0.10']:.0%}")
            print("  largest gaps (gap, id, design, reviewed, rules):")
            for row in r["worst"]:
                print("   ", row)
        print("\nyour edits (id, (reviewed, rules) bias, quality):")
        for row in rep["human_edited"]:
            print("   ", row)
    else:
        sys.exit(__doc__)

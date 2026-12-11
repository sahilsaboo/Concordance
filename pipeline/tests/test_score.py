import copy
import json
from pathlib import Path

import pytest

from concordance_pipeline import score

DATA = Path(__file__).resolve().parents[2] / "data"

RCT = {
    "design": "rct_double_blind", "funder_type": "manufacturer", "funder_control": "full",
    "employee_coauthors": True, "author_coi": "manufacturer_ties", "peer_reviewed": True, "preregistered": True,
    "n": 1500, "duration_weeks": 72, "comparator_type": "placebo", "evidence_base": None,
    "rob2": {d: "low" for d in score.ROB_DOMAINS},
}


def inp(**over):
    d = copy.deepcopy(RCT)
    d.update(over)
    return d


def test_industry_controlled_rct_lands_in_industry_band():
    out = score.score(inp())
    assert out["source_bias_score"] == 0.35
    assert out["quality_score"] == 0.85
    assert "employee co-authors" in out["source_bias_rationale"]


def test_steering_committee_and_public_cofunding_raise_bias_score():
    assert score.score(inp(funder_control="shared"))["source_bias_score"] == 0.45
    assert score.score(inp(funder_type="manufacturer_and_public", funder_control="shared"))["source_bias_score"] == 0.5


def test_independent_and_unstated_funding():
    obs = dict(design="observational_cohort", rob2=None, comparator_type="active", funder_control="none")
    assert score.score(inp(funder_type="independent", author_coi="none", **obs))["source_bias_score"] == 0.85
    assert score.score(inp(funder_type="not_stated", author_coi="unknown", **obs))["source_bias_score"] == 0.6


def test_open_label_and_risk_of_bias_lower_quality():
    rob = {**RCT["rob2"], "deviations": "some", "missing_data": "some"}
    # Open-label's own deviations concern is not double-counted; one other "some" domain is free.
    assert score.score(inp(design="rct_open_label", rob2=rob))["quality_score"] == 0.7
    rob2 = {**RCT["rob2"], "missing_data": "some", "selective_reporting": "some"}
    assert score.score(inp(rob2=rob2))["quality_score"] == 0.75
    assert score.score(inp(rob2={**RCT["rob2"], "randomization": "high"}))["quality_score"] == 0.65


def test_observational_quality_and_imprecision():
    obs = dict(design="observational_cohort", rob2=None, n=50000)
    assert score.score(inp(comparator_type="active", **obs))["quality_score"] == 0.5
    assert score.score(inp(comparator_type="none", **obs))["quality_score"] == 0.4
    assert score.score(inp(comparator_type="active", imprecise=True, **obs))["quality_score"] == 0.4


def test_not_peer_reviewed_is_capped():
    out = score.score(inp(peer_reviewed=False))
    assert out["source_bias_score"] == 0.2 and out["quality_score"] == 0.2


def test_invalid_inputs_are_rejected_not_guessed():
    with pytest.raises(ValueError, match="funder_type"):
        score.score(inp(funder_type="pharma"))
    with pytest.raises(ValueError, match="rob2.missing_data"):
        score.score(inp(rob2={**RCT["rob2"], "missing_data": None}))


def test_unknowns_are_reported():
    assert score.score(inp(funder_control="unknown", author_coi="unknown"))["unverified"] == ["funder_control", "author_coi"]


def test_scores_never_use_drug_names():
    # The scorer only sees score_inputs; none of the allowed keys can carry a drug or brand.
    assert not {"molecule", "brands", "trial_name", "title"} & set(score.INPUT_ENUMS)


def test_calibration_against_reviewed_studies_stays_close():
    """Guards against a rule change drifting away from the reviewed scores."""
    rep = score.calibrate(json.loads((DATA / "glp1_studies_draft.json").read_text())["studies"])
    assert rep["bias"]["within_0.05"] >= 0.95
    assert rep["quality"]["within_0.10"] >= 0.95


def test_unread_funding_and_unassessed_rob_are_flagged_not_guessed():
    out = score.score(inp(funder_type="unknown", funder_control="unknown", author_coi="unknown"))
    assert out["source_bias_score"] == 0.6 and "not read" in out["source_bias_rationale"]
    assert out["unverified"] == ["funder_type", "funder_control", "author_coi"]
    rob = {**RCT["rob2"], "missing_data": "unknown", "measurement": "unknown"}
    out = score.score(inp(rob2=rob))
    assert out["quality_score"] == 0.75  # two unclear domains count as some concerns
    assert "rob2.missing_data" in out["unverified"]

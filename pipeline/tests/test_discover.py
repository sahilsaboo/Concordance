import json

import pytest

from concordance_pipeline import discover, score, studies

XML = b"""<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID><Article>
<Journal><JournalIssue><PubDate><Year>2026</Year></PubDate></JournalIssue><ISOAbbreviation>Lancet</ISOAbbreviation></Journal>
<ArticleTitle>Tirzepatide <i>versus</i> placebo.</ArticleTitle>
<Abstract><AbstractText Label="METHODS">We randomised 900 adults.</AbstractText><AbstractText>Weight fell.</AbstractText></Abstract>
<AuthorList><Author><LastName>Smith</LastName><Initials>J</Initials></Author></AuthorList>
<ELocationID EIdType="doi">10.1/abc</ELocationID>
<GrantList><Grant><Agency>NIDDK NIH HHS</Agency></Grant><Grant><Agency>NIDDK NIH HHS</Agency></Grant></GrantList>
<PublicationTypeList><PublicationType>Randomized Controlled Trial</PublicationType></PublicationTypeList>
</Article><CoiStatement>J.S. reports fees
 from Lilly.</CoiStatement></MedlineCitation></PubmedArticle></PubmedArticleSet>"""


def test_parse_pubmed():
    [r] = discover.parse_pubmed(XML)
    assert r["pmid"] == "123" and r["doi"] == "10.1/abc" and r["year"] == 2026
    assert r["title"] == "Tirzepatide versus placebo." and r["first_author"] == "Smith J"
    assert r["grants"] == ["NIDDK NIH HHS"] and r["coi_statement"] == "J.S. reports fees from Lilly."
    assert "randomised 900" in r["abstract"] and r["publication_types"] == ["Randomized Controlled Trial"]


def test_query_keeps_untagged_records():
    q = discover.query(*[__import__("datetime").date(2026, 12, d) for d in (1, 8)])
    assert "humans[mh] AND" not in q and "NOT (animals[mh] NOT humans[mh])" in q
    assert '"2026/12/01"[edat] : "2026/12/08"[edat]' in q


def test_new_candidates_drop_known_and_seen():
    recs = [{"pmid": "1", "doi": None, "title": "a"}, {"pmid": "2", "doi": "10.1/X", "title": "b"},
            {"pmid": "3", "doi": None, "title": "c"}, {"pmid": "4", "doi": None, "title": "d"}]
    existing = [{"pmid": "1"}, {"pmid": "99", "doi": "https://doi.org/10.1/x"}]
    log = {"seen": {"3": {"decision": "skipped"}}}
    assert [r["pmid"] for r in discover.new_candidates(recs, existing, log)] == ["4"]


@pytest.fixture
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(studies, "DRAFT", tmp_path / "draft.json")
    monkeypatch.setattr(studies, "CSV_OUT", tmp_path / "draft.csv")
    monkeypatch.setattr(discover, "LOG", tmp_path / "log.json")
    old = {"id": "st_007", "pmid": "1", "trial_name": "SURMOUNT-9", "title": "Old", "review": {"status": "approved"}}
    studies.write({"rubric_version": "0.1"}, [old])
    return tmp_path


def new_study(**over):
    s = {
        "pmid": "555", "title": "New trial", "url": "https://pubmed.ncbi.nlm.nih.gov/555/", "first_author": "Lee K",
        "journal": "Lancet", "year": 2026, "group": "tirzepatide", "trial_name": "SURMOUNT-9 (extension)",
        "molecule": "tirzepatide", "route": "injection", "brands": ["Zepbound"], "design": "rct_double_blind",
        "comparator": "placebo", "indication_population": "adults with obesity", "primary_outcome": "weight",
        "key_result": "-20% vs -3%", "dimensions": ["weight_loss"], "funder": "Eli Lilly",
        "funder_role": "designed, ran, analyzed", "author_coi": "Lilly employees co-authored",
        "source_bias_score": 0.99,  # agent-supplied scores must be ignored
        "score_inputs": {
            "design": "rct_double_blind", "funder_type": "manufacturer", "funder_control": "full",
            "employee_coauthors": True, "author_coi": "manufacturer_ties", "peer_reviewed": True,
            "preregistered": True, "n": 900, "duration_weeks": 72, "comparator_type": "placebo",
            "evidence_base": None, "rob2": {d: "low" for d in score.ROB_DOMAINS},
        },
    }
    s.update(over)
    return s


def test_add_scores_with_rules_and_queues_as_pending(tmp_store):
    log = studies.add({"added": [new_study()], "skipped": [{"pmid": "777", "reason": "animal study"}]})
    draft = json.loads(studies.DRAFT.read_text())["studies"]
    new = draft[-1]
    assert new["id"] == "st_008" and new["review"]["status"] == "pending" and new["rater"] == "rules"
    assert new["source_bias_score"] == 0.35 and new["quality_score"] == 0.8
    assert new["n"] == 900 and new["rob2"]["overall"] == "low"
    assert draft[0]["same_trial_as"] == ["st_008"] and new["same_trial_as"] == ["st_007"]
    seen = json.loads(discover.LOG.read_text())["seen"]
    assert seen["555"]["decision"] == "added" and seen["777"]["decision"] == "skipped"
    assert any("shared participants" in line for line in log)


def test_add_rejects_bad_records_but_keeps_good_ones(tmp_store):
    bad_inputs = new_study(pmid="556", title="Bad", score_inputs={**new_study()["score_inputs"], "funder_type": "pharma"})
    log = studies.add({"added": [new_study(group="nope", pmid="557", title="X"), bad_inputs,
                                 new_study(pmid="1", title="Old"), new_study()]})
    ids = [s["id"] for s in json.loads(studies.DRAFT.read_text())["studies"]]
    assert ids == ["st_007", "st_008"]
    assert sum(line.startswith("NOT ADDED") for line in log) == 3

"""Find new GLP-1 studies on PubMed that are not in the study list yet.

Weekly flow (run by the scheduled agent, see pipeline/AGENT_WEEKLY.md):
1. `discover search` lists PubMed records added since the last run that are not already in
   data/glp1_studies_draft.json and were not looked at before (data/discovery_log.json).
2. The agent reads each candidate, decides in scope or not, and for in-scope ones fills in the
   study record and its score_inputs.
3. `studies add <file>` scores the new studies with the rules in score.py, appends them as pending,
   and logs every decision so the same paper is never triaged twice.

    uv run python -m concordance_pipeline.discover search [--since YYYY-MM-DD] [--out candidates.json]
"""

import argparse
import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

from .studies import DRAFT, _key

DATA = Path(__file__).resolve().parents[3] / "data"
LOG = DATA / "discovery_log.json"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
# Molecules in the option list (PLAN.md section 3). Brands are searched too, since some abstracts use them.
TERMS = ["semaglutide", "tirzepatide", "liraglutide", "orforglipron",
         "Wegovy", "Ozempic", "Rybelsus", "Zepbound", "Mounjaro", "Saxenda", "Victoza", "Foundayo"]
# Study types the rubric can score. Case reports, narrative reviews, editorials and animal work are left out.
# Publication types are assigned weeks after a record appears, so title/abstract words catch brand-new papers.
TYPES = ['"randomized controlled trial"[pt]', '"meta-analysis"[pt]', '"systematic review"[pt]',
         '"observational study"[pt]', 'randomized[tiab]', 'randomised[tiab]', '"meta-analysis"[tiab]',
         'cohort[tiab]', '"target trial"[tiab]', '"real-world"[tiab]']


def query(since: date, until: date) -> str:
    drugs = " OR ".join(f"{t}[tiab]" for t in TERMS)
    # NOT (animals NOT humans) drops animal-only work but keeps records that have no MeSH tags yet.
    return (f"({drugs}) AND ({' OR '.join(TYPES)}) NOT (animals[mh] NOT humans[mh]) AND english[la] AND hasabstract "
            f"AND (\"{since:%Y/%m/%d}\"[edat] : \"{until:%Y/%m/%d}\"[edat]) "
            "NOT (\"case reports\"[pt] OR editorial[pt] OR comment[pt] OR letter[pt])")


def _get(path: str, **params) -> bytes:
    params["tool"] = "concordance-pipeline"
    url = f"{EUTILS}/{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=60) as r:
        body = r.read()
    time.sleep(0.4)  # NCBI allows 3 requests a second without an API key
    return body


def search_pmids(q: str, limit: int = 500) -> list[str]:
    res = json.loads(_get("esearch.fcgi", db="pubmed", term=q, retmax=limit, retmode="json"))
    return res["esearchresult"]["idlist"]


def parse_pubmed(xml: bytes) -> list[dict]:
    """Citation, abstract and publication types for each PubmedArticle."""
    out = []
    for art in ET.fromstring(xml).iter("PubmedArticle"):
        cit = art.find("MedlineCitation")
        a = cit.find("Article")
        author = a.find("AuthorList/Author")
        year = a.findtext("Journal/JournalIssue/PubDate/Year") or (a.findtext("Journal/JournalIssue/PubDate/MedlineDate") or "")[:4]
        doi = next((e.text for e in a.iter("ELocationID") if e.get("EIdType") == "doi"), None) or next(
            (e.text for e in art.iter("ArticleId") if e.get("IdType") == "doi"), None)
        pmid = cit.findtext("PMID")
        out.append({
            "pmid": pmid,
            "doi": doi,
            "title": "".join(a.find("ArticleTitle").itertext()).strip(),
            "first_author": f"{author.findtext('LastName')} {author.findtext('Initials') or ''}".strip() if author is not None and author.findtext("LastName") else None,
            "journal": a.findtext("Journal/ISOAbbreviation") or a.findtext("Journal/Title"),
            "year": int(year) if year.isdigit() else None,
            "publication_types": [p.text for p in a.iter("PublicationType")],
            "abstract": "\n".join(" ".join(t.itertext()).strip() for t in a.iter("AbstractText")),
            # Funding and conflicts as PubMed lists them. Often missing for brand-new records; empty means not listed.
            "grants": sorted({g.findtext("Agency") for g in a.iter("Grant") if g.findtext("Agency")}),
            "coi_statement": " ".join((art.findtext(".//CoiStatement") or "").split()),
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        })
    return out


def fetch_records(pmids: list[str]) -> list[dict]:
    recs = []
    for i in range(0, len(pmids), 100):
        recs += parse_pubmed(_get("efetch.fcgi", db="pubmed", id=",".join(pmids[i:i + 100]), retmode="xml"))
    return recs


def load_log() -> dict:
    return json.loads(LOG.read_text()) if LOG.exists() else {"last_search": None, "seen": {}}


def new_candidates(records: list[dict], studies: list[dict], log: dict) -> list[dict]:
    """Drop records already in the study list (PMID, DOI or title) or already triaged in an earlier run."""
    known = {_key(s) for s in studies} | {_key({"doi": s["doi"]}) for s in studies if s.get("doi")}
    out = []
    for r in records:
        if r["pmid"] in log["seen"] or _key(r) in known or (r.get("doi") and _key({"doi": r["doi"]}) in known):
            continue
        out.append(r)
    return out


def main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="discover")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="list new PubMed candidates")
    s.add_argument("--since", type=date.fromisoformat, help="default: day before the last search, else 14 days ago")
    s.add_argument("--out", type=Path, default=Path("candidates.json"))
    args = ap.parse_args(argv)

    log = load_log()
    until = date.today()
    # Overlap by a day so records indexed late on the last run's day are not missed; the log drops repeats.
    since = args.since or (date.fromisoformat(log["last_search"]) - timedelta(days=1) if log["last_search"] else until - timedelta(days=14))
    pmids = search_pmids(query(since, until))
    studies = json.loads(DRAFT.read_text())["studies"]
    cands = new_candidates(fetch_records(pmids), studies, log) if pmids else []
    args.out.write_text(json.dumps({"since": since.isoformat(), "until": until.isoformat(), "query": query(since, until),
                                    "candidates": cands}, indent=2, ensure_ascii=False) + "\n")
    log["last_search"] = until.isoformat()
    LOG.write_text(json.dumps(log, indent=2, ensure_ascii=False) + "\n")
    print(f"{len(pmids)} PubMed hits {since} to {until}; {len(cands)} new candidates -> {args.out}")


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])

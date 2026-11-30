"""build crn -> domain bridge table in ch_active.sqlite from charity commission, wikidata, and fts/cf."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from urllib.parse import urlparse
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import normalize_crn

CHARITY_ZIP = Path("research/raw/publicextract.charity.zip")
DB_PATH = Path("research/raw/ch_active.sqlite")
SAMPLE_150_CSV = Path("data/samples/ch_stratified_sample_150.csv")
BRIDGE_CACHE_JSON = Path("data/cache/open_domain_bridge_sample.json")

BAD_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.co.uk",
    "live.com", "live.co.uk", "yahoo.com", "yahoo.co.uk", "btinternet.com",
    "btconnect.com", "aol.com", "icloud.com", "me.com", "sky.com", "virginmedia.com",
    "talktalk.net", "nhs.net", "protonmail.com", "mail.com", "facebook.com",
    "twitter.com", "x.com", "linkedin.com", "instagram.com", "youtube.com",
    "justgiving.com", "virginmoneygiving.com", "linktr.ee", "wixsite.com",
    "wordpress.com", "blogspot.com", "eventbrite.co.uk", "gofundme.com",
    "bravosolution.co.uk", "jaggaer.com", "proactis.com", "in-tend.co.uk",
    "delta-esourcing.com", "eu-supply.com", "ariba.com", "none", "n/a",
}


def clean_web_to_domain(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s or "." not in s or " " in s:
        return ""
    if "@" in s and not s.startswith(("http://", "https://")):
        s = s.split("@")[-1]
    elif not s.startswith(("http://", "https://")):
        s = "https://" + s
    try:
        host = urlparse(s).netloc if "://" in s else s
    except Exception:
        return ""
    host = host.split(":")[0].strip(".").strip("/")
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host or len(host) < 4:
        return ""
    if host in BAD_DOMAINS:
        return ""
    if any(host.endswith("." + b) for b in ("facebook.com", "wordpress.com", "wixsite.com", "blogspot.com", "sharepoint.com")):
        return ""
    return host


def main() -> None:
    t0 = time.time()
    csv.field_size_limit(10_000_000)
    bridge: dict[str, tuple[str, str]] = {}

    # charity commission england & wales
    cc_count = 0
    if CHARITY_ZIP.exists():
        with zipfile.ZipFile(CHARITY_ZIP) as zf:
            charity_file = [n for n in zf.namelist() if "charity." in n.lower() and "annual" not in n.lower()][0]
            with zf.open(charity_file) as raw:
                reader = csv.reader(
                    io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace"),
                    delimiter="\t",
                    quoting=csv.QUOTE_NONE,
                )
                hdr = [h.strip() for h in next(reader)]
                idx = {h: i for i, h in enumerate(hdr)}
                i_crn = idx.get("charity_company_registration_number")
                i_web = idx.get("charity_contact_web")
                i_email = idx.get("charity_contact_email")
                for row in reader:
                    if i_crn is None or len(row) <= i_crn:
                        continue
                    raw_crn = row[i_crn].strip()
                    if not raw_crn:
                        continue
                    crn = normalize_crn(raw_crn)
                    if len(crn) != 8:
                        continue
                    web = row[i_web].strip() if (i_web is not None and len(row) > i_web) else ""
                    em = row[i_email].strip() if (i_email is not None and len(row) > i_email) else ""
                    dom = clean_web_to_domain(web) or clean_web_to_domain(em)
                    if dom and crn not in bridge:
                        bridge[crn] = (dom, "charity_commission_ogl")
                        cc_count += 1
    print(f"Charity Commission CRN->domain mappings: {cc_count}")

    # wikidata p2622 -> p856
    sparql = """
    SELECT ?crn ?website WHERE {
      ?item wdt:P2622 ?crn ;
            wdt:P856 ?website .
    }
    """
    wurl = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(sparql)
    wreq = urllib.request.Request(wurl, headers={"User-Agent": "VeridionVATResearch/1.0"})
    wd = json.loads(urllib.request.urlopen(wreq, timeout=30).read().decode())
    wd_count = 0
    for b in wd["results"]["bindings"]:
        crn = normalize_crn(b["crn"]["value"])
        dom = clean_web_to_domain(b["website"]["value"])
        if len(crn) == 8 and dom:
            bridge[crn] = (dom, "wikidata_p2622")
            wd_count += 1
    print(f"Wikidata CRN->domain mappings: {wd_count}")

    # find a tender + contracts finder ocds apis
    fts_count = 0
    fts_url = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages?limit=100"
    for _ in range(12):
        if not fts_url:
            break
        try:
            req = urllib.request.Request(fts_url, headers={"User-Agent": "VeridionResearch/1.0"})
            data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
            for rel in data.get("releases", []):
                for p in rel.get("parties", []):
                    ident = p.get("identifier") or {}
                    if ident.get("scheme") == "GB-COH":
                        crn = normalize_crn(ident.get("id") or "")
                        cp = p.get("contactPoint") or {}
                        dom = clean_web_to_domain(cp.get("url") or "") or clean_web_to_domain(cp.get("email") or "")
                        if len(crn) == 8 and dom and not dom.endswith((".gov.uk", ".nhs.uk", ".ac.uk")) and crn not in bridge:
                            bridge[crn] = (dom, "find_a_tender_ogl")
                            fts_count += 1
            fts_url = (data.get("links") or {}).get("next")
        except Exception:
            break

    cf_count = 0
    cf_url = "https://www.contractsfinder.service.gov.uk/Published/Notices/OCDS/Search?limit=100"
    for _ in range(10):
        if not cf_url:
            break
        try:
            req = urllib.request.Request(cf_url, headers={"User-Agent": "VeridionResearch/1.0"})
            data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
            for rel in data.get("releases", []):
                for p in rel.get("parties", []):
                    ident = p.get("identifier") or {}
                    if ident.get("scheme") in ("GB-COH", "COH"):
                        crn = normalize_crn(ident.get("id") or "")
                        cp = p.get("contactPoint") or {}
                        dom = clean_web_to_domain(cp.get("url") or "") or clean_web_to_domain(cp.get("email") or "")
                        if len(crn) == 8 and dom and not dom.endswith((".gov.uk", ".nhs.uk", ".ac.uk")) and crn not in bridge:
                            bridge[crn] = (dom, "contracts_finder_ogl")
                            cf_count += 1
            cf_url = (data.get("links") or {}).get("next")
        except Exception:
            break

    print(f"Find a Tender added: {fts_count}, Contracts Finder added: {cf_count}")
    print(f"Total unique open-data CRN->domain mappings: {len(bridge)}")

    con = sqlite3.connect(DB_PATH)
    con.execute("DROP TABLE IF EXISTS domain_bridges")
    con.execute("CREATE TABLE domain_bridges (company_number TEXT PRIMARY KEY, domain TEXT, source TEXT)")
    con.executemany("INSERT INTO domain_bridges VALUES (?, ?, ?)", [(k, v[0], v[1]) for k, v in bridge.items()])
    con.commit()

    active_hits = con.execute(
        "SELECT COUNT(*) FROM domain_bridges b JOIN companies c ON b.company_number = c.company_number"
    ).fetchone()[0]
    by_src = dict(con.execute(
        "SELECT b.source, COUNT(*) FROM domain_bridges b JOIN companies c ON b.company_number = c.company_number GROUP BY b.source"
    ).fetchall())
    con.close()

    sample_cache = {}
    if SAMPLE_150_CSV.exists():
        with SAMPLE_150_CSV.open() as f:
            for r in csv.DictReader(f):
                cn = r["company_number"]
                if cn in bridge:
                    sample_cache[cn] = {"domain": bridge[cn][0], "source": bridge[cn][1]}
    # include demo crns for offline checks
    for demo_crn in ("00445790", "02174990", "07127101", "06478686"):
        if demo_crn in bridge:
            sample_cache[demo_crn] = {"domain": bridge[demo_crn][0], "source": bridge[demo_crn][1]}

    BRIDGE_CACHE_JSON.parent.mkdir(parents=True, exist_ok=True)
    BRIDGE_CACHE_JSON.write_text(json.dumps({
        "total_bridge_mappings": len(bridge),
        "active_ch_matched": active_hits,
        "active_by_source": by_src,
        "sample_and_demo_entries": sample_cache,
    }, indent=2))
    print(f"Active CH matched: {active_hits} ({by_src}) in {time.time() - t0:.1f}s")
    print(f"Sample 150 + demo cached entries: {sample_cache}")


if __name__ == "__main__":
    main()

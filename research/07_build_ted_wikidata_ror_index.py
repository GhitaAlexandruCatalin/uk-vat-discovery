"""ingest eu ted eforms, wikidata p3608 uk vats, and ror cc0 domains into ch_active.sqlite."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import random
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from urllib.parse import urlparse
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    HMRCBlockedError,
    HMRCVerifier,
    db_norm_key,
    extract_postcode,
    is_explicit_crn_registry_method,
    lookup_ch_by_crns,
    normalize_crn,
    resolve_entity_match,
    validate_uk_vat_checksum,
)

DB_PATH = Path("research/raw/ch_active.sqlite")
ROR_ZIP = Path("research/raw/ror_data.zip")
SAMPLE_150_CSV = Path("data/samples/ch_stratified_sample_150.csv")
FTS_60_JSON = Path("data/cache/fts_crawled_60.json")
PEPPOL_SUMMARY_PATH = Path("data/cache/peppol_uk_summary.json")
OPEN_BRIDGE_SAMPLE_PATH = Path("data/cache/open_domain_bridge_sample.json")
OUT_SUMMARY = Path("data/cache/multi_registry_summary.json")

BAD_DOMAINS = {
    "gmail.com", "outlook.com", "hotmail.com", "hotmail.co.uk", "yahoo.com",
    "yahoo.co.uk", "btinternet.com", "btconnect.com", "icloud.com", "nhs.net",
    "wikipedia.org", "en.wikipedia.org", "wikidata.org", "mercell.com", "eu-supply.com",
    "bravosolution.co.uk", "jaggaer.com", "proactis.com", "in-tend.co.uk", "ariba.com",
}


def _clean_dom(raw: str) -> str:
    for part in re.split(r"[\s,;]+", (raw or "").strip().lower()):
        if not part or "." not in part:
            continue
        if "@" in part and not part.startswith(("http://", "https://")):
            part = part.split("@")[-1]
        elif not part.startswith(("http://", "https://")):
            part = "https://" + part
        try:
            h = urlparse(part).netloc.split(":")[0].strip(".")
        except Exception:
            continue
        if h.startswith("www."):
            h = h[4:]
        if (
            len(h) >= 4
            and "." in h
            and h not in BAD_DOMAINS
            and not any(h.endswith("." + b) for b in BAD_DOMAINS)
            and not h.endswith((".gov.uk", ".nhs.uk", ".ac.uk"))
        ):
            return h
    return ""


def _flatten_ted_names(raw_val: object) -> list[str]:
    names: list[str] = []
    if isinstance(raw_val, dict):
        for v in raw_val.values():
            if isinstance(v, list):
                names.extend(str(x).strip() for x in v if str(x).strip())
            elif isinstance(v, str) and v.strip():
                names.append(v.strip())
    elif isinstance(raw_val, list):
        names.extend(str(x).strip() for x in raw_val if str(x).strip())
    elif isinstance(raw_val, str) and raw_val.strip():
        names.append(raw_val.strip())
    # dedupe preserving order
    out, seen = [], set()
    for n in names:
        nu = re.sub(r"\s+", " ", n).strip()
        if nu and nu.lower() not in seen:
            seen.add(nu.lower())
            out.append(nu)
    return out


def fetch_ted_uk_winners(max_pages: int = 35) -> list[dict]:
    """fetch uk/ni contract winner notices from eu ted search api v3."""
    fields = [
        "ND",
        "PD",
        "winner-name",
        "winner-country",
        "winner-post-code",
        "winner-identifier",
        "winner-internet-address",
        "winner-touchpoint-email",
        "organisation-identifier-tenderer",
        "organisation-email-tenderer",
        "organisation-internet-address-tenderer",
    ]
    records: list[dict] = []
    for page in range(1, max_pages + 1):
        payload = json.dumps({
            "query": "winner-country=GBR OR winner-country=1A0",
            "fields": fields,
            "limit": 100,
            "page": page,
        }).encode()
        req = urllib.request.Request(
            "https://api.ted.europa.eu/v3/notices/search",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "VeridionVATResearch/1.0",
            },
        )
        try:
            resp = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        except Exception as exc:
            print(f"TED page {page} stopped cleanly ({type(exc).__name__}: {exc})")
            break
        notices = resp.get("notices") or []
        if not notices:
            break
        for n in notices:
            countries = [str(c).upper() for c in (n.get("winner-country") or [])]
            # keep single-jurisdiction uk winners only to avoid consortium mix-ups
            if not countries or not all(c in ("GBR", "1A0") for c in countries):
                continue
            wnames = _flatten_ted_names(n.get("winner-name"))
            if len(wnames) != 1:
                continue
            name = wnames[0]
            raw_ids = list(n.get("winner-identifier") or []) + list(n.get("organisation-identifier-tenderer") or [])
            vats: list[str] = []
            crns: list[str] = []
            for rid in raw_ids:
                s = re.sub(r"[^A-Za-z0-9]", "", str(rid)).upper()
                if s.startswith(("GB", "XI")) and len(s) == 11:
                    ok, v9, _ = validate_uk_vat_checksum(s)
                    if ok and v9 not in vats:
                        vats.append(v9)
                else:
                    ok, v9, _ = validate_uk_vat_checksum(s)
                    if ok and len(s) == 9 and v9 not in vats:
                        vats.append(v9)
                    cn = normalize_crn(re.sub(r"^(?:GB|UK)", "", s))
                    if len(cn) == 8 and (cn.isdigit() or cn[:2] in {"SC", "NI", "OC", "SO", "RC"}) and cn not in crns:
                        crns.append(cn)
            # skip notices listing multiple different vats or crns
            if len(vats) > 1 or len(crns) > 1:
                continue
            pcs = [extract_postcode(str(p)) for p in (n.get("winner-post-code") or []) if extract_postcode(str(p))]
            dom = ""
            for cand_raw in (
                list(n.get("winner-internet-address") or [])
                + list(n.get("winner-touchpoint-email") or [])
                + list(n.get("organisation-internet-address-tenderer") or [])
                + list(n.get("organisation-email-tenderer") or [])
            ):
                d = _clean_dom(str(cand_raw))
                if d:
                    dom = d
                    break
            if vats or crns or dom:
                records.append({
                    "nd": n.get("ND"),
                    "name": name,
                    "postcode": pcs[0] if pcs else "",
                    "vat": vats[0] if vats else "",
                    "crn": crns[0] if crns else "",
                    "domain": dom,
                })
        time.sleep(0.18)
    print(f"TED API v3 fetched {len(records):,} clean single-winner UK notice records")
    return records


def fetch_wikidata_uk() -> tuple[list[dict], dict[str, str]]:
    """fetch wikidata p2622 -> p3608 uk vat pairs and qid -> crn map."""
    sparql_vat = """
    SELECT ?item ?crn ?vat ?website WHERE {
      ?item wdt:P2622 ?crn ;
            wdt:P3608 ?vat .
      OPTIONAL { ?item wdt:P856 ?website }
    }
    """
    url1 = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(sparql_vat)
    wd1 = json.loads(
        urllib.request.urlopen(urllib.request.Request(url1, headers={"User-Agent": "VeridionVATResearch/1.0"}), timeout=25).read().decode()
    )
    vat_rows: list[dict] = []
    for b in wd1["results"]["bindings"]:
        cn = normalize_crn(b["crn"]["value"])
        ok, v9, _ = validate_uk_vat_checksum(b["vat"]["value"])
        if ok and len(cn) == 8:
            vat_rows.append({
                "crn": cn,
                "vat": v9,
                "domain": _clean_dom(b.get("website", {}).get("value", "")),
                "qid": b["item"]["value"].rsplit("/", 1)[-1],
            })

    sparql_qid = """
    SELECT ?item ?crn WHERE {
      ?item wdt:P2622 ?crn .
    }
    """
    url2 = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(sparql_qid)
    wd2 = json.loads(
        urllib.request.urlopen(urllib.request.Request(url2, headers={"User-Agent": "VeridionVATResearch/1.0"}), timeout=25).read().decode()
    )
    qid_to_crn: dict[str, str] = {}
    for b in wd2["results"]["bindings"]:
        qid = b["item"]["value"].rsplit("/", 1)[-1]
        cn = normalize_crn(b["crn"]["value"])
        if len(cn) == 8:
            qid_to_crn[qid] = cn

    print(f"Wikidata CC0: {len(vat_rows)} valid UK VAT rows, {len(qid_to_crn):,} QID->CRN mappings")
    return vat_rows, qid_to_crn


def fetch_ror_uk_domains() -> list[dict]:
    """download ror cc0 snapshot if missing and extract uk corporate/charity domains."""
    if not ROR_ZIP.exists():
        z = json.loads(
            urllib.request.urlopen("https://zenodo.org/api/records?communities=ror-data&size=1&sort=mostrecent", timeout=20).read().decode()
        )
        file_entry = z["hits"]["hits"][0]["files"][0]
        dl_url = file_entry["links"]["self"]
        print(f"Downloading ROR CC0 dump ({round(file_entry['size']/1e6, 1)} MB) -> {ROR_ZIP} ...")
        ROR_ZIP.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(dl_url, ROR_ZIP)

    uk_orgs: list[dict] = []
    with zipfile.ZipFile(ROR_ZIP) as zf:
        json_names = sorted(n for n in zf.namelist() if n.endswith(".json") and "schema_v2" in n)
        if not json_names:
            json_names = sorted(n for n in zf.namelist() if n.endswith(".json"))
        target_json = json_names[0]
        data = json.loads(zf.read(target_json).decode("utf-8"))

    for org in data:
        # schema v2 stores country_code under locations[0].geonames_details
        ctry = ""
        for loc in org.get("locations") or []:
            gd = loc.get("geonames_details") or {}
            if gd.get("country_code"):
                ctry = gd["country_code"]
                break
        if not ctry and isinstance(org.get("country"), dict):
            ctry = org["country"].get("country_code") or ""
        if ctry != "GB":
            continue

        types = [t.lower() for t in (org.get("types") or [])]
        if "education" in types and "company" not in types:
            continue

        dom = ""
        for lk in org.get("links") or []:
            val = lk.get("value") if isinstance(lk, dict) else str(lk)
            d = _clean_dom(val)
            if d:
                dom = d
                break
        if not dom:
            continue

        names: list[str] = []
        for nm in org.get("names") or []:
            if isinstance(nm, dict) and nm.get("value"):
                names.append(nm["value"].strip())
        if not names and org.get("name"):
            names.append(str(org["name"]).strip())

        wqid = ""
        for ex in org.get("external_ids") or []:
            if isinstance(ex, dict) and ex.get("type") == "wikidata":
                all_ids = ex.get("all") or []
                if all_ids:
                    wqid = str(all_ids[0]).strip()
                    break

        if names or wqid:
            uk_orgs.append({"names": names, "domain": dom, "wikidata_qid": wqid, "types": types})
    print(f"ROR CC0 parsed {len(uk_orgs):,} UK non-education entities with clean domains")
    return uk_orgs


def main() -> None:
    t0 = time.time()
    ted_recs = fetch_ted_uk_winners(max_pages=35)
    wd_vats, qid_to_crn = fetch_wikidata_uk()
    ror_orgs = fetch_ror_uk_domains()

    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    has_prev = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prev_names'").fetchone())

    # batch load crns and normalized names from sqlite
    needed_crns = set()
    for r in ted_recs:
        if r["crn"]:
            needed_crns.add(r["crn"])
    for r in wd_vats:
        needed_crns.add(r["crn"])
    for r in ror_orgs:
        if r["wikidata_qid"] in qid_to_crn:
            needed_crns.add(qid_to_crn[r["wikidata_qid"]])

    ch_by_crn: dict[str, dict] = {}
    crn_list = sorted(needed_crns)
    for i in range(0, len(crn_list), 900):
        chunk = crn_list[i : i + 900]
        ph = ",".join("?" for _ in chunk)
        for row in con.execute(f"SELECT company_number, company_name, postcode FROM companies WHERE company_number IN ({ph})", chunk):
            ch_by_crn[row["company_number"]] = dict(row)

    needed_keys: set[str] = set()
    for r in ted_recs:
        for base in (r["name"], re.sub(r"^THE\s+", "", r["name"].upper())):
            for sfx in ("", " LTD", " LLP", " PLC"):
                k = db_norm_key(base + sfx)
                if k:
                    needed_keys.add(k)
    for r in ror_orgs:
        for nm in r["names"][:3]:
            for sfx in ("", " LTD", " LLP", " PLC"):
                k = db_norm_key(nm + sfx)
                if k:
                    needed_keys.add(k)

    norm_to_rows: dict[str, list[dict]] = {}
    prev_to_rows: dict[str, list[dict]] = {}
    k_list = sorted(needed_keys)
    for i in range(0, len(k_list), 900):
        chunk = k_list[i : i + 900]
        ph = ",".join("?" for _ in chunk)
        for row in con.execute(f"SELECT company_number, company_name, norm_name, postcode FROM companies WHERE norm_name IN ({ph})", chunk):
            norm_to_rows.setdefault(row["norm_name"], []).append(dict(row))
        if has_prev:
            for row in con.execute(
                f"SELECT c.company_number, c.company_name, p.norm_prev_name, c.postcode FROM prev_names p JOIN companies c ON p.company_number = c.company_number WHERE p.norm_prev_name IN ({ph})",
                chunk,
            ):
                prev_to_rows.setdefault(row["norm_prev_name"], []).append(dict(row))

    existing_vat_crns = {r[0] for r in con.execute("SELECT company_number FROM peppol_vats")}
    new_vat_rows: dict[str, tuple[str, str, str, str]] = {}
    new_domain_rows: dict[str, tuple[str, str]] = {}

    def _match_by_name(name: str, postcode: str) -> tuple[str | None, str]:
        cands: dict[str, dict] = {}
        for base in (name, re.sub(r"^THE\s+", "", name.upper())):
            for sfx in ("", " LTD", " LLP", " PLC"):
                k = db_norm_key(base + sfx)
                for row in norm_to_rows.get(k, ()):
                    cands[row["company_number"]] = row
        if len(cands) == 1:
            return next(iter(cands)), "EXACT_NAME"
        if len(cands) > 1 and postcode:
            pc_c = postcode.replace(" ", "")
            pch = [row for row in cands.values() if row["postcode"].replace(" ", "") == pc_c]
            if len(pch) == 1:
                return pch[0]["company_number"], "NAME_AND_POSTCODE"
        if not cands and prev_to_rows:
            pcands: dict[str, dict] = {}
            for base in (name, re.sub(r"^THE\s+", "", name.upper())):
                for sfx in ("", " LTD", " LLP", " PLC"):
                    k = db_norm_key(base + sfx)
                    for row in prev_to_rows.get(k, ()):
                        pcands[row["company_number"]] = row
            if len(pcands) == 1:
                return next(iter(pcands)), "PREV_NAME"
        return None, ""

    # link ted records
    ted_vat_added = 0
    ted_dom_added = 0
    for r in ted_recs:
        cn = r["crn"] if (r["crn"] and r["crn"] in ch_by_crn) else None
        lmode = "TED_EXPLICIT_CRN" if cn else ""
        if cn is None:
            cn, nmode = _match_by_name(r["name"], r["postcode"])
            if cn:
                lmode = f"TED_{nmode}"
        if not cn:
            continue
        if r["vat"] and cn not in existing_vat_crns and cn not in new_vat_rows:
            new_vat_rows[cn] = (r["vat"], r["name"], r["postcode"], lmode)
            ted_vat_added += 1
        if r["domain"] and cn not in new_domain_rows:
            new_domain_rows[cn] = (r["domain"], "ted_eforms_ogl")
            ted_dom_added += 1

    # link wikidata p3608 vats
    wd_vat_added = 0
    for r in wd_vats:
        cn = r["crn"]
        if cn not in ch_by_crn:
            continue
        if cn not in existing_vat_crns and cn not in new_vat_rows:
            new_vat_rows[cn] = (r["vat"], ch_by_crn[cn]["company_name"], "", "WIKIDATA_P3608")
            wd_vat_added += 1
        if r["domain"] and cn not in new_domain_rows:
            new_domain_rows[cn] = (r["domain"], "wikidata_p2622")

    # link ror cc0 domains
    ror_dom_added = 0
    for org in ror_orgs:
        cn = qid_to_crn.get(org["wikidata_qid"]) if org["wikidata_qid"] else None
        if cn and cn not in ch_by_crn:
            cn = None
        if not cn:
            for nm in org["names"][:2]:
                cn, _ = _match_by_name(nm, "")
                if cn:
                    break
        if cn and cn not in new_domain_rows:
            new_domain_rows[cn] = (org["domain"], "ror_cc0")
            ror_dom_added += 1

    # save into sqlite without overwriting existing peppol/charity entries
    cur_v = con.executemany(
        "INSERT OR IGNORE INTO peppol_vats VALUES (?, ?, ?, ?, ?)",
        [(cn, v[0], v[1], v[2], v[3]) for cn, v in new_vat_rows.items()],
    )
    v_inserted = cur_v.rowcount
    cur_d = con.executemany(
        "INSERT OR IGNORE INTO domain_bridges VALUES (?, ?, ?)",
        [(cn, d[0], d[1]) for cn, d in new_domain_rows.items()],
    )
    d_inserted = cur_d.rowcount
    con.commit()

    total_vat_rows = con.execute("SELECT COUNT(*) FROM peppol_vats").fetchone()[0]
    total_bridge_rows = con.execute("SELECT COUNT(*) FROM domain_bridges b JOIN companies c ON b.company_number = c.company_number").fetchone()[0]
    by_vat_method = dict(con.execute("SELECT link_method, COUNT(*) FROM peppol_vats GROUP BY link_method").fetchall())
    by_dom_source = dict(con.execute("SELECT b.source, COUNT(*) FROM domain_bridges b JOIN companies c ON b.company_number = c.company_number GROUP BY b.source").fetchall())

    # refresh sample caches
    s150_crns = set()
    if SAMPLE_150_CSV.exists():
        with SAMPLE_150_CSV.open() as f:
            s150_crns = {r["company_number"] for r in csv.DictReader(f)}
    fts60_crns = set()
    if FTS_60_JSON.exists():
        fts60_crns = {x["rec"]["company_number"] for x in json.loads(FTS_60_JSON.read_text())}

    exp_b_hits = {}
    exp_c_hits = {}
    for row in con.execute("SELECT company_number, vat, peppol_name, peppol_geo, link_method FROM peppol_vats").fetchall():
        cn = row["company_number"]
        if cn in s150_crns:
            exp_b_hits[cn] = [row["vat"], row["peppol_name"], row["peppol_geo"], row["link_method"]]
        if cn in fts60_crns:
            exp_c_hits[cn] = [row["vat"], row["peppol_name"], row["peppol_geo"], row["link_method"]]

    if PEPPOL_SUMMARY_PATH.exists():
        ps = json.loads(PEPPOL_SUMMARY_PATH.read_text())
        ps["total_active_ch_companies_in_registry_vats_table"] = total_vat_rows
        ps["registry_vat_link_methods"] = by_vat_method
        ps["exp_b_150_peppol_hits"] = exp_b_hits
        ps["exp_c_60_peppol_hits"] = exp_c_hits
        PEPPOL_SUMMARY_PATH.write_text(json.dumps(ps, indent=2))

    # check up to 4 net-new ted/wikidata vats on hmrc
    audit_pool = [
        (cn, v[0], v[1], v[3])
        for cn, v in sorted(new_vat_rows.items())
        if v[3].startswith(("TED_", "WIKIDATA_"))
    ]
    rng = random.Random(20261129)
    picked = rng.sample(audit_pool, min(4, len(audit_pool)))
    ch_audit = lookup_ch_by_crns([p[0] for p in picked])
    verifier = HMRCVerifier(delay_sec=2.2, max_retries_on_429=0)
    audit_rows = []
    for cn, vat9, pname, lmode in picked:
        try:
            hrec = verifier.verify(vat9)
        except HMRCBlockedError:
            break
        res = resolve_entity_match(
            ch_audit[cn],
            hrec,
            crn_on_page=is_explicit_crn_registry_method(lmode),
        )
        audit_rows.append({
            "company_number": cn,
            "ch_name": ch_audit[cn]["company_name"],
            "source_method": lmode,
            "vat": vat9,
            "hmrc_valid": hrec["valid"],
            "hmrc_name": hrec.get("hmrc_name"),
            "match_class": res["match_class"],
            "is_positive_assignment": res["is_positive_assignment"],
        })

    # update open_domain_bridge_sample.json
    if OPEN_BRIDGE_SAMPLE_PATH.exists():
        ob = json.loads(OPEN_BRIDGE_SAMPLE_PATH.read_text())
        total_db = con.execute("SELECT COUNT(*) FROM domain_bridges").fetchone()[0]
        ob["total_bridge_mappings"] = total_db
        ob["active_ch_matched"] = total_bridge_rows
        ob["active_by_source"] = by_dom_source
        OPEN_BRIDGE_SAMPLE_PATH.write_text(json.dumps(ob, indent=2))

    con.close()
    summary = {
        "ted_records_parsed": len(ted_recs),
        "wikidata_vat_records_parsed": len(wd_vats),
        "ror_uk_orgs_parsed": len(ror_orgs),
        "net_new_vats_inserted": v_inserted,
        "ted_vats_added": ted_vat_added,
        "wikidata_vats_added": wd_vat_added,
        "net_new_domains_inserted": d_inserted,
        "ted_domains_seen": ted_dom_added,
        "ror_domains_seen": ror_dom_added,
        "total_active_ch_companies_with_registry_vat": total_vat_rows,
        "vat_registry_breakdown": by_vat_method,
        "total_active_ch_companies_with_domain_bridge": total_bridge_rows,
        "domain_bridge_breakdown": by_dom_source,
        "exp_b_registry_hits": len(exp_b_hits),
        "exp_c_registry_hits": exp_c_hits,
        "hmrc_audit_net_new": audit_rows,
        "elapsed_sec": round(time.time() - t0, 2),
    }
    OUT_SUMMARY.write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

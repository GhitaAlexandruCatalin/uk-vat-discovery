"""experiment a: supply-side audit of one common crawl wet shard (cc-main-2026-43)."""

from __future__ import annotations

from collections import Counter
import csv
import gzip
import io
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlparse
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    HMRCBlockedError,
    HMRCVerifier,
    extract_candidates_from_text,
    extract_postcode,
    lookup_ch_by_crns,
    lookup_ch_by_hmrc_name,
    normalize_crn,
    resolve_entity_match,
)

WET_PATH = Path("research/raw/cc_sample_00000.warc.wet.gz")
CH_ZIP_PATH = Path("research/raw/BasicCompanyDataAsOneFile-2026-11-01.zip")
NON_ACTIVE_CACHE = Path("data/cache/ch_non_active_cache.json")
OUT_JSON = Path("data/results/exp_a_common_crawl_audit.json")
OUT_CSV = Path("data/results/exp_a_common_crawl_records.csv")


def registered_domain(host: str) -> str:
    h = host.lower().split(":")[0].strip(".")
    if h.startswith("www."):
        h = h[4:]
    parts = h.split(".")
    if len(parts) >= 3 and parts[-1] == "uk" and parts[-2] in {"co", "org", "ltd", "plc", "me", "net", "ac", "gov", "sch"}:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return h


def iter_wet_records(path: Path):
    raw = gzip.open(path, "rt", encoding="utf-8", errors="replace").read()
    for rec in raw.split("WARC/1.")[1:]:
        sep = "\r\n\r\n"
        hdr_end = rec.find(sep)
        if hdr_end == -1:
            sep = "\n\n"
            hdr_end = rec.find(sep)
            if hdr_end == -1:
                continue
        hdr = rec[:hdr_end]
        if "WARC-Type: conversion" not in hdr:
            continue
        u0 = hdr.find("WARC-Target-URI:")
        if u0 == -1:
            continue
        u1 = hdr.find("\n", u0)
        url = hdr[u0 + 16 : (u1 if u1 != -1 else len(hdr))].strip()
        if url:
            yield url, rec[hdr_end + len(sep) :]


def lookup_non_active_in_zip(missing_crns: set[str]) -> dict[str, dict]:
    if not missing_crns:
        return {}
    cache: dict[str, dict | None] = {}
    if NON_ACTIVE_CACHE.exists():
        cache = json.loads(NON_ACTIVE_CACHE.read_text())

    to_scan = {c for c in missing_crns if c not in cache}
    if to_scan and CH_ZIP_PATH.exists():
        found_now: dict[str, dict] = {}
        with zipfile.ZipFile(CH_ZIP_PATH) as zf:
            with zf.open(zf.namelist()[0]) as raw:
                reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
                hdr = [h.strip() for h in next(reader)]
                idx = {h: i for i, h in enumerate(hdr)}
                i_num = idx["CompanyNumber"]
                i_name = idx["CompanyName"]
                i_stat = idx["CompanyStatus"]
                i_post = idx["RegAddress.PostCode"]
                i_addr1 = idx["RegAddress.AddressLine1"]
                i_acc = idx["Accounts.AccountCategory"]
                i_prev1 = idx["PreviousName_1.CompanyName"]
                for row in reader:
                    if len(row) <= i_prev1:
                        continue
                    cn = row[i_num].strip()
                    if cn in to_scan:
                        found_now[cn] = {
                            "company_number": cn,
                            "company_name": row[i_name].strip(),
                            "status": row[i_stat].strip(),
                            "postcode": row[i_post].strip().upper(),
                            "addr1": row[i_addr1].strip(),
                            "accounts_category": row[i_acc].strip(),
                            "prev_name1": row[i_prev1].strip(),
                        }
                        if len(found_now) == len(to_scan):
                            break
        for cn in to_scan:
            cache[cn] = found_now.get(cn)
        NON_ACTIVE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        NON_ACTIVE_CACHE.write_text(json.dumps(cache, indent=2))

    return {cn: cache[cn] for cn in missing_crns if cache.get(cn) is not None}


def main() -> None:
    t0 = time.time()
    total_pages = 0
    uk_pages = 0
    uk_hosts = set()
    uk_domains = set()

    # keyed by (reg_domain, vat9)
    pairs: dict[tuple[str, str], dict] = {}

    for url, text in iter_wet_records(WET_PATH):
        total_pages += 1
        scheme_pos = url.find("://")
        if scheme_pos == -1:
            continue
        rest = url[scheme_pos + 3 :]
        slash_pos = rest.find("/")
        host = (rest[:slash_pos] if slash_pos != -1 else rest).lower().split(":")[0]
        if not host:
            continue
        is_uk = host.endswith(".uk")
        if is_uk:
            reg_dom = registered_domain(host)
            uk_pages += 1
            uk_hosts.add(host)
            uk_domains.add(reg_dom)

        cands = extract_candidates_from_text(text, include_crn=False)
        vats = cands["vat_candidates"]
        if not vats:
            continue
        if not is_uk:
            reg_dom = registered_domain(host)
        # only parse crns and uk corroboration on pages that already have a vat hit
        cands = extract_candidates_from_text(text, include_crn=True)
        vats = cands["vat_candidates"]
        if not is_uk and not cands.get("has_uk_corroboration"):
            vats = [v for v in vats if any(m in ("explicit_gb", "eori_derived") for m in v["methods"])]
        if not vats:
            continue

        for vc in vats:
            key = (reg_dom, vc["vat"])
            if key not in pairs:
                pairs[key] = {
                    "reg_domain": reg_dom,
                    "is_uk_tld": is_uk,
                    "vat": vc["vat"],
                    "checksum_scheme": vc["scheme"],
                    "methods": list(vc["methods"]),
                    "sample_url": url,
                    "urls": [url],
                    "snippet": vc["snippet"],
                    "crns": set(cands["crn_candidates"]),
                    "legal_entity_names": set(cands.get("legal_entity_names", [])),
                    "page_postcodes": set(cands.get("page_postcodes", [])),
                }
            else:
                if url not in pairs[key]["urls"]:
                    pairs[key]["urls"].append(url)
                for m in vc["methods"]:
                    if m not in pairs[key]["methods"]:
                        pairs[key]["methods"].append(m)
                pairs[key]["crns"].update(cands["crn_candidates"])
                pairs[key]["legal_entity_names"].update(cands.get("legal_entity_names", []))
                pairs[key]["page_postcodes"].update(cands.get("page_postcodes", []))

    scan_elapsed_sec = round(time.time() - t0, 2)

    # batch lookup crns in sqlite (+ zip fallback for dissolved/non-active)
    all_crns = sorted({c for rec in pairs.values() for c in rec["crns"]})
    ch_map = lookup_ch_by_crns(all_crns)
    missing_crns = set(all_crns) - set(ch_map.keys())
    if missing_crns:
        ch_map.update(lookup_non_active_in_zip(missing_crns))

    cache_only = (os.environ.get("HMRC_CACHE_ONLY") == "1") or ("--offline-cache-only" in sys.argv)
    verifier = HMRCVerifier(delay_sec=2.5)
    records = []
    hmrc_valid_count = 0
    unverified_rate_limited_count = 0
    hmrc_blocked = cache_only
    link_modes = Counter()
    match_classes = Counter()
    methods_counter = Counter()

    for (reg_dom, vat9), rec in sorted(pairs.items()):
        hmrc_rec = verifier.cache.get(vat9)
        if hmrc_rec is None and not hmrc_blocked:
            try:
                hmrc_rec = verifier.verify(vat9)
            except HMRCBlockedError:
                hmrc_blocked = True
                hmrc_rec = None

        for m in rec["methods"]:
            methods_counter[m] += 1

        crns_list = sorted(rec["crns"])
        ch_candidates = [ch_map[c] for c in crns_list if c in ch_map]

        if hmrc_rec is None:
            unverified_rate_limited_count += 1
            if ch_candidates:
                best_ch = ch_candidates[0]
                link_mode = "PAGE_CRN_JOIN_UNVERIFIED_HMRC"
            else:
                best_ch = None
                link_mode = "UNVERIFIED_HMRC_RATE_LIMITED"
                for lname in sorted(rec.get("legal_entity_names", ())):
                    for pc in sorted(rec.get("page_postcodes", ())) or [""]:
                        rev = lookup_ch_by_hmrc_name(lname, pc)
                        if rev:
                            best_ch = rev[0]
                            link_mode = "PAGE_LEGAL_NAME_UNVERIFIED_HMRC"
                            break
                    if best_ch:
                        break
                if best_ch is None:
                    stem = reg_dom.split(".")[0].replace("-", " ")
                    if len(stem) >= 4:
                        for cand_stem in (f"{stem} LTD", f"{stem} LLP"):
                            rev = lookup_ch_by_hmrc_name(cand_stem, "")
                            if len(rev) == 1:
                                best_ch = rev[0]
                                link_mode = "PAGE_STEM_UNVERIFIED_HMRC"
                                break
            best_res = {
                "match_class": "UNVERIFIED_HMRC_RATE_LIMITED",
                "name_score": 0.0,
                "postcode_match": False,
                "outward_match": False,
                "hmrc_postcode": "",
                "is_positive_assignment": False,
            }
        else:
            if hmrc_rec["valid"]:
                hmrc_valid_count += 1

            if ch_candidates:
                # score each crn on page and pick best match
                scored = []
                for ch in ch_candidates:
                    res = resolve_entity_match(
                        ch,
                        hmrc_rec,
                        crn_on_page=True,
                        other_page_ch_records=ch_candidates,
                    )
                    scored.append((res["name_score"], res["is_positive_assignment"], ch, res))
                scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
                _, _, best_ch, best_res = scored[0]
                link_mode = "PAGE_CRN_JOIN"

                # if multi-crn page has a weak score, check exact hmrc name match in case of crn typo
                if len(ch_candidates) > 1 and best_res["name_score"] < 82 and hmrc_rec["valid"]:
                    rev_matches = lookup_ch_by_hmrc_name(
                        hmrc_rec.get("hmrc_name") or "",
                        extract_postcode(hmrc_rec.get("hmrc_address") or ""),
                    )
                    if rev_matches:
                        rev_res = resolve_entity_match(rev_matches[0], hmrc_rec, crn_on_page=False)
                        if rev_res["name_score"] >= 90 and rev_matches[0]["company_number"] not in {c["company_number"] for c in ch_candidates}:
                            best_ch = rev_matches[0]
                            best_res = rev_res
                            link_mode = "HMRC_OVERRIDE_PAGE_CRN_TYPO"
            elif hmrc_rec["valid"]:
                # reverse join hmrc name -> ch (with legal name, postcode, and domain stem fallbacks)
                rev_matches = lookup_ch_by_hmrc_name(
                    hmrc_rec.get("hmrc_name") or "",
                    extract_postcode(hmrc_rec.get("hmrc_address") or ""),
                )
                if not rev_matches and rec.get("legal_entity_names"):
                    for lname in sorted(rec["legal_entity_names"]):
                        for pc in sorted(rec.get("page_postcodes") or [""]):
                            rev_matches = lookup_ch_by_hmrc_name(lname, pc)
                            if rev_matches:
                                break
                        if rev_matches:
                            break
                if not rev_matches and rec.get("page_postcodes"):
                    for pc in sorted(rec["page_postcodes"]):
                        rev_matches = lookup_ch_by_hmrc_name(hmrc_rec.get("hmrc_name") or "", pc)
                        if rev_matches:
                            break
                if not rev_matches:
                    stem = reg_dom.split(".")[0].replace("-", " ")
                    for cand_stem in (f"{stem} LTD", f"{stem} LLP"):
                        stem_hits = lookup_ch_by_hmrc_name(cand_stem, "")
                        if stem_hits:
                            cand_res = resolve_entity_match(stem_hits[0], hmrc_rec, crn_on_page=False)
                            if cand_res["name_score"] >= 82:
                                rev_matches = stem_hits
                                break
                if rev_matches:
                    best_ch = rev_matches[0]
                    best_res = resolve_entity_match(best_ch, hmrc_rec, crn_on_page=False)
                    link_mode = "HMRC_REVERSE_CH_JOIN"
                else:
                    best_ch = None
                    best_res = {
                        "match_class": "UNMATCHED_NON_CH_OR_SOLE_TRADER",
                        "name_score": 0.0,
                        "postcode_match": False,
                        "outward_match": False,
                        "hmrc_postcode": extract_postcode(hmrc_rec.get("hmrc_address") or ""),
                        "is_positive_assignment": False,
                    }
                    link_mode = "HMRC_VALID_NO_CH_MATCH"
            else:
                best_ch = None
                best_res = {
                    "match_class": "HMRC_INVALID",
                    "name_score": 0.0,
                    "postcode_match": False,
                    "outward_match": False,
                    "hmrc_postcode": "",
                    "is_positive_assignment": False,
                }
                link_mode = "UNLINKED_HMRC_INVALID"

        link_modes[link_mode] += 1
        match_classes[best_res["match_class"]] += 1

        records.append({
            "reg_domain": reg_dom,
            "is_uk_tld": rec["is_uk_tld"],
            "sample_url": rec["sample_url"],
            "page_count": len(rec["urls"]),
            "vat": vat9,
            "checksum_scheme": rec["checksum_scheme"],
            "extraction_methods": ";".join(rec["methods"]),
            "page_crns": ";".join(crns_list),
            "link_mode": link_mode,
            "ch_number": best_ch["company_number"] if best_ch else "",
            "ch_name": best_ch["company_name"] if best_ch else "",
            "ch_status": best_ch.get("status", "Active") if best_ch else "",
            "ch_postcode": best_ch["postcode"] if best_ch else "",
            "hmrc_valid": hmrc_rec["valid"] if hmrc_rec is not None else None,
            "hmrc_name": (hmrc_rec.get("hmrc_name") or "") if hmrc_rec is not None else "",
            "hmrc_address": (hmrc_rec.get("hmrc_address") or "") if hmrc_rec is not None else "",
            "match_class": best_res["match_class"],
            "name_score": best_res["name_score"],
            "postcode_match": best_res["postcode_match"],
            "psc_verified": best_res.get("psc_verified", False),
            "psc_relationship": best_res.get("psc_relationship", ""),
            "confidence_score": best_res.get("confidence_score", 0.0),
            "quality_grade": best_res.get("quality_grade", "F_REJECTED"),
            "is_positive_assignment": best_res["is_positive_assignment"],
        })

    from src.vat_pipeline import audit_batch_cardinality
    card_audit = audit_batch_cardinality(records, crn_key="ch_number")
    quality_grades = Counter(r["quality_grade"] for r in records)

    # write csv output
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    if records:
        with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0].keys()))
            writer.writeheader()
            writer.writerows(records)

    unique_ch_linked = len({r["ch_number"] for r in records if r["is_positive_assignment"] and r["ch_number"]})
    verified_pairs_count = len(records) - unverified_rate_limited_count
    summary = {
        "wet_file": WET_PATH.name,
        "scan_elapsed_sec": scan_elapsed_sec,
        "elapsed_sec": round(time.time() - t0, 2),
        "total_pages_scanned": total_pages,
        "uk_pages": uk_pages,
        "uk_unique_hosts": len(uk_hosts),
        "uk_unique_domains": len(uk_domains),
        "unique_domain_vat_pairs": len(records),
        "hmrc_live_queries_this_run": verifier.live_queries,
        "hmrc_verified_pairs": verified_pairs_count,
        "unverified_rate_limited_pairs": unverified_rate_limited_count,
        "hmrc_valid_pairs": hmrc_valid_count,
        "hmrc_invalid_pairs": verified_pairs_count - hmrc_valid_count,
        "hmrc_validity_rate": round(hmrc_valid_count / verified_pairs_count, 4) if verified_pairs_count else 0.0,
        "positive_ch_assignments": sum(1 for r in records if r["is_positive_assignment"]),
        "unique_ch_companies_discovered": unique_ch_linked,
        "psc_verified_group_pairs": sum(1 for r in records if r.get("psc_verified") and r["is_positive_assignment"]),
        "cardinality_audit": card_audit,
        "quality_grades": dict(quality_grades),
        "link_modes": dict(link_modes),
        "match_classes": dict(match_classes),
        "extraction_methods_counts": dict(methods_counter),
        "records": records,
    }
    OUT_JSON.write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "records"}, indent=2))


if __name__ == "__main__":
    main()

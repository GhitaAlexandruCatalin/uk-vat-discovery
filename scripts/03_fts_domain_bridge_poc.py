"""experiment c: hop-2 discovery benchmark on n=60 find a tender suppliers with known domains."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import sys
import time
from typing import Any
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    HMRCBlockedError,
    HMRCVerifier,
    is_explicit_crn_registry_method,
    lookup_ch_by_crns,
    lookup_peppol_vats,
    normalize_crn,
    resolve_entity_match,
)
from src.web_discovery import (
    crawl_domain,
    evaluate_website_identity,
    generate_domain_candidates,
)

OUT_JSON = Path("data/results/exp_c_fts_domain_bridge.json")
OUT_CSV = Path("data/results/exp_c_fts_records.csv")
CRAWL_CACHE = Path("data/cache/fts_crawled_60.json")

FREE_OR_PLATFORM_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.co.uk",
    "live.com", "live.co.uk", "yahoo.com", "yahoo.co.uk", "btinternet.com",
    "aol.com", "icloud.com", "me.com", "sky.com", "virginmedia.com",
    "talktalk.net", "nhs.net", "protonmail.com", "mail.com",
    "bravosolution.co.uk", "jaggaer.com", "proactis.com", "in-tend.co.uk",
    "delta-esourcing.com", "eu-supply.com", "ariba.com",
}


def is_corporate_domain(dom: str) -> bool:
    d = dom.lower().strip()
    if not d or "." not in d:
        return False
    if d in FREE_OR_PLATFORM_DOMAINS:
        return False
    if d.endswith((".gov.uk", ".nhs.uk", ".ac.uk", ".police.uk", ".mod.uk")):
        return False
    return True


def collect_fts_suppliers(target_n: int = 60, max_pages: int = 6) -> list[dict]:
    url = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages?limit=100"
    candidates: dict[str, dict] = {}
    pages = 0

    while url and pages < max_pages and len(candidates) < target_n * 2:
        pages += 1
        req = urllib.request.Request(url, headers={"User-Agent": "VeridionResearch/1.0"})
        data = json.loads(urllib.request.urlopen(req, timeout=25).read().decode())
        for rel in data.get("releases", []):
            for p in rel.get("parties", []):
                if "supplier" not in p.get("roles", []):
                    continue
                ident = p.get("identifier", {})
                if ident.get("scheme") != "GB-COH":
                    continue
                crn = normalize_crn(ident.get("id") or "")
                if len(crn) != 8 or crn in candidates:
                    continue
                email = ((p.get("contactPoint") or {}).get("email") or "").strip()
                if "@" not in email:
                    continue
                dom = email.split("@")[-1].lower().strip().rstrip(".")
                if dom.startswith("www."):
                    dom = dom[4:]
                if not is_corporate_domain(dom):
                    continue
                candidates[crn] = {
                    "company_number": crn,
                    "fts_name": p.get("name", ""),
                    "email_domain": dom,
                }
        url = (data.get("links") or {}).get("next")

    ch_map = lookup_ch_by_crns(list(candidates.keys()))
    selected = []
    for crn, info in candidates.items():
        if crn in ch_map:
            row = dict(ch_map[crn])
            row["email_domain"] = info["email_domain"]
            row["fts_name"] = info["fts_name"]
            selected.append(row)
            if len(selected) >= target_n:
                break
    return selected


def main() -> None:
    t0 = time.time()
    crawled = None
    if CRAWL_CACHE.exists():
        cached = json.loads(CRAWL_CACHE.read_text())
        suppliers = [item["rec"] for item in cached]
        if cached and all(item.get("v2_crawled") for item in cached):
            crawled = cached
            tls_retry_indices = [
                i
                for i, item in enumerate(crawled)
                if not item["crawl"]["reachable"]
                and item["crawl"].get("error") in ("SSLError", "ConnectionError")
                and not item.get("tls13_v9_retried")
            ]
            if tls_retry_indices:
                print(
                    f"Retrying {len(tls_retry_indices)} SSL/Connection-failed FTS domains via TLS 1.3 fallback..."
                )
                for idx in tls_retry_indices:
                    rec = crawled[idx]["rec"]
                    dom = rec["email_domain"]
                    cr = crawl_domain(dom, max_subpages=6, max_pdfs=2, timeout_sec=6.0)
                    ident = (
                        evaluate_website_identity(rec, cr["combined_text"])
                        if cr["reachable"] and not cr["parked"]
                        else None
                    )
                    cr_light = {k: v for k, v in cr.items() if k not in ("combined_text", "page_texts")}
                    crawled[idx] = {
                        "v2_crawled": True,
                        "tls13_v9_retried": True,
                        "rec": rec,
                        "slug_matched": dom
                        in generate_domain_candidates(
                            rec["company_name"],
                            rec.get("prev_name1", ""),
                            rec.get("company_category", ""),
                        ),
                        "crawl": cr_light,
                        "identity": ident,
                    }
                CRAWL_CACHE.write_text(json.dumps(crawled, indent=2))
            print(f"Loaded {len(crawled)} v2-cached crawled FTS suppliers from {CRAWL_CACHE}")
        else:
            print(f"Loaded {len(suppliers)} FTS supplier records from {CRAWL_CACHE}; re-crawling with v2...")
    else:
        suppliers = collect_fts_suppliers(target_n=60, max_pages=8)
        print(f"Collected {len(suppliers)} active GB-COH FTS suppliers in {time.time() - t0:.1f}s")
        if len(suppliers) < 40:
            raise RuntimeError(f"Expected >= 40 suppliers from Find a Tender, got {len(suppliers)}")

    if crawled is None:
        crawled: list[Any] = [None] * len(suppliers)

        def _crawl_one(rec: dict) -> dict:
            dom = rec["email_domain"]
            cands = generate_domain_candidates(
                rec["company_name"],
                rec.get("prev_name1", ""),
                rec.get("company_category", ""),
            )
            slug_matched = dom in cands
            cr = crawl_domain(dom, max_subpages=6, max_pdfs=2, timeout_sec=6.0)
            ident = evaluate_website_identity(rec, cr["combined_text"]) if cr["reachable"] and not cr["parked"] else None
            # drop full page text before saving cache
            cr_light = {k: v for k, v in cr.items() if k not in ("combined_text", "page_texts")}
            return {"v2_crawled": True, "tls13_v9_retried": True, "rec": rec, "slug_matched": slug_matched, "crawl": cr_light, "identity": ident}

        with ThreadPoolExecutor(max_workers=16) as ex:
            fut_idx = {ex.submit(_crawl_one, s): i for i, s in enumerate(suppliers)}
            for fut in as_completed(fut_idx):
                crawled[fut_idx[fut]] = fut.result()

        CRAWL_CACHE.parent.mkdir(parents=True, exist_ok=True)
        CRAWL_CACHE.write_text(json.dumps(crawled, indent=2))

    registry_map = lookup_peppol_vats([item["rec"]["company_number"] for item in crawled])
    verifier = HMRCVerifier(delay_sec=2.2)
    rows = []
    stats = Counter()
    hmrc_blocked = False

    for item in crawled:
        rec = item["rec"]
        cr = item["crawl"]
        ident = item["identity"]
        stats["total"] += 1
        if item["slug_matched"]:
            stats["slug_would_guess"] += 1
        reachable = bool(cr and cr["reachable"] and not cr["parked"])
        if reachable:
            stats["reachable"] += 1
        if ident and ident["identity_verified"]:
            stats["identity_verified"] += 1
        if cr and cr["pdfs_fetched"] > 0:
            stats["has_pdf_fetched"] += 1

        raw_vat_cands = ident["vat_candidates"] if ident else []
        if raw_vat_cands:
            stats["has_checksum_vat"] += 1
        prio_order = {"explicit_gb": 3, "eori_derived": 2, "vat_context": 1}
        vat_cands = sorted(
            raw_vat_cands,
            key=lambda vc: prio_order.get(vc["method"], 0),
            reverse=True,
        )[:2]

        other_ch = lookup_ch_by_crns(ident["conflicting_crns"]) if ident and ident["conflicting_crns"] else {}
        other_list = list(other_ch.values())

        verified = []
        unverified_rate_limited = False
        for vc in vat_cands:
            hmrc_rec = verifier.cache.get(vc["vat"])
            if hmrc_rec is None and not hmrc_blocked:
                try:
                    hmrc_rec = verifier.verify(vc["vat"])
                except HMRCBlockedError:
                    hmrc_blocked = True
                    hmrc_rec = None
            if hmrc_rec is None:
                unverified_rate_limited = True
                verified.append({
                    "vat": vc["vat"],
                    "method": vc["method"],
                    "hmrc_valid": None,
                    "hmrc_name": None,
                    "match_class": "UNVERIFIED_HMRC_RATE_LIMITED",
                    "name_score": 0.0,
                    "postcode_match": False,
                    "is_positive_assignment": False,
                })
                continue
            res = resolve_entity_match(
                rec,
                hmrc_rec,
                crn_on_page=bool(ident and ident["crn_on_page"]),
                postcode_on_page=bool(ident and ident["postcode_on_page"]),
                other_page_ch_records=other_list,
            )
            verified.append({
                "vat": vc["vat"],
                "method": vc["method"],
                "hmrc_valid": hmrc_rec["valid"],
                "hmrc_name": hmrc_rec.get("hmrc_name"),
                "match_class": res["match_class"],
                "name_score": res["name_score"],
                "postcode_match": res["postcode_match"],
                "psc_verified": res.get("psc_verified", False),
                "psc_relationship": res.get("psc_relationship", ""),
                "confidence_score": res.get("confidence_score", 0.0),
                "quality_grade": res.get("quality_grade", "F_REJECTED"),
                "is_positive_assignment": res["is_positive_assignment"],
            })

        positives = [v for v in verified if v["hmrc_valid"] is True and v["is_positive_assignment"]]
        if any(v["hmrc_valid"] is True for v in verified):
            stats["hmrc_valid_any"] += 1
        if positives:
            stats["verified_positive"] += 1
            stats[f"match_class_{positives[0]['match_class']}"] += 1
            stats[f"grade_{positives[0]['quality_grade']}"] += 1
            if positives[0].get("psc_verified"):
                stats["psc_verified_group_hits"] += 1
            if positives[0]["method"] == "eori_derived":
                stats["eori_derived_positive"] += 1
        elif unverified_rate_limited:
            stats["unverified_rate_limited"] += 1
            if ident and ident["identity_tier"] == "TIER1_CRN":
                stats["unverified_rate_limited_tier1_crn"] += 1
        elif verified:
            stats[f"rejected_{verified[0]['match_class']}"] += 1
            if verified[0].get("psc_verified"):
                stats["psc_verified_ambiguous_siblings"] += 1
        elif reachable:
            stats["reachable_no_vat_on_site"] += 1

        chosen = positives[0] if positives else (verified[0] if verified else None)
        reg_hit = None
        reg_info = registry_map.get(rec["company_number"])
        if reg_info:
            r_vat = reg_info["vat"]
            r_hmrc = verifier.cache.get(r_vat)
            if r_hmrc is None and not hmrc_blocked:
                try:
                    r_hmrc = verifier.verify(r_vat)
                except HMRCBlockedError:
                    hmrc_blocked = True
                    r_hmrc = None
            if r_hmrc is not None:
                stats["registry_candidates"] += 1
                if r_hmrc["valid"]:
                    r_res = resolve_entity_match(
                        rec,
                        r_hmrc,
                        crn_on_page=is_explicit_crn_registry_method(reg_info["link_method"]),
                    )
                    if r_res["is_positive_assignment"]:
                        stats["registry_verified_positive"] += 1
                        reg_hit = {
                            "vat": r_vat,
                            "method": f"registry:{reg_info['link_method'].lower()}",
                            "hmrc_valid": True,
                            "hmrc_name": r_hmrc.get("hmrc_name"),
                            "match_class": r_res["match_class"],
                            "name_score": r_res["name_score"],
                            "psc_verified": r_res.get("psc_verified", False),
                            "psc_relationship": r_res.get("psc_relationship", ""),
                            "confidence_score": r_res.get("confidence_score", 0.9),
                            "quality_grade": r_res.get("quality_grade", "B_CORROBORATED"),
                            "is_positive_assignment": True,
                        }
                else:
                    stats["registry_hmrc_invalid"] += 1

        combined_hit = positives[0] if positives else reg_hit
        if combined_hit:
            stats["combined_verified_positive"] += 1
        final_chosen = combined_hit if combined_hit else chosen
        rows.append({
            "company_number": rec["company_number"],
            "company_name": rec["company_name"],
            "accounts_category": rec["accounts_category"],
            "postcode": rec["postcode"],
            "email_domain": rec["email_domain"],
            "slug_would_guess": item["slug_matched"],
            "reachable": reachable,
            "final_url": cr["final_url"] if cr else "",
            "pages_fetched": len(cr["pages_fetched"]) if cr else 0,
            "pdfs_fetched": cr["pdfs_fetched"] if cr else 0,
            "identity_tier": ident["identity_tier"] if ident else "UNREACHABLE",
            "vat_candidates_count": len(verified) + (1 if reg_info else 0),
            "chosen_vat": final_chosen["vat"] if final_chosen else "",
            "chosen_method": final_chosen["method"] if final_chosen else "",
            "hmrc_valid": final_chosen["hmrc_valid"] if final_chosen else "",
            "hmrc_name": (final_chosen["hmrc_name"] or "") if final_chosen else "",
            "match_class": final_chosen["match_class"] if final_chosen else "",
            "name_score": final_chosen["name_score"] if final_chosen else 0.0,
            "psc_verified": final_chosen.get("psc_verified", False) if final_chosen else False,
            "psc_relationship": final_chosen.get("psc_relationship", "") if final_chosen else "",
            "confidence_score": final_chosen.get("confidence_score", 0.0) if final_chosen else 0.0,
            "quality_grade": final_chosen.get("quality_grade", "") if final_chosen else "",
            "verified_positive": bool(positives),
            "combined_verified_positive": bool(combined_hit),
        })

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    verified_cohort_n = stats["total"] - stats["unverified_rate_limited"]
    summary = {
        "sample_size": len(suppliers),
        "hmrc_mode": "live_hmrc_verified" if stats["unverified_rate_limited"] == 0 else "partial_hmrc_rate_limited",
        "elapsed_sec": round(time.time() - t0, 2),
        "hmrc_live_queries_this_run": verifier.live_queries,
        "hmrc_verified_cohort_size": verified_cohort_n,
        "stats": dict(stats),
        "rates": {
            "slug_guess_rate": round(stats["slug_would_guess"] / stats["total"], 4),
            "reachable_rate": round(stats["reachable"] / stats["total"], 4),
            "identity_verified_rate": round(stats["identity_verified"] / stats["total"], 4),
            "checksum_vat_rate_total": round(stats["has_checksum_vat"] / stats["total"], 4),
            "checksum_vat_rate_given_reachable": round(stats["has_checksum_vat"] / stats["reachable"], 4) if stats["reachable"] else 0.0,
            "vat_yield_verified_cohort": round(stats["verified_positive"] / verified_cohort_n, 4) if verified_cohort_n else 0.0,
            "vat_yield_total_lower_bound": round(stats["verified_positive"] / stats["total"], 4),
            "vat_yield_given_reachable_lower_bound": round(stats["verified_positive"] / stats["reachable"], 4) if stats["reachable"] else 0.0,
            "combined_yield_total": round(stats["combined_verified_positive"] / stats["total"], 4),
        },
        "records": rows,
    }
    OUT_JSON.write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "records"}, indent=2))


if __name__ == "__main__":
    main()

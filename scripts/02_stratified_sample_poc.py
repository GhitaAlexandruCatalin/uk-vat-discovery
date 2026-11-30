"""experiment b: stratified poc on n=150 uk companies from companies house."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import random
import sqlite3
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    HMRCBlockedError,
    HMRCVerifier,
    extract_candidates_from_text,
    is_explicit_crn_registry_method,
    lookup_ch_by_crns,
    lookup_domain_bridge,
    resolve_entity_match,
)
from src.web_discovery import (
    check_dns,
    crawl_domain,
    evaluate_website_identity,
    generate_domain_candidates,
)

DB_PATH = Path("research/raw/ch_active.sqlite")
SAMPLE_CSV = Path("data/samples/ch_stratified_sample_150.csv")
OUT_JSON = Path("data/results/exp_b_stratified_poc.json")
OUT_CSV = Path("data/results/exp_b_stratified_records.csv")

SEED = 20261122
BASE_WHERE = "postcode != '' AND substr(company_number, 1, 2) NOT IN ('FC','OE','BR','SF','NF','GE')"

STRATA = [
    (
        "S1_LARGE_GROUP_FULL",
        "accounts_category IN ('FULL', 'GROUP', 'MEDIUM', 'AUDIT EXEMPTION SUBSIDIARY', 'AUDITED ABRIDGED', 'FILING EXEMPTION SUBSIDIARY')",
        30,
    ),
    (
        "S2_SME_SMALL_ABRIDGED",
        "accounts_category IN ('SMALL', 'UNAUDITED ABRIDGED', 'TOTAL EXEMPTION SMALL')",
        30,
    ),
    (
        "S3_SME_TOTAL_EXEMPTION",
        "accounts_category = 'TOTAL EXEMPTION FULL'",
        30,
    ),
    (
        "S4_MICRO_ENTITY",
        "accounts_category = 'MICRO ENTITY'",
        30,
    ),
    (
        "S5_DORMANT_OR_NEW",
        "accounts_category IN ('DORMANT', 'NO ACCOUNTS FILED')",
        30,
    ),
]


def draw_stratified_sample() -> tuple[list[dict], dict[str, int]]:
    if SAMPLE_CSV.exists() and OUT_JSON.exists():
        try:
            prev_pop = json.loads(OUT_JSON.read_text()).get("population_counts")
            if prev_pop:
                with SAMPLE_CSV.open(newline="", encoding="utf-8") as f:
                    cached_sample = list(csv.DictReader(f))
                if len(cached_sample) == 150:
                    return cached_sample, prev_pop
        except Exception:
            pass
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    rng = random.Random(SEED)
    sample: list[dict] = []
    pop_counts: dict[str, int] = {}

    for stratum_name, cond, n_draw in STRATA:
        if stratum_name == "S5_DORMANT_OR_NEW":
            # 15 dormant + 15 no accounts filed, keeping combined population count
            rows_d = [
                dict(r)
                for r in con.execute(
                    f"SELECT * FROM companies WHERE {BASE_WHERE} AND accounts_category = 'DORMANT' ORDER BY company_number"
                ).fetchall()
            ]
            rows_n = [
                dict(r)
                for r in con.execute(
                    f"SELECT * FROM companies WHERE {BASE_WHERE} AND accounts_category = 'NO ACCOUNTS FILED' ORDER BY company_number"
                ).fetchall()
            ]
            pop_counts[stratum_name] = len(rows_d) + len(rows_n)
            pop_counts["S5a_DORMANT"] = len(rows_d)
            pop_counts["S5b_NO_ACCOUNTS_FILED"] = len(rows_n)
            chosen = rng.sample(rows_d, 15) + rng.sample(rows_n, 15)
        else:
            rows = [
                dict(r)
                for r in con.execute(
                    f"SELECT * FROM companies WHERE {BASE_WHERE} AND {cond} ORDER BY company_number"
                ).fetchall()
            ]
            pop_counts[stratum_name] = len(rows)
            chosen = rng.sample(rows, n_draw)

        for r in chosen:
            r["stratum"] = stratum_name
            sample.append(r)

    con.close()
    SAMPLE_CSV.parent.mkdir(parents=True, exist_ok=True)
    with SAMPLE_CSV.open("w", newline="", encoding="utf-8") as f:
        fields = ["stratum"] + [k for k in sample[0].keys() if k != "stratum"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(sample)
    return sample, pop_counts


def process_company_crawl(rec: dict) -> dict:
    bridge_map = lookup_domain_bridge([rec["company_number"]])
    cands: list[str] = []
    if rec["company_number"] in bridge_map:
        cands.append(bridge_map[rec["company_number"]]["domain"])
    for slug in generate_domain_candidates(
        rec["company_name"],
        rec.get("prev_name1", ""),
        rec.get("company_category", ""),
    ):
        if slug not in cands:
            cands.append(slug)
    dns_hits = []
    for c in cands:
        resolved = check_dns(c)
        if resolved:
            dns_hits.append((c, resolved))
        if len(dns_hits) >= 4:
            break

    if not dns_hits:
        return {
            "company": rec,
            "candidates": cands,
            "dns_hits": [],
            "crawl": None,
            "identity": None,
        }

    # crawl first non-parked reachable candidate, fallback to next if needed
    best_crawl = None
    best_ident = None
    chosen_domain = None
    for orig_dom, host in dns_hits:
        cr = crawl_domain(host, max_subpages=6, max_pdfs=2, timeout_sec=5.5)
        if cr["reachable"] and not cr["parked"]:
            ident = evaluate_website_identity(rec, cr["combined_text"])
            best_crawl = cr
            best_ident = ident
            chosen_domain = orig_dom
            if ident["identity_verified"]:
                break
        elif best_crawl is None:
            best_crawl = cr
            chosen_domain = orig_dom

    return {
        "company": rec,
        "candidates": cands,
        "dns_hits": [d[0] for d in dns_hits],
        "chosen_domain": chosen_domain,
        "crawl": best_crawl,
        "identity": best_ident,
    }


def main() -> None:
    t0 = time.time()
    sample, pop_counts = draw_stratified_sample()
    print(f"Drew {len(sample)} stratified companies in {time.time() - t0:.1f}s")
    print("Population stratum sizes:", pop_counts)

    t_crawl = time.time()
    crawled_results: list[Any] = [None] * len(sample)
    with ThreadPoolExecutor(max_workers=16) as ex:
        fut_to_idx = {ex.submit(process_company_crawl, rec): i for i, rec in enumerate(sample)}
        for fut in as_completed(fut_to_idx):
            idx = fut_to_idx[fut]
            crawled_results[idx] = fut.result()
    print(f"DNS + HTTP crawl finished in {time.time() - t_crawl:.1f}s")

    from src.vat_pipeline import lookup_peppol_vats
    peppol_map = lookup_peppol_vats([r["company_number"] for r in sample])

    verifier = HMRCVerifier(delay_sec=2.2)
    final_rows = []
    stratum_stats: dict[str, Counter] = {s[0]: Counter() for s in STRATA}
    hmrc_blocked = False

    for item in crawled_results:
        rec = item["company"]
        st = rec["stratum"]
        sc = stratum_stats[st]
        sc["sample_n"] += 1

        cr = item["crawl"]
        ident = item["identity"]
        dns_ok = bool(item["dns_hits"])
        reachable = bool(cr and cr["reachable"] and not cr["parked"])
        parked = bool(cr and cr["parked"])
        if dns_ok:
            sc["dns_resolved"] += 1
        if parked:
            sc["parked"] += 1
        if reachable:
            sc["reachable_non_parked"] += 1

        identity_tier = ident["identity_tier"] if ident else ("PARKED" if parked else "NO_SITE")
        identity_ok = bool(ident and ident["identity_verified"])
        if identity_ok:
            sc["identity_verified"] += 1
        if ident:
            sc[f"tier_{identity_tier}"] += 1

        vat_cands = ident["vat_candidates"] if ident else []
        if vat_cands:
            sc["has_checksum_vat_cand"] += 1

        # check all candidate vats against hmrc, even on collisions, so we can measure naive fp rate
        verified_cands = []
        other_ch = lookup_ch_by_crns(ident["conflicting_crns"]) if ident and ident["conflicting_crns"] else {}
        other_ch_list = list(other_ch.values())

        for vc in vat_cands:
            hmrc_rec = verifier.cache.get(vc["vat"])
            if hmrc_rec is None and not hmrc_blocked:
                try:
                    hmrc_rec = verifier.verify(vc["vat"])
                except HMRCBlockedError:
                    hmrc_blocked = True
                    hmrc_rec = None
            if hmrc_rec is None:
                sc["unverified_rate_limited"] += 1
                verified_cands.append({
                    "vat": vc["vat"],
                    "method": vc["method"],
                    "scheme": vc["scheme"],
                    "hmrc_valid": None,
                    "hmrc_name": None,
                    "hmrc_address": None,
                    "match_class": "UNVERIFIED_HMRC_RATE_LIMITED",
                    "name_score": 0.0,
                    "postcode_match": False,
                    "quality_grade": "F_REJECTED",
                    "is_positive_assignment": False,
                })
                continue
            res = resolve_entity_match(
                rec,
                hmrc_rec,
                crn_on_page=bool(ident and ident["crn_on_page"]),
                postcode_on_page=bool(ident and ident["postcode_on_page"]),
                other_page_ch_records=other_ch_list,
            )
            verified_cands.append({
                "vat": vc["vat"],
                "method": vc["method"],
                "scheme": vc["scheme"],
                "hmrc_valid": hmrc_rec["valid"],
                "hmrc_name": hmrc_rec.get("hmrc_name"),
                "hmrc_address": hmrc_rec.get("hmrc_address"),
                "match_class": res["match_class"],
                "name_score": res["name_score"],
                "postcode_match": res["postcode_match"],
                "quality_grade": res.get("quality_grade", "F_REJECTED"),
                "is_positive_assignment": res["is_positive_assignment"],
            })

        any_hmrc_valid = any(v["hmrc_valid"] is True for v in verified_cands)
        if any_hmrc_valid:
            sc["any_hmrc_valid_raw"] += 1

        # naive baseline: first hmrc-valid vat on site without identity gate
        naive_valid = [v for v in verified_cands if v["hmrc_valid"] is True]
        gated_positives = [
            v for v in verified_cands
            if v["hmrc_valid"] is True and identity_ok and v["is_positive_assignment"]
        ]
        ungated_exact_hmrc = [
            v for v in verified_cands
            if v["hmrc_valid"] is True and v["match_class"] in ("EXACT_MATCH", "ACCOUNTANT_CO_MATCH")
        ]

        naive_fp = bool(naive_valid and not gated_positives and not ungated_exact_hmrc)
        if naive_fp:
            sc["naive_false_positives"] += 1
        if gated_positives:
            sc["verified_positive_vat"] += 1

        # check openpeppol / registry index
        peppol_positive = None
        pinfo = peppol_map.get(rec["company_number"])
        if pinfo:
            p_vat = pinfo["vat"]
            p_hmrc = verifier.cache.get(p_vat)
            if p_hmrc is None and not hmrc_blocked:
                try:
                    p_hmrc = verifier.verify(p_vat)
                except HMRCBlockedError:
                    hmrc_blocked = True
                    p_hmrc = None
            if p_hmrc and p_hmrc["valid"]:
                p_res = resolve_entity_match(
                    rec,
                    p_hmrc,
                    crn_on_page=is_explicit_crn_registry_method(pinfo["link_method"]),
                )
                if p_res["is_positive_assignment"]:
                    peppol_positive = {
                        "vat": p_vat,
                        "method": f"peppol_directory:{pinfo['link_method'].lower()}",
                        "scheme": "peppol_9932",
                        "hmrc_valid": True,
                        "hmrc_name": p_hmrc.get("hmrc_name"),
                        "hmrc_address": p_hmrc.get("hmrc_address"),
                        "match_class": p_res["match_class"],
                        "name_score": p_res["name_score"],
                        "postcode_match": p_res["postcode_match"],
                        "quality_grade": p_res.get("quality_grade", "A_EXACT_STATUTORY"),
                        "is_positive_assignment": True,
                    }
                    sc["peppol_verified_vat"] += 1

        combined_pos = gated_positives[0] if gated_positives else peppol_positive
        if combined_pos:
            sc["combined_verified_vat"] += 1

        if any(v["method"] == "eori_derived" and v["hmrc_valid"] is True for v in verified_cands):
            sc["eori_derived_valid"] += 1
        if cr and cr["pdfs_fetched"] > 0:
            sc["pdfs_fetched_companies"] += 1

        chosen_vat = (
            combined_pos
            if combined_pos
            else (naive_valid[0] if naive_valid else (verified_cands[0] if verified_cands else None))
        )
        final_rows.append({
            "stratum": st,
            "company_number": rec["company_number"],
            "company_name": rec["company_name"],
            "accounts_category": rec["accounts_category"],
            "postcode": rec["postcode"],
            "sic1": rec["SIC1"] if "SIC1" in rec else rec.get("sic1", ""),
            "dns_resolved": dns_ok,
            "chosen_domain": item.get("chosen_domain") or "",
            "final_url": cr["final_url"] if cr else "",
            "pages_fetched": len(cr["pages_fetched"]) if cr else 0,
            "pdfs_fetched": cr["pdfs_fetched"] if cr else 0,
            "identity_tier": identity_tier,
            "identity_verified": identity_ok,
            "vat_candidates_count": len(verified_cands),
            "chosen_vat": chosen_vat["vat"] if chosen_vat else "",
            "chosen_method": chosen_vat["method"] if chosen_vat else "",
            "hmrc_valid": chosen_vat["hmrc_valid"] if chosen_vat else False,
            "hmrc_name": (chosen_vat["hmrc_name"] or "") if chosen_vat else "",
            "match_class": chosen_vat["match_class"] if chosen_vat else "",
            "name_score": chosen_vat["name_score"] if chosen_vat else 0.0,
            "gated_positive_web": bool(gated_positives),
            "peppol_positive": bool(peppol_positive),
            "combined_positive": bool(combined_pos),
            "naive_false_positive": naive_fp,
        })

    # horvitz-thompson weighted projections
    def _weighted_rate(strata_keys: list[str], metric: str) -> dict:
        tot_pop = sum(pop_counts[k] for k in strata_keys)
        est = sum(
            (pop_counts[k] / tot_pop) * (stratum_stats[k][metric] / stratum_stats[k]["sample_n"])
            for k in strata_keys
        )
        return {"population": tot_pop, "weighted_rate": round(est, 4), "estimated_companies": round(tot_pop * est)}

    all_keys = [s[0] for s in STRATA]
    trading_keys = ["S1_LARGE_GROUP_FULL", "S2_SME_SMALL_ABRIDGED", "S3_SME_TOTAL_EXEMPTION", "S4_MICRO_ENTITY"]
    sme_large_keys = ["S1_LARGE_GROUP_FULL", "S2_SME_SMALL_ABRIDGED", "S3_SME_TOTAL_EXEMPTION"]

    total_naive_hmrc_hits = sum(stratum_stats[k]["any_hmrc_valid_raw"] for k in all_keys)
    total_naive_fps = sum(stratum_stats[k]["naive_false_positives"] for k in all_keys)
    total_gated_pos = sum(stratum_stats[k]["verified_positive_vat"] for k in all_keys)
    total_peppol_pos = sum(stratum_stats[k]["peppol_verified_vat"] for k in all_keys)
    total_combined_pos = sum(stratum_stats[k]["combined_verified_vat"] for k in all_keys)

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(final_rows[0].keys()))
        w.writeheader()
        w.writerows(final_rows)

    summary = {
        "seed": SEED,
        "sample_size": len(sample),
        "elapsed_sec": round(time.time() - t0, 2),
        "hmrc_live_queries_this_run": verifier.live_queries,
        "population_counts": pop_counts,
        "stratum_breakdown": {k: dict(v) for k, v in stratum_stats.items()},
        "totals": {
            "dns_resolved": sum(stratum_stats[k]["dns_resolved"] for k in all_keys),
            "reachable_non_parked": sum(stratum_stats[k]["reachable_non_parked"] for k in all_keys),
            "identity_verified": sum(
                stratum_stats[k]["tier_TIER1_CRN"] + stratum_stats[k]["tier_TIER2_POSTCODE"] + stratum_stats[k]["tier_TIER3_NAME_TOWN"]
                for k in all_keys
            ),
            "identity_collisions": sum(stratum_stats[k]["tier_TIER4_COLLISION"] for k in all_keys),
            "checksum_vat_candidates": sum(stratum_stats[k]["has_checksum_vat_cand"] for k in all_keys),
            "naive_hmrc_valid_hits": total_naive_hmrc_hits,
            "naive_false_positives": total_naive_fps,
            "naive_false_positive_rate": round(total_naive_fps / total_naive_hmrc_hits, 4) if total_naive_hmrc_hits else 0.0,
            "gated_verified_positives_web": total_gated_pos,
            "peppol_verified_positives": total_peppol_pos,
            "combined_verified_positives": total_combined_pos,
            "unverified_rate_limited": sum(stratum_stats[k]["unverified_rate_limited"] for k in all_keys),
        },
        "horvitz_thompson_projections": {
            "all_uk_domiciled_active_web_only": _weighted_rate(all_keys, "verified_positive_vat"),
            "all_uk_domiciled_active_combined": _weighted_rate(all_keys, "combined_verified_vat"),
            "active_trading_excl_dormant_new_combined": _weighted_rate(trading_keys, "combined_verified_vat"),
            "sme_and_large_b2b_tiers_combined": _weighted_rate(sme_large_keys, "combined_verified_vat"),
            "all_uk_identity_verified_site_rate": _weighted_rate(all_keys, "identity_verified"),
            "all_uk_reachable_non_parked_rate": _weighted_rate(all_keys, "reachable_non_parked"),
        },
        "records": final_rows,
    }
    OUT_JSON.write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "records"}, indent=2))


if __name__ == "__main__":
    main()

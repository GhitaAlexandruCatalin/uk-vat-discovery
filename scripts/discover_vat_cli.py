"""cli for single-company or batch csv uk vat discovery and verification."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import sys
import urllib.request
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    HMRCBlockedError,
    HMRCVerifier,
    is_explicit_crn_registry_method,
    lookup_ch_by_crns,
    lookup_domain_bridge,
    lookup_peppol_vats,
    normalize_crn,
    resolve_entity_match,
)
from src.web_discovery import (
    check_dns,
    crawl_domain,
    evaluate_website_identity,
    generate_domain_candidates,
)

VIES_URL = "https://ec.europa.eu/taxation_customs/vies/rest-api/check-vat-number"


def query_vies_xi(vat9: str) -> dict[str, Any]:
    """check eu vies rest api under xi (northern ireland)."""
    payload = json.dumps({"countryCode": "XI", "vatNumber": vat9}).encode()
    req = urllib.request.Request(
        VIES_URL,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "VeridionResearch/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except Exception as exc:
        return {"valid": False, "error": str(exc)}


def _crawl_company_target(target: dict[str, Any]) -> dict[str, Any]:
    """resolve and crawl one company domain (explicit -> open bridge -> slug fallback)."""
    domain = (target.get("domain") or "").strip().lower()
    if domain.startswith(("http://", "https://")):
        domain = domain.split("://", 1)[1].split("/", 1)[0]
    if domain.startswith("www."):
        domain = domain[4:]

    bridge_dom = (target.get("_bridge_domain") or "").strip().lower()
    bridge_src = target.get("_bridge_source") or ""

    if domain:
        candidates = [(domain, "explicit_input")]
    else:
        candidates = []
        if bridge_dom:
            candidates.append((bridge_dom, f"open_bridge:{bridge_src}"))
        for slug in generate_domain_candidates(
            target.get("company_name", ""),
            target.get("prev_name1", ""),
            target.get("company_category", ""),
        ):
            if slug != bridge_dom:
                candidates.append((slug, "slug_guess"))

    dns_hosts = []
    for cand, src_label in candidates:
        resolved = check_dns(cand)
        if resolved:
            dns_hosts.append((cand, resolved, src_label))
        if len(dns_hosts) >= 4:
            break

    best_crawl = None
    best_ident = None
    chosen_domain = ""
    chosen_source = ""
    for orig_dom, host, src_label in dns_hosts:
        cr = crawl_domain(host, max_subpages=6, max_pdfs=2, timeout_sec=6.0)
        if cr["reachable"] and not cr["parked"]:
            ident = evaluate_website_identity(target, cr["combined_text"])
            best_crawl = cr
            best_ident = ident
            chosen_domain = orig_dom
            chosen_source = src_label
            if ident["identity_verified"] and ident["vat_candidates"]:
                break
            if ident["identity_verified"] and not domain:
                break
        elif best_crawl is None:
            best_crawl = cr
            chosen_domain = orig_dom
            chosen_source = src_label

    return {
        "target": target,
        "chosen_domain": chosen_domain,
        "domain_source": chosen_source,
        "crawl": best_crawl,
        "identity": best_ident,
    }


def enrich_batch(
    targets: list[dict[str, Any]],
    workers: int = 12,
    live_hmrc: bool = True,
    check_vies_xi: bool = False,
) -> list[dict[str, Any]]:
    """load open bridges/registries, crawl targets in parallel, and verify vat matches."""
    all_target_crns = [
        normalize_crn(t.get("company_number", ""))
        for t in targets
        if t.get("company_number")
    ]
    valid_target_crns = [c for c in all_target_crns if len(c) == 8]
    bridge_map = lookup_domain_bridge(valid_target_crns)
    peppol_map = lookup_peppol_vats(valid_target_crns)
    for t in targets:
        cn = normalize_crn(t.get("company_number", ""))
        if cn in bridge_map and not t.get("domain"):
            t["_bridge_domain"] = bridge_map[cn]["domain"]
            t["_bridge_source"] = bridge_map[cn]["source"]
        if cn in peppol_map:
            t["_peppol_info"] = peppol_map[cn]

    with ThreadPoolExecutor(max_workers=workers) as ex:
        crawled_items = list(ex.map(_crawl_company_target, targets))

    verifier = HMRCVerifier(delay_sec=2.2, max_retries_on_429=0)
    hmrc_blocked = not live_hmrc
    results: list[dict[str, Any]] = []

    for item in crawled_items:
        rec = item["target"]
        cr = item["crawl"]
        ident = item["identity"]
        vat_cands = list(ident["vat_candidates"]) if ident else []
        pinfo = rec.get("_peppol_info")
        if pinfo and all(vc["vat"] != pinfo["vat"] for vc in vat_cands):
            vat_cands.insert(0, {
                "vat": pinfo["vat"],
                "method": f"peppol_directory:{pinfo['link_method'].lower()}",
                "scheme": "peppol_9932",
            })
        other_ch = lookup_ch_by_crns(ident["conflicting_crns"]) if ident and ident["conflicting_crns"] else {}
        other_list = list(other_ch.values())

        best_row = {
            "company_number": rec.get("company_number", ""),
            "company_name": rec.get("company_name", ""),
            "postcode": rec.get("postcode", ""),
            "chosen_domain": item["chosen_domain"],
            "domain_source": item["domain_source"],
            "final_url": cr["final_url"] if cr else "",
            "pages_fetched": len(cr["pages_fetched"]) if cr else 0,
            "pdfs_fetched": cr["pdfs_fetched"] if cr else 0,
            "identity_tier": ident["identity_tier"] if ident else ("PARKED" if (cr and cr["parked"]) else "NO_SITE"),
            "identity_verified": bool(ident and ident["identity_verified"]),
            "shared_postcode_blocked": bool(ident and ident.get("shared_postcode_blocked")),
            "vat": "",
            "extraction_method": "",
            "hmrc_valid": None,
            "hmrc_name": "",
            "vies_xi_valid": None,
            "match_class": "",
            "name_score": 0.0,
            "psc_verified": False,
            "psc_relationship": "",
            "confidence_score": 0.0,
            "quality_grade": "",
            "verified_positive": False,
        }

        if not vat_cands:
            results.append(best_row)
            continue

        chosen_payload = None
        for vc in vat_cands[:3]:
            is_registry = str(vc["method"]).startswith(("peppol_directory:", "ted_eforms:", "wikidata:"))
            hmrc_rec = verifier.cache.get(vc["vat"])
            if hmrc_rec is None and not hmrc_blocked:
                try:
                    hmrc_rec = verifier.verify(vc["vat"])
                except HMRCBlockedError:
                    hmrc_blocked = True
                    hmrc_rec = None

            vies_valid = None
            if check_vies_xi and str(rec.get("company_number", "")).startswith("NI"):
                vies_res = query_vies_xi(vc["vat"])
                vies_valid = bool(vies_res.get("valid"))

            if hmrc_rec is None:
                cand_out = {
                    "vat": vc["vat"],
                    "method": vc["method"],
                    "hmrc_valid": None,
                    "hmrc_name": "",
                    "vies_xi_valid": vies_valid,
                    "match_class": "UNVERIFIED_HMRC_RATE_LIMITED",
                    "name_score": 0.0,
                    "psc_verified": False,
                    "psc_relationship": "",
                    "confidence_score": 0.0,
                    "quality_grade": "F_REJECTED",
                    "verified_positive": False,
                }
            else:
                res = resolve_entity_match(
                    rec,
                    hmrc_rec,
                    crn_on_page=is_explicit_crn_registry_method(vc["method"]) if is_registry else bool(ident and ident["crn_on_page"]),
                    postcode_on_page=False if is_registry else bool(ident and ident["postcode_on_page"]),
                    other_page_ch_records=None if is_registry else other_list,
                    allow_live_psc=live_hmrc,
                )
                gate_ok = bool((ident and ident["identity_verified"]) or is_registry)
                is_pos = bool(hmrc_rec["valid"] and gate_ok and res["is_positive_assignment"])
                cand_out = {
                    "vat": vc["vat"],
                    "method": vc["method"],
                    "hmrc_valid": hmrc_rec["valid"],
                    "hmrc_name": hmrc_rec.get("hmrc_name") or "",
                    "vies_xi_valid": vies_valid,
                    "match_class": res["match_class"],
                    "name_score": res["name_score"],
                    "psc_verified": res.get("psc_verified", False),
                    "psc_relationship": res.get("psc_relationship", ""),
                    "confidence_score": res.get("confidence_score", 0.0) if is_pos else 0.0,
                    "quality_grade": res.get("quality_grade", "F_REJECTED") if is_pos else (res.get("quality_grade", "F_REJECTED") if not res["is_positive_assignment"] else "F_REJECTED"),
                    "verified_positive": is_pos,
                }
            if chosen_payload is None or (cand_out["verified_positive"] and not chosen_payload["verified_positive"]):
                chosen_payload = cand_out
            if cand_out["verified_positive"]:
                break

        if chosen_payload:
            best_row["vat"] = chosen_payload["vat"]
            best_row["extraction_method"] = chosen_payload["method"]
            best_row["hmrc_valid"] = chosen_payload["hmrc_valid"]
            best_row["hmrc_name"] = chosen_payload["hmrc_name"]
            best_row["vies_xi_valid"] = chosen_payload["vies_xi_valid"]
            best_row["match_class"] = chosen_payload["match_class"]
            best_row["name_score"] = chosen_payload["name_score"]
            best_row["psc_verified"] = chosen_payload["psc_verified"]
            best_row["psc_relationship"] = chosen_payload["psc_relationship"]
            best_row["confidence_score"] = chosen_payload["confidence_score"]
            best_row["quality_grade"] = chosen_payload["quality_grade"]
            best_row["verified_positive"] = chosen_payload["verified_positive"]

        results.append(best_row)

    # check batch cardinality across multi-company runs
    from src.vat_pipeline import audit_batch_cardinality
    for r in results:
        r["is_positive_assignment"] = r["verified_positive"]
    audit_batch_cardinality(results, crn_key="company_number")
    for r in results:
        r["verified_positive"] = r.pop("is_positive_assignment")

    return results


def _load_targets_from_args(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.csv_in:
        with Path(args.csv_in).open(newline="", encoding="utf-8") as f:
            raw_rows = list(csv.DictReader(f))
        crns = [normalize_crn(r.get("company_number", "")) for r in raw_rows if r.get("company_number")]
        ch_map = lookup_ch_by_crns([c for c in crns if len(c) == 8])
        targets = []
        for r in raw_rows:
            cn = normalize_crn(r.get("company_number", ""))
            base = dict(ch_map[cn]) if cn in ch_map else {"company_number": cn}
            for k in ("company_name", "postcode", "addr1", "post_town", "prev_name1", "domain"):
                if r.get(k):
                    base[k] = r[k]
            targets.append(base)
        return targets

    cn = normalize_crn(args.crn or "")
    ch_map = lookup_ch_by_crns([cn]) if len(cn) == 8 else {}
    rec = dict(ch_map[cn]) if cn in ch_map else {"company_number": cn or "00000000"}
    if args.name:
        rec["company_name"] = args.name
    if args.postcode:
        rec["postcode"] = args.postcode
    if args.domain:
        rec["domain"] = args.domain
    return [rec]


def main() -> None:
    parser = argparse.ArgumentParser(description="UK VAT identifier discovery & HMRC/CH entity resolution CLI.")
    parser.add_argument("--crn", help="Companies House Registration Number (e.g. 06478686 or NI019993).")
    parser.add_argument("--name", help="Company legal or trading name.")
    parser.add_argument("--postcode", help="Company registered or trading UK postcode.")
    parser.add_argument("--domain", help="Known corporate website domain (bypasses Hop 1 guessing).")
    parser.add_argument("--csv-in", help="Input CSV with columns company_number / company_name / postcode / domain.")
    parser.add_argument("--csv-out", help="Optional output CSV path for batch results.")
    parser.add_argument("--workers", type=int, default=12, help="Parallel crawl workers (default: 12).")
    parser.add_argument("--no-hmrc", action="store_true", help="Use cached HMRC entries only (never send live queries).")
    parser.add_argument("--vies", action="store_true", help="Check Northern Ireland (NI*) companies against EU VIES XI API.")
    args = parser.parse_args()

    if not args.csv_in and not (args.crn or args.name or args.domain):
        parser.error("Provide either --csv-in or at least one of --crn, --name, --domain.")

    targets = _load_targets_from_args(args)
    results = enrich_batch(
        targets,
        workers=args.workers,
        live_hmrc=not args.no_hmrc,
        check_vies_xi=args.vies,
    )

    if args.csv_out and results:
        out_p = Path(args.csv_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
            w.writeheader()
            w.writerows(results)

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

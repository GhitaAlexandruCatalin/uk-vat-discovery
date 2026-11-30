"""experiment d: eu vies rest api benchmark across ni (xi), gb, de, and fr."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sqlite3
import sys
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.web_discovery import (
    check_dns,
    crawl_domain,
    evaluate_website_identity,
    generate_domain_candidates,
)

DB_PATH = Path("research/raw/ch_active.sqlite")
HMRC_CACHE_PATH = Path("data/cache/hmrc_cache.json")
OUT_JSON = Path("data/results/exp_d_vies_ni_and_de.json")
VIES_URL = "https://ec.europa.eu/taxation_customs/vies/rest-api/check-vat-number"

GB_HMRC_CONFIRMED_VATS = [
    ("TESCO PLC", "220430231"),
    ("SOFTCAT PLC", "491848503"),
    ("DRAIN DEPOT LTD", "938145311"),
]

DE_BENCHMARK_VATS = [
    ("Siemens AG", "129274202"),
    ("SAP SE", "143593636"),
    ("Bayerische Motoren Werke AG (BMW)", "129273398"),
]

FR_SIREN_EXAMPLES = [
    ("LVMH Moet Hennessy Louis Vuitton SE", "775670417"),
]

CC_NI_VIES_CHECKS = [
    ("NI710297", "IAJ TECHNOLOGIES LIMITED (quzo.co.uk)", "267755458"),
    ("NI019993", "SHELBOURNE MOTORS LIMITED (shelbournemotors.com)", "810330978"),
]


def query_vies(country_code: str, vat_number: str) -> dict:
    payload = json.dumps({"countryCode": country_code, "vatNumber": vat_number}).encode()
    for attempt in range(3):
        req = urllib.request.Request(
            VIES_URL,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "VeridionResearch/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode())
                errs = [e.get("error") for e in data.get("errorWrappers", [])]
                if "MS_MAX_CONCURRENT_REQ" in errs and attempt < 2:
                    time.sleep(2.5)
                    continue
                return data
        except Exception as exc:
            if attempt == 2:
                return {"error": str(exc), "countryCode": country_code, "vatNumber": vat_number}
            time.sleep(2.0)
    return {"error": "max_retries", "countryCode": country_code, "vatNumber": vat_number}


def probe_ni_company(rec: dict) -> dict | None:
    cands = generate_domain_candidates(rec["company_name"], rec.get("prev_name1", ""))[:4]
    host = None
    for c in cands:
        host = check_dns(c)
        if host:
            break
    if not host:
        return None
    cr = crawl_domain(host, max_subpages=4, max_pdfs=1, timeout_sec=5.0)
    if not cr["reachable"] or cr["parked"]:
        return None
    ident = evaluate_website_identity(rec, cr["combined_text"])
    if not ident["identity_verified"] or not ident["vat_candidates"]:
        return None
    return {
        "company_number": rec["company_number"],
        "company_name": rec["company_name"],
        "accounts_category": rec["accounts_category"],
        "postcode": rec["postcode"],
        "domain": cr["final_url"],
        "identity_tier": ident["identity_tier"],
        "vat_candidates": ident["vat_candidates"][:2],
    }


def main() -> None:
    t0 = time.time()
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    ni_pool = [
        dict(r)
        for r in con.execute(
            """
            SELECT * FROM companies
            WHERE company_number LIKE 'NI%'
              AND postcode != ''
              AND accounts_category IN ('FULL', 'GROUP', 'MEDIUM', 'SMALL', 'UNAUDITED ABRIDGED', 'TOTAL EXEMPTION FULL')
            ORDER BY company_number
            LIMIT 120
            """
        ).fetchall()
    ]
    con.close()

    probed = len(ni_pool)
    ni_candidates = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(probe_ni_company, rec) for rec in ni_pool]
        for fut in as_completed(futs):
            res = fut.result()
            if res is not None:
                ni_candidates.append(res)

    ni_candidates.sort(key=lambda x: x["company_number"])
    ni_results = []
    for item in ni_candidates[:10]:
        for vc in item["vat_candidates"][:1]:
            time.sleep(0.6)
            vies_xi = query_vies("XI", vc["vat"])
            ni_results.append({
                "company_number": item["company_number"],
                "company_name": item["company_name"],
                "accounts_category": item["accounts_category"],
                "postcode": item["postcode"],
                "domain": item["domain"],
                "identity_tier": item["identity_tier"],
                "vat": vc["vat"],
                "extraction_method": vc["method"],
                "vies_xi_valid": bool(vies_xi.get("valid")),
                "vies_xi_name": vies_xi.get("name"),
                "vies_xi_address": vies_xi.get("address"),
                "vies_xi_raw": vies_xi,
            })

    gb_vies_results = []
    for name, vat9 in GB_HMRC_CONFIRMED_VATS:
        time.sleep(0.6)
        res = query_vies("XI", vat9)
        gb_vies_results.append({
            "company": name,
            "vat": f"GB{vat9}",
            "tested_under_vies_prefix": "XI",
            "vies_valid": bool(res.get("valid")),
            "vies_name": res.get("name"),
            "raw": res,
        })

    de_results = []
    for name, vat in DE_BENCHMARK_VATS:
        time.sleep(0.6)
        res = query_vies("DE", vat)
        de_results.append({
            "company": name,
            "vat": f"DE{vat}",
            "valid": bool(res.get("valid")),
            "name": res.get("name"),
            "address": res.get("address"),
            "traderName": res.get("traderName"),
            "raw": res,
        })

    fr_results = []
    for name, siren in FR_SIREN_EXAMPLES:
        key = (12 + 3 * (int(siren) % 97)) % 97
        fr_vat_body = f"{key:02d}{siren}"
        time.sleep(0.6)
        res = query_vies("FR", fr_vat_body)
        fr_results.append({
            "company": name,
            "siren": siren,
            "derived_key": f"{key:02d}",
            "derived_vat": f"FR{fr_vat_body}",
            "valid": bool(res.get("valid")),
            "name": res.get("name"),
            "address": res.get("address"),
            "raw": res,
        })

    cc_ni_results = []
    for crn, company, vat9 in CC_NI_VIES_CHECKS:
        time.sleep(0.6)
        res = query_vies("XI", vat9)
        cc_ni_results.append({
            "company_number": crn,
            "company": company,
            "vat": f"XI{vat9}",
            "vies_xi_valid": bool(res.get("valid")),
            "vies_xi_name": res.get("name"),
            "vies_xi_address": res.get("address"),
            "raw": res,
        })

    out = {
        "elapsed_sec": round(time.time() - t0, 2),
        "ni_probed": probed,
        "ni_identity_verified_with_vat_candidates": len(ni_candidates),
        "ni_vies_xi_tested": len(ni_results),
        "ni_vies_xi_valid_count": sum(1 for x in ni_results if x["vies_xi_valid"]),
        "ni_results": ni_results,
        "cc_ni_vies_results": cc_ni_results,
        "gb_tested_on_vies_xi": gb_vies_results,
        "de_vies_results": de_results,
        "fr_deterministic_vies_results": fr_results,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print(json.dumps({
        "elapsed_sec": out["elapsed_sec"],
        "ni_probed": probed,
        "ni_with_vat_cands": len(ni_candidates),
        "ni_vies_xi_tested": len(ni_results),
        "ni_vies_xi_valid": out["ni_vies_xi_valid_count"],
        "cc_ni_vies": [(c["company_number"], c["vat"], c["vies_xi_valid"], c["vies_xi_name"]) for c in cc_ni_results],
        "gb_vies_xi": [(g["company"], g["vat"], g["vies_valid"]) for g in gb_vies_results],
        "de_summary": [(d["company"], d["vat"], d["valid"], d["name"], d["address"]) for d in de_results],
        "fr_summary": [(f["company"], f["derived_vat"], f["valid"], f["name"]) for f in fr_results],
    }, indent=2))


if __name__ == "__main__":
    main()

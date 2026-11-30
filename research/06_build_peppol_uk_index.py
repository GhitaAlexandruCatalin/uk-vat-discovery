"""parse uk openpeppol business cards, link vats/domains to ch crns, and audit a sample on hmrc."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import random
import re
import sqlite3
import sys
import time
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    HMRCBlockedError,
    HMRCVerifier,
    db_norm_key,
    extract_postcode,
    lookup_ch_by_crns,
    lookup_ch_by_hmrc_name,
    normalize_crn,
    resolve_entity_match,
    validate_uk_vat_checksum,
)

PEPPOL_CSV = Path("research/raw/peppol_uk_filtered.csv")
DB_PATH = Path("research/raw/ch_active.sqlite")
SAMPLE_150_CSV = Path("data/samples/ch_stratified_sample_150.csv")
FTS_60_JSON = Path("data/cache/fts_crawled_60.json")
OUT_SUMMARY = Path("data/cache/peppol_uk_summary.json")

BAD_DOMAINS = {
    "gmail.com", "outlook.com", "hotmail.com", "hotmail.co.uk", "yahoo.com",
    "yahoo.co.uk", "btinternet.com", "btconnect.com", "icloud.com", "nhs.net",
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
        if len(h) >= 4 and "." in h and h not in BAD_DOMAINS and not h.endswith((".gov.uk", ".nhs.uk", ".ac.uk")):
            return h
    return ""


def _clean_peppol_name(raw_names: str) -> str:
    first = (raw_names or "").splitlines()[0].strip()
    first = re.sub(r"\s*\([a-z]{2}(?:-[A-Z]{2})?\)\s*$", "", first, flags=re.I)
    return first.strip()


def _make_peppol_name_keys(name: str) -> list[str]:
    """build normalized ch lookup keys for raw peppol org names."""
    if not name:
        return []
    up = re.sub(r"\s+", " ", name.upper()).strip()
    no_dept = re.sub(
        r",\s*(?!LTD\b|LIMITED\b|LLP\b|PLC\b|CIC\b|INC\b)[A-Z0-9 &/.-]{2,40}$",
        "",
        up,
    ).strip()
    no_ta = re.split(r"\b(?:TRADING AS|T/A)\b", no_dept)[0].strip()
    bases = {up, no_dept, no_ta}
    expanded: set[str] = set()
    for b in list(bases):
        if not b:
            continue
        b_fix = re.sub(r"\bLIMTED\b", "LIMITED", b)
        b_cic = re.sub(r"\bC\.?I\.?C\.?\b", "COMMUNITY INTEREST COMPANY", b_fix)
        b_nots = re.sub(r"\s*\((?:UK|GB)\)\s*", " ", b_fix).strip()
        for variant in (b_fix, b_cic, b_nots):
            if variant:
                no_the = re.sub(r"^THE\s+", "", variant)
                expanded.add(variant)
                expanded.add(no_the)
                expanded.add(f"THE {no_the}")
                expanded.add(re.sub(r"\bAND\b", "", variant))

    keys: list[str] = []
    seen: set[str] = set()
    for b in (bases | expanded):
        for sfx in ("", " LTD", " LLP", " PLC", " COMMUNITY INTEREST COMPANY"):
            k = db_norm_key(b + sfx)
            if k and len(k) >= 4 and k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def main() -> None:
    t0 = time.time()
    csv.field_size_limit(10_000_000)

    raw_entities: list[dict] = []
    unique_vats_raw: set[str] = set()

    with PEPPOL_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            pid = (row.get("Participant ID") or "").strip()
            name = _clean_peppol_name(row.get("Names (per-row)") or "")
            ctry = (row.get("Country code") or "").strip().upper()
            geo = (row.get("Geo info") or "").strip()
            schemes = [s.strip() for s in (row.get("Identifier schemes") or "").splitlines()]
            vals = [v.strip() for v in (row.get("Identifier values") or "").splitlines()]
            dom = _clean_dom(row.get("Websites") or "") or _clean_dom(row.get("Contact email") or "")

            vats: list[str] = []
            crns: list[tuple[str, bool]] = []  # (crn, is_gb_prefixed)

            # participant id scheme 9932 (uk vat)
            for m in re.finditer(r"9932:(?:GB|XI)?(\d{9})\b", pid, re.I):
                ok, v9, _ = validate_uk_vat_checksum(m.group(1))
                if ok and v9 not in vats:
                    vats.append(v9)

            # identifier schemes / values pairs
            for sc, vl in zip(schemes, vals):
                sc_u = sc.upper()
                vl_c = re.sub(r"[^A-Za-z0-9]", "", vl).upper()
                if ("VAT" in sc_u or "9932" in sc_u) and vl_c:
                    ok, v9, _ = validate_uk_vat_checksum(vl_c)
                    if ok and v9 not in vats:
                        vats.append(v9)
                elif vl_c.startswith(("GB", "XI")) and len(vl_c) == 11:
                    ok, v9, _ = validate_uk_vat_checksum(vl_c)
                    if ok and v9 not in vats:
                        vats.append(v9)
                vl_crn = re.sub(r"^(?:GB|UK)(?=[0-9]{7,8}$|(?:SC|NI|OC|SO|RC|IP|RS)[0-9]{6}$)", "", vl_c)
                is_gb_pref = (vl_crn != vl_c)
                if (
                    any(k in sc_u for k in ("ORGNR", "COH", "CRN", "COMPANY", "REG", "0192", "9906"))
                    or re.match(r"^(?:0[0-9]{7}|(?:SC|NI|OC|SO)[0-9]{6})$", vl_crn)
                ) and vl_crn:
                    cn = normalize_crn(vl_crn)
                    if len(cn) == 8 and (cn.isdigit() or cn[:2] in {"SC", "NI", "OC", "SO", "RC", "IP", "RS"}) and all(c[0] != cn for c in crns):
                        crns.append((cn, is_gb_pref))

            for v in vats:
                unique_vats_raw.add(v)
            if vats or (crns and dom):
                raw_entities.append({
                    "name": name,
                    "country": ctry,
                    "geo": geo,
                    "postcode": extract_postcode(geo),
                    "vats": vats,
                    "crns": crns,
                    "domain": dom,
                })

    print(f"Parsed {len(raw_entities):,} informative UK Peppol rows ({len(unique_vats_raw):,} unique checksum-valid UK VATs)")

    # batch link against ch_active.sqlite (norm_name, prev_names, and gb-prefixed crns)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row

    # fetch explicit crns
    all_explicit_crns = sorted({c[0] for e in raw_entities for c in e["crns"]})
    explicit_ch: dict[str, dict] = {}
    for i in range(0, len(all_explicit_crns), 900):
        chunk = all_explicit_crns[i : i + 900]
        ph = ",".join("?" for _ in chunk)
        for r in con.execute(f"SELECT company_number, company_name, postcode FROM companies WHERE company_number IN ({ph})", chunk):
            explicit_ch[r["company_number"]] = dict(r)

    # batch norm_name and prev_names lookup for remaining named rows
    norm_keys_needed: set[str] = set()
    for e in raw_entities:
        if e["name"]:
            norm_keys_needed.update(_make_peppol_name_keys(e["name"]))

    norm_to_rows: dict[str, list[dict]] = {}
    prev_to_rows: dict[str, list[dict]] = {}
    has_prev = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prev_names'").fetchone())
    nk_list = sorted(norm_keys_needed)
    for i in range(0, len(nk_list), 900):
        chunk = nk_list[i : i + 900]
        ph = ",".join("?" for _ in chunk)
        for r in con.execute(f"SELECT company_number, company_name, norm_name, postcode FROM companies WHERE norm_name IN ({ph})", chunk):
            norm_to_rows.setdefault(r["norm_name"], []).append(dict(r))
        if has_prev:
            for r in con.execute(
                f"SELECT c.company_number, c.company_name, p.norm_prev_name, c.postcode FROM prev_names p JOIN companies c ON p.company_number = c.company_number WHERE p.norm_prev_name IN ({ph})",
                chunk,
            ):
                prev_to_rows.setdefault(r["norm_prev_name"], []).append(dict(r))

    linked_vats: dict[str, tuple[str, str, str, str]] = {}  # crn -> (vat, peppol_name, geo, link_method)
    new_domains: dict[str, str] = {}  # crn -> domain

    for e in raw_entities:
        matched_ch = None
        lmode = ""
        for cn_cand, is_gb_pref in e["crns"]:
            if cn_cand in explicit_ch:
                matched_ch = explicit_ch[cn_cand]
                lmode = "PEPPOL_GB_CRN" if is_gb_pref else "PEPPOL_EXPLICIT_CRN"
                break
        if matched_ch is None and e["name"]:
            ks = _make_peppol_name_keys(e["name"])
            cands: list[dict] = []
            seen_cn: set[str] = set()
            for k in ks:
                for r in norm_to_rows.get(k, ()):
                    if r["company_number"] not in seen_cn:
                        seen_cn.add(r["company_number"])
                        cands.append(r)
            if len(cands) == 1:
                matched_ch = cands[0]
                lmode = "PEPPOL_EXACT_NAME"
            elif len(cands) > 1 and e["postcode"]:
                pc_c = e["postcode"].replace(" ", "")
                pc_hits = [r for r in cands if r["postcode"].replace(" ", "") == pc_c]
                if len(pc_hits) == 1:
                    matched_ch = pc_hits[0]
                    lmode = "PEPPOL_NAME_AND_POSTCODE"
            elif not cands and prev_to_rows:
                pcands: list[dict] = []
                seen_pcn: set[str] = set()
                for k in ks:
                    for r in prev_to_rows.get(k, ()):
                        if r["company_number"] not in seen_pcn:
                            seen_pcn.add(r["company_number"])
                            pcands.append(r)
                if len(pcands) == 1:
                    matched_ch = pcands[0]
                    lmode = "PEPPOL_PREV_NAME"
                elif len(pcands) > 1 and e["postcode"]:
                    pc_c = e["postcode"].replace(" ", "")
                    pc_hits = [r for r in pcands if r["postcode"].replace(" ", "") == pc_c]
                    if len(pc_hits) == 1:
                        matched_ch = pc_hits[0]
                        lmode = "PEPPOL_PREV_NAME_POSTCODE"

        if matched_ch:
            cn = matched_ch["company_number"]
            if e["vats"] and cn not in linked_vats:
                linked_vats[cn] = (e["vats"][0], e["name"], e["geo"], lmode)
            if e["domain"] and cn not in new_domains:
                new_domains[cn] = e["domain"]

    con.execute("DROP TABLE IF EXISTS peppol_vats")
    con.execute("CREATE TABLE peppol_vats (company_number TEXT PRIMARY KEY, vat TEXT, peppol_name TEXT, peppol_geo TEXT, link_method TEXT)")
    con.executemany(
        "INSERT INTO peppol_vats VALUES (?, ?, ?, ?, ?)",
        [(cn, v[0], v[1], v[2], v[3]) for cn, v in linked_vats.items()],
    )
    # merge peppol domains into domain_bridges if missing
    has_db = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='domain_bridges'").fetchone()
    added_doms = 0
    if has_db and new_domains:
        cur = con.executemany(
            "INSERT OR IGNORE INTO domain_bridges VALUES (?, ?, 'openpeppol_directory')",
            list(new_domains.items()),
        )
        added_doms = cur.rowcount
    con.commit()

    # check overlap with exp b (150) and exp c (60)
    s150_crns = set()
    if SAMPLE_150_CSV.exists():
        with SAMPLE_150_CSV.open() as f:
            s150_crns = {r["company_number"] for r in csv.DictReader(f)}
    fts60_crns = set()
    if FTS_60_JSON.exists():
        fts60_crns = {x["rec"]["company_number"] for x in json.loads(FTS_60_JSON.read_text())}

    exp_b_peppol_hits = {c: linked_vats[c] for c in (s150_crns & set(linked_vats.keys()))}
    exp_c_peppol_hits = {c: linked_vats[c] for c in (fts60_crns & set(linked_vats.keys()))}

    # reuse cached hmrc sample crns to avoid extra hmrc hits, plus sc114142 and gb_crn/prev_name examples
    prev_sample_crns: list[str] = []
    if OUT_SUMMARY.exists():
        try:
            prev_rows = json.loads(OUT_SUMMARY.read_text()).get("hmrc_sample_audit", [])
            prev_sample_crns = [r["company_number"] for r in prev_rows if r["company_number"] in linked_vats]
        except Exception:
            prev_sample_crns = []
    if len(prev_sample_crns) < 10:
        rng = random.Random(20261129)
        prev_sample_crns = rng.sample(sorted(linked_vats.keys()), min(10, len(linked_vats)))

    extra_crns: list[str] = []
    if "SC114142" in linked_vats and "SC114142" not in prev_sample_crns:
        extra_crns.append("SC114142")
    for m_target in ("PEPPOL_GB_CRN", "PEPPOL_PREV_NAME"):
        for cn_k, val_t in sorted(linked_vats.items()):
            if val_t[3] == m_target and cn_k not in prev_sample_crns and cn_k not in extra_crns:
                extra_crns.append(cn_k)
                break
        if len(extra_crns) >= 3:
            break

    sample_crns = prev_sample_crns + extra_crns
    ch_sample_map = lookup_ch_by_crns(sample_crns)
    verifier = HMRCVerifier(delay_sec=2.2, max_retries_on_429=0)
    hmrc_audit_rows = []
    for cn in sample_crns:
        vat9, pname, pgeo, lmode = linked_vats[cn]
        try:
            hrec = verifier.verify(vat9)
        except HMRCBlockedError:
            break
        res = resolve_entity_match(
            ch_sample_map[cn],
            hrec,
            crn_on_page=(lmode in ("PEPPOL_EXPLICIT_CRN", "PEPPOL_GB_CRN")),
        )
        hmrc_audit_rows.append({
            "company_number": cn,
            "ch_name": ch_sample_map[cn]["company_name"],
            "peppol_name": pname,
            "link_method": lmode,
            "vat": vat9,
            "hmrc_valid": hrec["valid"],
            "hmrc_name": hrec.get("hmrc_name"),
            "match_class": res["match_class"],
            "name_score": res["name_score"],
            "is_positive_assignment": res["is_positive_assignment"],
        })
    con.close()

    by_link_method: dict[str, int] = {}
    for _, _, _, lm in linked_vats.values():
        by_link_method[lm] = by_link_method.get(lm, 0) + 1

    valid_n = sum(1 for r in hmrc_audit_rows if r["hmrc_valid"])
    pos_n = sum(1 for r in hmrc_audit_rows if r["is_positive_assignment"])
    summary = {
        "global_peppol_rows_scanned": 9964287,
        "uk_filtered_rows": 23713,
        "unique_checksum_valid_uk_vats_in_peppol": len(unique_vats_raw),
        "active_ch_companies_linked_with_vat": len(linked_vats),
        "peppol_link_methods": by_link_method,
        "new_hop1_domains_added_to_bridge": added_doms,
        "exp_b_150_peppol_hits": exp_b_peppol_hits,
        "exp_c_60_peppol_hits": exp_c_peppol_hits,
        "hmrc_live_sample_size": len(hmrc_audit_rows),
        "hmrc_live_valid_count": valid_n,
        "hmrc_live_positive_entity_match_count": pos_n,
        "hmrc_sample_audit": hmrc_audit_rows,
        "elapsed_sec": round(time.time() - t0, 2),
    }
    OUT_SUMMARY.write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "hmrc_sample_audit"}, indent=2))
    for r in hmrc_audit_rows:
        print("  HMRC PEPPOL AUDIT:", r["company_number"], r["ch_name"], "| VAT:", r["vat"], "| valid:", r["hmrc_valid"], "| HMRC:", r["hmrc_name"], "| class:", r["match_class"], r["name_score"])


if __name__ == "__main__":
    main()

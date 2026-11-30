"""uk vat checksum validation, candidate extraction, hmrc lookup, and entity matching."""

from __future__ import annotations

from datetime import datetime, timezone
import html
import http.cookiejar
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
import urllib.parse
import urllib.request

from rapidfuzz import fuzz

HMRC_CHECK_URL = "https://www.tax.service.gov.uk/check-vat-number/enter-vat-details"
DEFAULT_HMRC_CACHE = Path("data/cache/hmrc_cache.json")
SEED_HMRC_PATH = Path("research/cc_wet_verified_00000.json")
CH_SQLITE_PATH = Path("research/raw/ch_active.sqlite")
OPEN_BRIDGE_CACHE = Path("data/cache/open_domain_bridge_sample.json")

NUMBER_WORDS = {
    "ZERO": "0",
    "ONE": "1",
    "TWO": "2",
    "THREE": "3",
    "FOUR": "4",
    "FIVE": "5",
    "SIX": "6",
    "SEVEN": "7",
    "EIGHT": "8",
    "NINE": "9",
    "TEN": "10",
    "ELEVEN": "11",
    "TWELVE": "12",
    "THIRTEEN": "13",
    "FOURTEEN": "14",
    "FIFTEEN": "15",
    "SIXTEEN": "16",
    "SEVENTEEN": "17",
    "EIGHTEEN": "18",
    "NINETEEN": "19",
    "TWENTY": "20",
}

UK_POSTCODE_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", re.I)

RE_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\ufeff]")
DIGIT_BODY = r"(\d{3}[\s\-]*\d{4}[\s\-]*\d{2}|\d{3}[\s\-]*\d{3}[\s\-]*\d{3}|\d{9})"
RE_EORI_GB = re.compile(rf"(?<![A-Z0-9])(?:GB|XI)[\s\-]*{DIGIT_BODY}\s*000\b", re.I)
RE_EXPLICIT_GB = re.compile(rf"(?<![A-Z0-9])(?:GB|XI)[\s\-]*{DIGIT_BODY}(?!\d)", re.I)
RE_VAT_CONTEXT = re.compile(
    rf"(?:(?:VAT|V\.A\.T\.?|Value\s+Added\s+Tax)(?:[\s\.:\-#/\"']*?(?:Reg(?:istration|istered)?|No|Number|Num|ID|Ref(?:erence)?|Code|is)){{0,4}}|\bTax\s*(?:ID|Ref(?:erence)?|Reg(?:istration)?|No\.?|Number))[\s\.:\-#/\"']*(?:(?:GB|XI)[\s\-]*)?{DIGIT_BODY}(?:\s*000)?(?!\d)",
    re.I,
)
RE_VAT_MULTILINGUAL = re.compile(
    rf"\b(?:TVA|TAW|USt[\-\s]*Id(?:Nr\.?)?|Partita\s+IVA|BTW)(?:[\s\.:\-#/\"']*?(?:No|Number|Num|ID|Nr\.?)){{0,2}}[\s\.:\-#/\"']*(?:(?:GB|XI)[\s\-]*)?{DIGIT_BODY}(?:\s*000)?(?!\d)",
    re.I,
)
RE_NEGATIVE_PREFIX = re.compile(
    r"(?:tel|telephone|phone|fax|mob|mobile|call|freephone|company\s+(?:reg|no|number)|reg(?:istered)?\s*(?:no|number)|crn|charity|ico|iban|sort\s*code|account)\s*[:#\-]?\s*$",
    re.I,
)
RE_CRN = re.compile(
    r"(?:Company\s+(?:Reg(?:istration)?\s*)?(?:No\.?|Number)|Registered\s+(?:Company\s+)?(?:No\.?|Number)|(?:Company\s+)?Registration\s+(?:No\.?|Number)|Reg\.?\s*No\.?|Co\.?\s*Reg\.?(?:\s*No\.?)?|(?:Registered\s+in\s+(?:England(?:\s*(?:and|&)\s*Wales)?|Scotland|Northern\s+Ireland|Wales|the\s+UK|United\s+Kingdom)|enregistr[ée]+\s+en\s+Angleterre(?:\s+et\s+(?:au\s+)?Pays\s+de\s+Galles)?|Cofrestredig\s+yng\s+Nghymru(?:\s+a\s+Lloegr)?)[^0-9A-Z]{0,40}?(?:(?:(?:company|reg(?:istration)?)\s+)?(?:no\.?|number)\s*)?)\s*[:#\-(\[]?\s*((?:SC|NI|OC|SO|NC|RC|CE|CS)?\d{6,8})\b",
    re.I,
)
RE_UK_CORROBORATION = re.compile(
    r"\b(?:England|Wales|Scotland|Northern\s+Ireland|United\s+Kingdom|Companies\s+House|Solicitors\s+Regulation\s+Authority|SRA\s+No|Financial\s+Conduct\s+Authority|Charity\s+Commission|Angleterre|Pays\s+de\s+Galles|Nghymru)\b",
    re.I,
)
RE_LEGAL_ENTITY_NAME = re.compile(
    r"(?:trading\s+name\s+of|operated\s+by|owned\s+by|registered\s+company\s+name[:\s]+)\s*([A-Z0-9][A-Z0-9&'.,\-\s]{2,60}?\s+(?:LIMITED|LTD|LLP|PLC|CIC))\b",
    re.I,
)
RE_PRECHECK_9DIG = re.compile(r"\d{9}|\d{3}[\s\-\u200b\u200c\u200d\ufeff]*\d{3,4}[\s\-\u200b\u200c\u200d\ufeff]*\d{2}")


class HMRCBlockedError(RuntimeError):
    """raised when hmrc returns 403/429 or a bot check."""


def validate_uk_vat_checksum(raw_vat: str) -> tuple[bool, str, str]:
    """check 9-digit uk vat against mod 97 and mod 97/55 rules."""
    clean = re.sub(r"[^A-Za-z0-9]", "", raw_vat or "").upper()
    if clean.startswith("GB") or clean.startswith("XI"):
        clean = clean[2:]

    if not re.fullmatch(r"\d{9}", clean):
        return False, clean, "invalid"
    if int(clean) == 0:
        return False, clean, "invalid"

    first7 = int(clean[:7])
    weights = (8, 7, 6, 5, 4, 3, 2)
    total = sum(int(clean[i]) * weights[i] for i in range(7))
    chk = int(clean[7:9])

    def _cd(val: int) -> int:
        rem = val
        while rem > 0:
            rem -= 97
        return abs(rem)

    is_old_range_valid = not (
        (100000 <= first7 <= 999999)
        or (9490001 <= first7 <= 9700000)
        or (9990001 <= first7 <= 9999999)
    )
    mod97 = is_old_range_valid and (_cd(total) == chk)
    mod9755 = _cd(total + 55) == chk

    if mod97 and mod9755:
        return True, clean, "both"
    if mod97:
        return True, clean, "mod97"
    if mod9755:
        return True, clean, "mod9755"
    return False, clean, "invalid"


def normalize_crn(raw_crn: str) -> str:
    """pad companies house number to 8 chars."""
    s = re.sub(r"[^A-Za-z0-9]", "", (raw_crn or "").upper())
    if s.isdigit() and 6 <= len(s) <= 8:
        return s.zfill(8)
    m = re.fullmatch(r"([A-Z]{2})(\d{5,6})", s)
    if m:
        return m.group(1) + m.group(2).zfill(6)
    return s


def extract_candidates_from_text(text: str, include_crn: bool = True) -> dict[str, Any]:
    """extract checksum-valid uk vats, crns, postcodes, and trading-name disclosures."""
    empty = {
        "vat_candidates": [],
        "crn_candidates": [],
        "has_uk_corroboration": False,
        "page_postcodes": [],
        "legal_entity_names": [],
    }
    if not text:
        return empty

    has_vat_hint = (
        ("VAT" in text)
        or ("GB" in text)
        or ("XI" in text)
        or ("V.A.T" in text)
        or ("v.a.t" in text)
        or ("Vat" in text)
        or ("vat " in text)
        or ("vat:" in text)
        or ("vat-" in text)
        or ("vat/" in text)
        or ("vatID" in text)
        or ("vatid" in text)
        or ("Tax " in text)
        or ("tax " in text)
        or ("TAX" in text)
        or ("taxID" in text)
        or ("taxid" in text)
        or ("TaxID" in text)
        or ("Value Added" in text)
        or ("TVA" in text)
        or ("tva" in text)
        or ("TAW" in text)
        or ("USt-Id" in text)
        or ("ust-id" in text)
        or ("Partita" in text)
        or ("partita" in text)
        or ("BTW" in text)
    )
    has_vat_trigger = has_vat_hint and bool(RE_PRECHECK_9DIG.search(text))
    has_crn_trigger = include_crn and (
        ("Reg" in text)
        or ("reg" in text)
        or ("REG" in text)
        or ("Comp" in text)
        or ("comp" in text)
        or ("COMP" in text)
        or ("Angleterre" in text)
        or ("Nghymru" in text)
    )
    if not has_vat_trigger and not has_crn_trigger:
        return empty

    work = html.unescape(text) if "&" in text else text
    if "\u200b" in work or "\u200c" in work or "\u200d" in work or "\ufeff" in work:
        work = RE_ZERO_WIDTH.sub("", work)

    by_vat: dict[str, dict[str, Any]] = {}

    def _add(vat9: str, scheme: str, method: str, start: int, end: int) -> None:
        snippet = re.sub(r"\s+", " ", work[max(0, start - 35) : min(len(work), end + 35)]).strip()
        if vat9 not in by_vat:
            by_vat[vat9] = {
                "vat": vat9,
                "scheme": scheme,
                "method": method,
                "methods": [method],
                "snippet": snippet,
            }
        else:
            if method not in by_vat[vat9]["methods"]:
                by_vat[vat9]["methods"].append(method)
            prio = {"explicit_gb": 3, "vat_context": 2, "eori_derived": 1}
            if prio.get(method, 0) > prio.get(by_vat[vat9]["method"], 0):
                by_vat[vat9]["method"] = method
                by_vat[vat9]["snippet"] = snippet

    if has_vat_trigger:
        for m in RE_EORI_GB.finditer(work):
            ok, vat9, scheme = validate_uk_vat_checksum(m.group(1))
            if ok:
                _add(vat9, scheme, "eori_derived", m.start(), m.end())

        for m in RE_EXPLICIT_GB.finditer(work):
            ok, vat9, scheme = validate_uk_vat_checksum(m.group(1))
            if ok:
                _add(vat9, scheme, "explicit_gb", m.start(), m.end())

        for m in RE_VAT_CONTEXT.finditer(work):
            prefix = work[max(0, m.start(1) - 30) : m.start(1)]
            if RE_NEGATIVE_PREFIX.search(prefix):
                continue
            ok, vat9, scheme = validate_uk_vat_checksum(m.group(1))
            if ok:
                _add(vat9, scheme, "vat_context", m.start(), m.end())

        if (
            ("TVA" in work)
            or ("tva" in work)
            or ("TAW" in work)
            or ("USt-Id" in work)
            or ("ust-id" in work)
            or ("Partita" in work)
            or ("partita" in work)
            or ("BTW" in work)
        ):
            for m in RE_VAT_MULTILINGUAL.finditer(work):
                prefix = work[max(0, m.start(1) - 30) : m.start(1)]
                if RE_NEGATIVE_PREFIX.search(prefix):
                    continue
                ok, vat9, scheme = validate_uk_vat_checksum(m.group(1))
                if ok:
                    _add(vat9, scheme, "vat_context", m.start(), m.end())

    crns: list[str] = []
    seen_crn = set()
    if has_crn_trigger:
        for m in RE_CRN.finditer(work):
            cn = normalize_crn(m.group(1))
            if len(cn) == 8 and cn != "00000000" and cn not in seen_crn:
                seen_crn.add(cn)
                crns.append(cn)

    page_postcodes: list[str] = []
    legal_entity_names: list[str] = []
    if by_vat:
        seen_pc = set()
        for raw_pc in UK_POSTCODE_RE.findall(work):
            pc_c = re.sub(r"\s+", "", raw_pc.upper())
            norm_pc = f"{pc_c[:-3]} {pc_c[-3:]}" if len(pc_c) >= 5 else pc_c
            if norm_pc not in seen_pc:
                seen_pc.add(norm_pc)
                page_postcodes.append(norm_pc)
                if len(page_postcodes) >= 5:
                    break

        seen_len = set()
        for raw_len in RE_LEGAL_ENTITY_NAME.findall(work):
            ln = re.sub(r"\s+", " ", raw_len.strip().upper())
            if ln not in seen_len:
                seen_len.add(ln)
                legal_entity_names.append(ln)

    has_uk_corroboration = bool(
        crns
        or page_postcodes
        or legal_entity_names
        or (by_vat and RE_UK_CORROBORATION.search(work))
    )

    return {
        "vat_candidates": list(by_vat.values()),
        "crn_candidates": crns,
        "has_uk_corroboration": has_uk_corroboration,
        "page_postcodes": page_postcodes,
        "legal_entity_names": legal_entity_names,
    }


def extract_postcode(text: str) -> str:
    """pull normalized uk postcode from address text."""
    m = UK_POSTCODE_RE.search((text or "").upper())
    if not m:
        return ""
    pc = re.sub(r"\s+", "", m.group(1))
    return f"{pc[:-3]} {pc[-3:]}" if len(pc) >= 5 else pc


def normalize_company_name(name: str, strip_co: bool = False) -> str:
    """normalize uk company names across ch and hmrc formatting."""
    s = html.unescape(name or "").upper().strip()
    if strip_co:
        s = re.sub(r"\bC/O\b.*$", "", s).strip()
    # fix hmrc 32-char column splits inside legal suffixes
    s = re.sub(r"\bL\s*I\s*M\s*I\s*T\s*E\s*D\b", "LIMITED", s)
    s = re.sub(r"\bL\s*T\s*D\b", "LTD", s)
    s = re.sub(r"\bP\s*L\s*C\b", "PLC", s)
    s = re.sub(r"\bL\s*L\s*P\b", "LLP", s)
    s = re.sub(r"\bF\s+ENCING\b", "FENCING", s)
    s = s.replace("&", " AND ")
    s = re.sub(r"[^A-Z0-9\s]", " ", s)
    tokens = []
    for tok in s.split():
        tok = NUMBER_WORDS.get(tok, tok)
        if tok == "LIMITED":
            tok = "LTD"
        elif tok == "COMPANY":
            tok = "CO"
        tokens.append(tok)
    # collapse spelled-out plc and cic suffixes
    joined = " ".join(tokens)
    joined = re.sub(r"\bPUBLIC\s+LTD\s+CO\b", "PLC", joined)
    joined = re.sub(r"\bCOMMUNITY\s+INTEREST\s+CO\b", "CIC", joined)
    return re.sub(r"\s+", " ", joined).strip()


def db_norm_key(name: str) -> str:
    """compact alphanumeric key matching norm_name in ch_active.sqlite."""
    s = html.unescape(name or "").upper().strip()
    s = re.sub(r"\bC/O\b.*$", "", s).strip()
    s = re.sub(r"\bL\s*I\s*M\s*I\s*T\s*E\s*D\b", "LTD", s)
    s = re.sub(r"\bP\s*L\s*C\b", "PLC", s)
    s = re.sub(r"\bL\s*L\s*P\b", "LLP", s)
    s = re.sub(r"\bPUBLIC\s+LIMITED\s+COMPANY\b", "PLC", s)
    s = re.sub(r"\bCOMMUNITY\s+INTEREST\s+COMPANY\b", "CIC", s)
    return re.sub(r"[^A-Z0-9]", "", s)


def lookup_ch_by_crns(crns: list[str], db_path: Path = CH_SQLITE_PATH) -> dict[str, dict[str, Any]]:
    """fetch companies house rows for normalized 8-char crns."""
    if not crns or not db_path.exists():
        return {}
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in crns)
    rows = con.execute(
        f"SELECT * FROM companies WHERE company_number IN ({placeholders})", crns
    ).fetchall()
    con.close()
    return {r["company_number"]: dict(r) for r in rows}


def lookup_domain_bridge(
    crns: list[str],
    db_path: Path = CH_SQLITE_PATH,
    cache_path: Path = OPEN_BRIDGE_CACHE,
) -> dict[str, dict[str, str]]:
    """lookup known crn -> domain mappings from open-data tables and cache."""
    norm_list = [normalize_crn(c) for c in crns if c]
    if not norm_list:
        return {}
    out: dict[str, dict[str, str]] = {}
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text()).get("sample_and_demo_entries", {})
            for cn in norm_list:
                if cn in cached:
                    out[cn] = cached[cn]
        except Exception:
            pass
    if db_path.exists():
        con = sqlite3.connect(db_path)
        has_tbl = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='domain_bridges'"
        ).fetchone()
        if has_tbl:
            placeholders = ",".join("?" for _ in norm_list)
            for cn, dom, src in con.execute(
                f"SELECT company_number, domain, source FROM domain_bridges WHERE company_number IN ({placeholders})",
                norm_list,
            ).fetchall():
                out[cn] = {"domain": dom, "source": src}
        con.close()
    return out


PEPPOL_SUMMARY_CACHE = Path("data/cache/peppol_uk_summary.json")


def is_explicit_crn_registry_method(method: str) -> bool:
    """check if a registry match came from an explicit crn link."""
    u = (method or "").upper()
    return any(
        tag in u
        for tag in ("PEPPOL_EXPLICIT_CRN", "PEPPOL_GB_CRN", "TED_EXPLICIT_CRN", "WIKIDATA_P3608")
    )


def lookup_peppol_vats(
    crns: list[str],
    db_path: Path = CH_SQLITE_PATH,
    cache_path: Path = PEPPOL_SUMMARY_CACHE,
) -> dict[str, dict[str, str]]:
    """lookup vat numbers from openpeppol, ted eforms, and wikidata."""
    norm_list = [normalize_crn(c) for c in crns if c]
    if not norm_list:
        return {}
    out: dict[str, dict[str, str]] = {}
    if cache_path.exists():
        try:
            cache_obj = json.loads(cache_path.read_text())
            for cache_key in ("exp_b_150_peppol_hits", "exp_c_60_peppol_hits"):
                hits = cache_obj.get(cache_key, {})
                for cn in norm_list:
                    if cn in hits and cn not in out:
                        arr = hits[cn]
                        out[cn] = {
                            "vat": arr[0],
                            "peppol_name": arr[1],
                            "peppol_geo": arr[2],
                            "link_method": arr[3],
                        }
        except Exception:
            pass
    if db_path.exists():
        con = sqlite3.connect(db_path)
        has_tbl = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='peppol_vats'"
        ).fetchone()
        if has_tbl:
            placeholders = ",".join("?" for _ in norm_list)
            for cn, vat, pname, pgeo, lmethod in con.execute(
                f"SELECT company_number, vat, peppol_name, peppol_geo, link_method FROM peppol_vats WHERE company_number IN ({placeholders})",
                norm_list,
            ).fetchall():
                out[cn] = {
                    "vat": vat,
                    "peppol_name": pname,
                    "peppol_geo": pgeo,
                    "link_method": lmethod,
                }
        con.close()
    return out


def get_postcode_company_count(postcode: str, db_path: Path = CH_SQLITE_PATH) -> int:
    """count active companies registered at this postcode."""
    pc_norm = extract_postcode(postcode)
    if not pc_norm or not db_path.exists():
        return 0
    con = sqlite3.connect(db_path)
    row = con.execute("SELECT COUNT(*) FROM companies WHERE postcode = ?", (pc_norm,)).fetchone()
    con.close()
    return int(row[0]) if row else 0


def lookup_ch_by_hmrc_name(
    hmrc_name: str,
    hmrc_postcode: str = "",
    db_path: Path = CH_SQLITE_PATH,
) -> list[dict[str, Any]]:
    """find active ch records matching an hmrc registered name."""
    if not hmrc_name or not db_path.exists():
        return []
    up = re.sub(r"\s+", " ", hmrc_name.upper()).strip()
    up_no_the = re.sub(r"^THE\s+", "", up)
    base_forms = [
        up,
        up_no_the,
        f"THE {up_no_the}",
        re.sub(r"\bAND\b", "", up),
        up.replace("&", " AND "),
        re.sub(r"\bAND\b", "", up_no_the),
        up_no_the.replace("&", " AND "),
    ]
    keys: list[str] = []
    for b in base_forms:
        for variant in (
            db_norm_key(b),
            db_norm_key(b + " LTD"),
            db_norm_key(b + " LLP"),
        ):
            if variant and variant not in keys:
                keys.append(variant)

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in keys)
    rows = [
        dict(r)
        for r in con.execute(
            f"SELECT * FROM companies WHERE norm_name IN ({placeholders})", keys
        ).fetchall()
    ]
    if not rows:
        has_prev = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prev_names'"
        ).fetchone()
        if has_prev:
            rows = [
                dict(r)
                for r in con.execute(
                    f"SELECT c.* FROM prev_names p JOIN companies c ON p.company_number = c.company_number WHERE p.norm_prev_name IN ({placeholders})",
                    keys,
                ).fetchall()
            ]
    if not rows and hmrc_postcode:
        pc_norm = extract_postcode(hmrc_postcode)
        if pc_norm:
            pc_cnt = con.execute("SELECT COUNT(*) FROM companies WHERE postcode = ?", (pc_norm,)).fetchone()[0]
            pc_candidates = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM companies WHERE postcode = ?", (pc_norm,)
                ).fetchall()
            ] if 0 < pc_cnt <= 500 else []
            target_norm = normalize_company_name(hmrc_name, strip_co=True)
            scored = []
            for cand in pc_candidates:
                best_sc = 0.0
                for nm_field in (cand.get("company_name", ""), cand.get("prev_name1", "")):
                    if not nm_field:
                        continue
                    cand_norm = normalize_company_name(nm_field, strip_co=False)
                    sc = max(
                        fuzz.token_sort_ratio(target_norm, cand_norm),
                        fuzz.ratio(target_norm.replace(" ", ""), cand_norm.replace(" ", "")),
                    )
                    if sc > best_sc:
                        best_sc = sc
                scored.append((best_sc, cand))
            scored.sort(key=lambda x: x[0], reverse=True)
            if scored and scored[0][0] >= 82:
                rows = [scored[0][1]]
    con.close()
    if hmrc_postcode and len(rows) > 1:
        pc_clean = hmrc_postcode.replace(" ", "").upper()
        pc_matches = [r for r in rows if r["postcode"].replace(" ", "").upper() == pc_clean]
        if pc_matches:
            return pc_matches
    return rows


DEFAULT_PSC_CACHE = Path("data/cache/ch_psc_cache.json")
_PSC_MEM_CACHE: dict[str, dict[str, Any]] | None = None


def _load_psc_cache(cache_path: Path = DEFAULT_PSC_CACHE) -> dict[str, dict[str, Any]]:
    global _PSC_MEM_CACHE
    if _PSC_MEM_CACHE is None:
        if cache_path.exists():
            try:
                _PSC_MEM_CACHE = json.loads(cache_path.read_text())
            except Exception:
                _PSC_MEM_CACHE = {}
        else:
            _PSC_MEM_CACHE = {}
    return _PSC_MEM_CACHE


def fetch_or_get_psc_record(
    crn: str,
    allow_live: bool = False,
    cache_path: Path = DEFAULT_PSC_CACHE,
) -> dict[str, Any]:
    """get companies house psc parent info from cache or live page."""
    cn = normalize_crn(crn)
    if len(cn) != 8:
        return {"crn": cn, "psc_names": [], "parent_crns": []}
    cache = _load_psc_cache(cache_path)
    if cn in cache:
        return cache[cn]
    if not allow_live:
        return {"crn": cn, "psc_names": [], "parent_crns": []}

    url = f"https://find-and-update.company-information.service.gov.uk/company/{cn}/persons-with-significant-control"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    try:
        raw_html = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", errors="ignore")
        bolds = re.findall(r"<(?:b|strong)[^>]*>([^<]{4,90})</(?:b|strong)>", raw_html, re.I)
        psc_names = []
        for b in bolds:
            t = re.sub(r"\s+", " ", html.unescape(b)).strip()
            if t and t != cn and "cookie" not in t.lower() and t not in psc_names:
                psc_names.append(t)
        plain = re.sub(r"<[^>]+>", " ", raw_html)
        parent_crns = []
        for rg in re.findall(r"Registration\s+number\s+([A-Z0-9]{6,8})\b", plain, re.I):
            nr = normalize_crn(rg)
            if len(nr) == 8 and nr != cn and nr not in parent_crns:
                parent_crns.append(nr)
        rec = {"crn": cn, "psc_names": psc_names[:10], "parent_crns": parent_crns}
        cache[cn] = rec
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, indent=2))
        return rec
    except Exception:
        return {"crn": cn, "psc_names": [], "parent_crns": []}


def verify_corporate_group_link(
    ch_record: dict[str, Any],
    hmrc_record: dict[str, Any],
    allow_live_psc: bool = False,
) -> dict[str, Any]:
    """check parent/subsidiary/shared-parent link via companies house psc."""
    target_crn = normalize_crn(ch_record.get("company_number") or "")
    hmrc_name = hmrc_record.get("hmrc_name") or ""
    hmrc_pc = extract_postcode(hmrc_record.get("hmrc_address") or "")
    if not target_crn or not hmrc_name:
        return {"verified": False, "relationship": ""}

    hmrc_ch_rows = lookup_ch_by_hmrc_name(hmrc_name, hmrc_pc)
    hmrc_crn = hmrc_ch_rows[0]["company_number"] if hmrc_ch_rows else ""

    def _walk_ancestors(start_crn: str) -> tuple[set[str], list[str]]:
        if not start_crn:
            return set(), []
        anc_crns: set[str] = set()
        anc_names: list[str] = []
        frontier = [start_crn]
        for _ in range(2):
            nxt = []
            for c in frontier:
                rec = fetch_or_get_psc_record(c, allow_live=allow_live_psc)
                for nm in rec.get("psc_names", []):
                    anc_names.append(nm)
                for pc_crn in rec.get("parent_crns", []):
                    if pc_crn not in anc_crns:
                        anc_crns.add(pc_crn)
                        nxt.append(pc_crn)
            frontier = nxt
        return anc_crns, anc_names

    t_anc_crns, t_anc_names = _walk_ancestors(target_crn)
    h_anc_crns, _ = _walk_ancestors(hmrc_crn)

    if hmrc_crn and hmrc_crn in t_anc_crns:
        return {"verified": True, "relationship": f"DIRECT_PSC_PARENT:{hmrc_crn}"}
    if hmrc_crn and target_crn in h_anc_crns:
        return {"verified": True, "relationship": f"DIRECT_PSC_SUBSIDIARY:{hmrc_crn}"}
    shared_parents = sorted(t_anc_crns & h_anc_crns)
    if shared_parents:
        return {"verified": True, "relationship": f"COMMON_PSC_PARENT:{shared_parents[0]}"}

    hmrc_norm = normalize_company_name(hmrc_name, strip_co=True)
    hmrc_tokens = [t for t in hmrc_norm.split() if len(t) >= 5 and t not in {"GROUP", "HOLDINGS", "SERVICES", "SOLUTIONS", "NETWORK", "PROFESSIONAL", "RECRUITMENT", "MANAGEMENT", "INTERNATIONAL"}]
    for p_nm in t_anc_names:
        p_norm = normalize_company_name(p_nm, strip_co=False)
        if fuzz.token_sort_ratio(hmrc_norm, p_norm) >= 85:
            return {"verified": True, "relationship": f"DIRECT_PSC_NAME:{p_norm}"}
        if hmrc_tokens and any(tok in p_norm.split() for tok in hmrc_tokens):
            p_tag = sorted(t_anc_crns)[0] if t_anc_crns else p_norm
            return {"verified": True, "relationship": f"PSC_BRAND_GROUP:{p_tag}"}

    return {"verified": False, "relationship": ""}


def audit_batch_cardinality(
    records: list[dict[str, Any]],
    crn_key: str = "ch_number",
) -> dict[str, Any]:
    """flag unverified reuse of the same vat across multiple crns."""
    by_vat: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        if r.get("is_positive_assignment") and r.get("vat") and r.get(crn_key):
            by_vat.setdefault(r["vat"], []).append(r)

    quarantined_vats: list[str] = []
    max_crns = 0
    for vat, group in by_vat.items():
        distinct_crns = {g[crn_key] for g in group}
        if len(distinct_crns) > max_crns:
            max_crns = len(distinct_crns)
        if len(distinct_crns) > 1:
            all_psc_verified = all(g.get("psc_verified") for g in group)
            if not all_psc_verified:
                quarantined_vats.append(vat)
                for g in group:
                    g["is_positive_assignment"] = False
                    g["match_class"] = "CARDINALITY_ANOMALY_QUARANTINE"
                    g["quality_grade"] = "F_REJECTED"
                    g["confidence_score"] = 0.0
    return {
        "max_distinct_crns_per_vat": max_crns,
        "quarantined_vats": quarantined_vats,
        "cardinality_anomalies_count": len(quarantined_vats),
    }


def resolve_entity_match(
    ch_record: dict[str, Any],
    hmrc_record: dict[str, Any],
    crn_on_page: bool = False,
    postcode_on_page: bool = False,
    other_page_ch_records: list[dict[str, Any]] | None = None,
    allow_live_psc: bool = False,
) -> dict[str, Any]:
    """score and classify match between a ch company and an hmrc vat record."""
    if not hmrc_record or not hmrc_record.get("valid"):
        return {
            "match_class": "HMRC_INVALID",
            "name_score": 0.0,
            "postcode_match": False,
            "outward_match": False,
            "psc_verified": False,
            "psc_relationship": "",
            "corporate_group_sibling": False,
            "confidence_score": 0.0,
            "quality_grade": "F_REJECTED",
            "is_positive_assignment": False,
        }

    hmrc_raw_name = hmrc_record.get("hmrc_name") or ""
    hmrc_addr = hmrc_record.get("hmrc_address") or ""
    hmrc_pc = extract_postcode(hmrc_addr)
    ch_pc = extract_postcode(ch_record.get("postcode") or "")

    pc_match = bool(hmrc_pc and ch_pc and hmrc_pc.replace(" ", "") == ch_pc.replace(" ", ""))
    out_match = bool(hmrc_pc and ch_pc and hmrc_pc.split()[0] == ch_pc.split()[0])

    def _best_score(candidate_name: str, strip_co: bool) -> float:
        if not candidate_name:
            return 0.0
        a = normalize_company_name(candidate_name, strip_co=False)
        b = normalize_company_name(hmrc_raw_name, strip_co=strip_co)
        if not a or not b:
            return 0.0
        a_no_suf = re.sub(r"^THE\s+", "", re.sub(r"\b(LTD|PLC|LLP|CIC)\b", "", a).strip())
        b_no_suf = re.sub(r"^THE\s+", "", re.sub(r"\b(LTD|PLC|LLP|CIC)\b", "", b).strip())
        return max(
            fuzz.token_sort_ratio(a, b),
            fuzz.ratio(a, b),
            fuzz.ratio(a.replace(" ", ""), b.replace(" ", "")),
            fuzz.ratio(a_no_suf, b_no_suf) if a_no_suf and b_no_suf else 0.0,
        )

    score_raw = max(
        _best_score(ch_record.get("company_name", ""), strip_co=False),
        _best_score(ch_record.get("prev_name1", ""), strip_co=False),
    )
    score_strip_co = max(
        _best_score(ch_record.get("company_name", ""), strip_co=True),
        _best_score(ch_record.get("prev_name1", ""), strip_co=True),
    )
    has_co = bool(re.search(r"\bC/O\b", hmrc_raw_name.upper()))
    best_score = max(score_raw, score_strip_co)
    corporate_group_sibling = False
    psc_verified = False
    psc_relationship = ""

    if has_co and score_strip_co >= 82:
        mclass = "ACCOUNTANT_CO_MATCH"
        positive = True
        conf = 0.96 if (crn_on_page or pc_match) else 0.90
        grade = "A_EXACT_STATUTORY" if crn_on_page else "B_CORROBORATED"
    elif score_raw >= 82 or (best_score >= 76 and pc_match):
        mclass = "EXACT_MATCH"
        positive = True
        if crn_on_page and pc_match:
            conf, grade = 1.00, "A_EXACT_STATUTORY"
        elif crn_on_page:
            conf, grade = 0.97, "A_EXACT_STATUTORY"
        elif pc_match:
            conf, grade = 0.95, "A_EXACT_STATUTORY"
        else:
            conf, grade = 0.90, "B_CORROBORATED"
    else:
        psc_info = verify_corporate_group_link(ch_record, hmrc_record, allow_live_psc=allow_live_psc)
        psc_verified = psc_info["verified"]
        psc_relationship = psc_info["relationship"]

        sibling_better = False
        if other_page_ch_records:
            for other in other_page_ch_records:
                if other["company_number"] == ch_record["company_number"]:
                    continue
                other_sc = _best_score(other.get("company_name", ""), strip_co=True)
                if other_sc >= 82:
                    sibling_better = True
                    break
        if sibling_better:
            mclass = "AMBIGUOUS_MULTI_ENTITY"
            positive = False
            corporate_group_sibling = bool(psc_verified or pc_match or out_match)
            conf = 0.0
            grade = "C_GROUP_SIBLING_HOLD" if corporate_group_sibling else "F_REJECTED"
        elif (crn_on_page or postcode_on_page or psc_relationship.startswith("DIRECT_PSC_")) and psc_verified:
            mclass = "VAT_GROUP_OR_PARENT_MATCH"
            positive = True
            conf = 0.95 if crn_on_page else 0.92
            grade = "A_PSC_GROUP_VERIFIED"
        elif (crn_on_page or postcode_on_page) and pc_match:
            pc_cnt = get_postcode_company_count(ch_pc)
            if 0 < pc_cnt < 20:
                mclass = "VAT_GROUP_OR_PARENT_MATCH"
                positive = True
                psc_relationship = f"PRIVATE_HQ_CAMPUS:density={pc_cnt}"
                conf = 0.85
                grade = "B_CORROBORATED"
            else:
                mclass = "UNRELATED_THIRD_PARTY_VAT"
                positive = False
                conf = 0.0
                grade = "F_REJECTED"
        elif crn_on_page:
            # reject third-party footer vats (e.g. web agency) when no psc or postcode link exists
            mclass = "UNRELATED_THIRD_PARTY_VAT"
            positive = False
            conf = 0.0
            grade = "F_REJECTED"
        else:
            mclass = "FALSE_POSITIVE_COLLISION"
            positive = False
            conf = 0.0
            grade = "F_REJECTED"

    return {
        "match_class": mclass,
        "name_score": round(best_score, 1),
        "postcode_match": pc_match,
        "outward_match": out_match,
        "hmrc_postcode": hmrc_pc,
        "psc_verified": psc_verified,
        "psc_relationship": psc_relationship,
        "corporate_group_sibling": corporate_group_sibling,
        "confidence_score": conf,
        "quality_grade": grade,
        "is_positive_assignment": positive,
    }


class HMRCVerifier:
    """cached client for the public hmrc vat check endpoint."""

    def __init__(
        self,
        cache_path: Path = DEFAULT_HMRC_CACHE,
        delay_sec: float = 2.2,
        max_retries_on_429: int = 0,
    ) -> None:
        self.cache_path = cache_path
        self.delay_sec = delay_sec
        self.max_retries_on_429 = max_retries_on_429
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache: dict[str, dict[str, Any]] = {}
        self._load_cache()
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        self.opener.addheaders = [
            ("User-Agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36")
        ]
        self.live_queries = 0

    def _load_cache(self) -> None:
        if self.cache_path.exists():
            self.cache = json.loads(self.cache_path.read_text())
        elif SEED_HMRC_PATH.exists():
            seed = json.loads(SEED_HMRC_PATH.read_text())
            for item in seed.get("cc_both_verified", []):
                for vat, rec in item.get("hmrc_records", {}).items():
                    self.cache[vat] = {
                        "vat": vat,
                        "valid": bool(rec.get("valid")),
                        "status_slug": rec.get("status_slug"),
                        "hmrc_name": html.unescape(rec["hmrc_name"]) if rec.get("hmrc_name") else None,
                        "hmrc_address": html.unescape(rec["hmrc_address"]) if rec.get("hmrc_address") else None,
                    }
            eori_rec = seed.get("eori_test")
            if eori_rec and eori_rec.get("vat"):
                self.cache[eori_rec["vat"]] = {
                    "vat": eori_rec["vat"],
                    "valid": bool(eori_rec.get("valid")),
                    "status_slug": eori_rec.get("status_slug"),
                    "hmrc_name": html.unescape(eori_rec["hmrc_name"]) if eori_rec.get("hmrc_name") else None,
                    "hmrc_address": html.unescape(eori_rec["hmrc_address"]) if eori_rec.get("hmrc_address") else None,
                }
            self._save_cache()

    def _save_cache(self) -> None:
        self.cache_path.write_text(json.dumps(self.cache, indent=2))

    def verify(self, raw_vat: str) -> dict[str, Any]:
        ok, vat9, scheme = validate_uk_vat_checksum(raw_vat)
        if not ok:
            return {"vat": vat9, "valid": False, "status_slug": "checksum_fail", "hmrc_name": None, "hmrc_address": None}

        if vat9 in self.cache:
            return self.cache[vat9]

        max_retries = self.max_retries_on_429
        post_resp = None
        res_html = ""
        for attempt in range(max_retries + 1):
            time.sleep(self.delay_sec)
            try:
                get_resp = self.opener.open(HMRC_CHECK_URL, timeout=15)
                form_html = get_resp.read().decode("utf-8", errors="ignore")
                if any(tok in form_html.lower() for tok in ("captcha", "turnstile", "recaptcha", "hcaptcha")):
                    raise HMRCBlockedError("HMRC returned bot/CAPTCHA gate on GET")

                m_csrf = re.search(r'name="csrfToken"\s+value="([^"]+)"', form_html)
                csrf = m_csrf.group(1) if m_csrf else ""
                req = urllib.request.Request(
                    HMRC_CHECK_URL,
                    data=urllib.parse.urlencode({"csrfToken": csrf, "target": vat9}).encode(),
                    method="POST",
                )
                post_resp = self.opener.open(req, timeout=15)
                res_html = post_resp.read().decode("utf-8", errors="ignore")
                if any(tok in res_html.lower() for tok in ("captcha", "turnstile", "recaptcha", "hcaptcha")):
                    raise HMRCBlockedError("HMRC returned bot/CAPTCHA gate on POST")
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < max_retries:
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    wait_s = int(ra) if (ra and ra.isdigit()) else 15 * (attempt + 1)
                    self.cj.clear()
                    time.sleep(wait_s)
                    continue
                if exc.code in (403, 429):
                    raise HMRCBlockedError(f"HMRC returned HTTP {exc.code}") from exc
                raise

        status_slug = post_resp.geturl().rstrip("/").split("/")[-1]
        main_m = re.search(r"<main.*?</main>", res_html, re.S)
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", main_m.group(0) if main_m else res_html[:2000]))
        txt = html.unescape(txt)

        name_m = re.search(r"Registered business name\s+(.+?)\s+Registered business address", txt)
        addr_m = re.search(r"Registered business address\s+(.+?)\s+Search completed", txt)

        record = {
            "vat": vat9,
            "valid": status_slug == "known",
            "status_slug": status_slug,
            "hmrc_name": name_m.group(1).strip() if name_m else None,
            "hmrc_address": addr_m.group(1).strip() if addr_m else None,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "checksum_scheme": scheme,
        }
        self.live_queries += 1
        self.cache[vat9] = record
        self._save_cache()
        return record

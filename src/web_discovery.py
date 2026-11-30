"""domain slug generation, dns check, html/pdf crawling, and website identity check."""

from __future__ import annotations

import re
import socket
import subprocess
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
import fitz
import requests

from src.vat_pipeline import (
    extract_candidates_from_text,
    extract_postcode,
    get_postcode_company_count,
    normalize_crn,
)

LEGAL_SUFFIXES = {
    "LIMITED", "LTD", "PLC", "LLP", "CIC", "INC", "CORP", "LP", "SL", "UK",
    "UNLIMITED", "COMPANY", "CO", "THE",
}
GENERIC_TAIL_WORDS = {
    "SERVICES", "SOLUTIONS", "HOLDINGS", "HOLDING", "GROUP", "ENTERPRISES", "TRADING",
    "CONSULTING", "CONSULTANCY", "MANAGEMENT", "PROPERTIES", "PROPERTY",
    "DEVELOPMENTS", "SYSTEMS", "ENGINEERING", "CONTRACTORS", "BUILDERS",
    "ASSOCIATES", "PARTNERS", "INTERNATIONAL", "INVESTMENTS", "VENTURES",
    "HEALTHCARE", "PRODUCTS", "MANUFACTURING", "ELECTRONICS", "MEDIA",
    "DIGITAL", "TECHNOLOGY", "TECHNOLOGIES", "GLOBAL", "COMMUNICATIONS",
    "RECRUITMENT", "TRAINING", "CARE", "CONSTRUCTION", "LOGISTICS",
    "GARAGE", "MOTORS", "MOTOR", "AUTOMOTIVE", "SALVAGE", "HOLIDAYS", "TRAVEL",
    "LEISURE", "PLAYCENTRES", "FOODS", "FOOD", "EQUITY", "CAPITAL", "FINANCE",
    "FINANCIAL", "WASTE", "ENVIRONMENTAL", "RECYCLING", "WORLDWIDE", "EUROPE",
    "SONS", "SON", "BROTHERS", "BROS",
    "LTD", "LIMITED", "UK", "GB",
}
NONPROFIT_WORDS = {"CHARITY", "TRUST", "FOUNDATION", "SOCIETY", "ASSOCIATION", "CIC"}
PARKED_MARKERS = (
    "domain is for sale",
    "buy this domain",
    "this domain is registered",
    "sedoparking",
    "hugedomains",
    "afternic",
    "dan.com",
    "godaddy.com/domain",
    "domain has expired",
    "parked free",
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def _slug_variants_for_name(name: str, force_nonprofit: bool = False) -> list[str]:
    if not name:
        return []
    clean = re.sub(r"\([^)]*\)", " ", name.upper())
    clean = clean.replace("&", " AND ").replace(".", " ")
    raw_tokens = [re.sub(r"[^A-Z0-9]", "", t) for t in clean.split()]
    raw_tokens = [t for t in raw_tokens if t]

    # strip trailing legal suffixes and leftover conjunctions
    tokens = list(raw_tokens)
    while tokens and tokens[-1] in (LEGAL_SUFFIXES | {"AND"}):
        tokens.pop()
    if tokens and tokens[0] == "THE" and len(tokens) > 1:
        tokens_nothe = tokens[1:]
    else:
        tokens_nothe = tokens

    is_nonprofit = force_nonprofit or any(t in NONPROFIT_WORDS for t in raw_tokens)
    base_tlds = (".org.uk", ".co.uk", ".com", ".uk") if is_nonprofit else (".co.uk", ".com", ".uk")

    candidates: list[str] = []
    for tok_list in (tokens, tokens_nothe):
        if not tok_list:
            continue
        concat = "".join(tok_list).lower()
        if len(concat) >= 3:
            for tld in base_tlds:
                candidates.append(concat + tld)
            if len(tok_list) >= 2:
                hyph = "-".join(tok_list).lower()
                candidates.append(hyph + ".co.uk")
                candidates.append(hyph + ".com")

        # strip generic tail words when a distinctive stem (>=4 chars) stays
        core = list(tok_list)
        while len(core) >= 2 and core[-1] in (GENERIC_TAIL_WORDS | {"AND"}):
            if len(core) == 2 and len(core[0]) < 4:
                break
            core.pop()
        if core != tok_list and core:
            core_concat = "".join(core).lower()
            if len(core_concat) >= 3:
                candidates.append(core_concat + ".co.uk")
                candidates.append(core_concat + ".com")

        # handle initial-prefixed names like "h j banks" -> "banksgroup.co.uk"
        no_initials = [t for t in core if len(t) > 1]
        if no_initials and no_initials != core and len(no_initials) == 1 and len(no_initials[0]) >= 4:
            stem = no_initials[0].lower()
            candidates.append(f"{stem}group.co.uk")
            candidates.append(f"{stem}group.com")

    # dedupe preserving order
    out: list[str] = []
    seen = set()
    for c in candidates:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out[:14]


def generate_domain_candidates(
    company_name: str,
    prev_name: str = "",
    company_category: str = "",
) -> list[str]:
    """generate candidate uk domain slugs from name, previous name, and category."""
    cat_u = (company_category or "").upper()
    force_nonprofit = any(
        k in cat_u for k in ("GUAR", "CHARIT", "COMMUNITY INTEREST", "SOCIETY", "ROYAL CHARTER")
    )
    cands = _slug_variants_for_name(company_name, force_nonprofit=force_nonprofit)
    if prev_name:
        for c in _slug_variants_for_name(prev_name, force_nonprofit=force_nonprofit):
            if c not in cands:
                cands.append(c)
    return cands[:16]


def check_dns(domain: str) -> str | None:
    """resolve domain or www.domain via dns."""
    for host in (domain, f"www.{domain}"):
        try:
            socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            return host
        except OSError:
            continue
    return None


def _strip_www(host: str) -> str:
    h = (host or "").lower().strip(".")
    return h[4:] if h.startswith("www.") else h


def _extract_visible_text(html_bytes: bytes) -> tuple[str, str, list[tuple[str, str]]]:
    soup = BeautifulSoup(html_bytes, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    links: list[tuple[str, str]] = []
    for a in soup.find_all("a", href=True):
        links.append((a["href"].strip(), a.get_text(" ", strip=True)))

    extra_chunks: list[str] = []
    for meta in soup.find_all("meta", content=True):
        mkey = ((meta.get("name") or "") + " " + (meta.get("property") or "")).lower()
        if any(k in mkey for k in ("description", "keywords", "og:title", "og:site_name")):
            extra_chunks.append(meta["content"])

    for sc in soup.find_all("script"):
        st = (sc.get("type") or "").lower()
        sid = (sc.get("id") or "").lower()
        raw_js = sc.string or sc.get_text(" ", strip=True)
        if not raw_js:
            continue
        if "ld+json" in st or "json" in st or "next" in sid or "nuxt" in sid:
            extra_chunks.append(raw_js[:40000])
        elif any(k in raw_js.lower() for k in ("vat", "company number", "registered in")):
            extra_chunks.append(raw_js[:40000])

    for img in soup.find_all("img"):
        for attr in ("alt", "title"):
            val = (img.get(attr) or "").strip()
            if val:
                extra_chunks.append(val)

    # pair table headers with row cells so company no and vat columns stay linked
    for tbl in soup.find_all("table"):
        headers: list[str] = []
        for tr in tbl.find_all("tr"):
            ths = [th.get_text(" ", strip=True) for th in tr.find_all("th")]
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if ths and not tds:
                headers = ths
            elif ths and tds and len(ths) == len(tds):
                for h_txt, d_txt in zip(ths, tds):
                    if h_txt and d_txt:
                        extra_chunks.append(f"{h_txt}: {d_txt}")
            elif headers and tds:
                for idx_col, d_txt in enumerate(tds):
                    if idx_col < len(headers) and headers[idx_col] and d_txt:
                        extra_chunks.append(f"{headers[idx_col]}: {d_txt}")

    for tag in soup(["script", "style", "svg"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    if extra_chunks:
        text = text + " " + " ".join(extra_chunks)
    return title, re.sub(r"\s+", " ", text), links


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        chunks = [page.get_text("text") for page in doc[:12]]
        return re.sub(r"\s+", " ", " ".join(chunks))
    except Exception:
        return ""


def _score_link_priority(url_path: str, anchor_text: str) -> int:
    combo = f"{url_path} {anchor_text}".lower()
    if any(k in combo for k in ("vat", "legal", "imprint", "impressum", "terms", "condition", "t-and-c", "t&c", "tos")):
        return 12
    if any(k in combo for k in ("policy", "policies", "privacy", "cookie", "compliance", "governance", "modern-slavery")):
        return 8
    if any(k in combo for k in ("contact", "about", "company", "who-we-are", "footer", "faq", "delivery", "returns")):
        return 6
    return 0


def _safe_get(
    sess: requests.Session,
    url: str,
    timeout_sec: float,
    max_bytes: int = 1_500_000,
) -> tuple[int, str, str, bytes]:
    """bounded streaming get with size/time cap and curl fallback for tls 1.3."""
    t0 = time.monotonic()
    try:
        with sess.get(url, timeout=(3.0, timeout_sec), allow_redirects=True, stream=True) as r:
            status = r.status_code
            final_u = r.url
            ct = (r.headers.get("Content-Type") or "").lower()
            cl = r.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > max_bytes:
                return status, final_u, ct, b""
            chunks: list[bytes] = []
            total = 0
            for chunk in r.iter_content(chunk_size=16384):
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > max_bytes or (time.monotonic() - t0) > timeout_sec + 1.5:
                    break
            return status, final_u, ct, b"".join(chunks)
    except (requests.exceptions.SSLError, requests.exceptions.ConnectionError) as exc:
        # macos python 3.9 uses libressl 2.8.3 (no tls 1.3), fallback to system curl on ssl/disconnect errors
        if not url.startswith("https://") or isinstance(exc, requests.exceptions.ConnectTimeout):
            raise
        curl_timeout = str(min(4, max(2, int(timeout_sec))))
        proc = subprocess.run(
            [
                "/usr/bin/curl",
                "-sSL",
                "--max-time",
                curl_timeout,
                "--max-filesize",
                str(max_bytes),
                "-A",
                "Mozilla/5.0",
                "-w",
                "\n__CURL_META__:%{http_code}\t%{url_effective}\t%{content_type}",
                url,
            ],
            capture_output=True,
            timeout=int(curl_timeout) + 2,
        )
        raw_out = proc.stdout or b""
        marker = b"\n__CURL_META__:"
        if marker in raw_out:
            body_bytes, meta_bytes = raw_out.rsplit(marker, 1)
            meta_parts = meta_bytes.decode("utf-8", errors="ignore").strip().split("\t")
            st_code = int(meta_parts[0]) if meta_parts and meta_parts[0].isdigit() else 0
            final_u = meta_parts[1] if len(meta_parts) > 1 and meta_parts[1] else url
            ct = meta_parts[2].lower() if len(meta_parts) > 2 else ""
            if st_code > 0:
                return st_code, final_u, ct, body_bytes[:max_bytes]
        raise


def crawl_domain(
    host_or_domain: str,
    max_subpages: int = 6,
    max_pdfs: int = 2,
    timeout_sec: float = 5.5,
) -> dict[str, Any]:
    """fetch homepage, legal/contact subpages, sitemap fallback, and up to 2 pdfs."""
    t_dom = time.monotonic()
    sess = requests.Session()
    sess.headers.update(HEADERS)

    home_status = 0
    home_url = ""
    home_bytes = b""
    last_err = None
    for scheme in ("https", "http"):
        for prefix in ("", "www.") if not host_or_domain.startswith("www.") else ("",):
            url = f"{scheme}://{prefix}{host_or_domain}/"
            try:
                st, fu, _, body = _safe_get(sess, url, timeout_sec)
                if st < 400 and len(body) > 100:
                    home_status, home_url, home_bytes = st, fu, body
                    break
                last_err = f"HTTP {st}"
            except Exception as exc:
                last_err = type(exc).__name__
        if home_bytes:
            break

    if not home_bytes:
        return {
            "reachable": False,
            "final_url": None,
            "parked": False,
            "pages_fetched": [],
            "pdfs_fetched": 0,
            "combined_text": "",
            "page_texts": {},
            "error": last_err or "unreachable",
        }

    base_url = home_url
    base_host = _strip_www(urlparse(base_url).netloc)
    title, home_text, links = _extract_visible_text(home_bytes)
    lower_home = (title + " " + home_text[:2000]).lower()
    raw_head = home_bytes[:1500].decode("utf-8", errors="ignore").lower()
    is_parked = (
        (any(m in lower_home for m in PARKED_MARKERS) and len(home_text.split()) < 250)
        or ('location.href="/lander"' in raw_head)
        or ("location.href='/lander'" in raw_head)
    )

    page_texts: dict[str, str] = {base_url: home_text}
    if is_parked:
        return {
            "reachable": True,
            "final_url": base_url,
            "parked": True,
            "pages_fetched": [base_url],
            "pdfs_fetched": 0,
            "combined_text": home_text,
            "page_texts": page_texts,
            "error": "parked",
        }

    # score internal html and pdf links
    html_candidates: dict[str, int] = {}
    pdf_candidates: dict[str, int] = {}
    for href, atext in links:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        abs_url = urljoin(base_url, href).split("#")[0]
        p = urlparse(abs_url)
        if p.scheme not in ("http", "https"):
            continue
        target_host = _strip_www(p.netloc)
        if target_host != base_host:
            continue
        if p.path.lower().endswith(".pdf"):
            sc = _score_link_priority(p.path, atext) + (5 if any(k in (p.path + atext).lower() for k in ("term", "credit", "invoice", "vat", "account")) else 1)
            pdf_candidates[abs_url] = max(pdf_candidates.get(abs_url, 0), sc)
        else:
            sc = _score_link_priority(p.path, atext)
            if sc > 0 and abs_url.rstrip("/") != base_url.rstrip("/"):
                html_candidates[abs_url] = max(html_candidates.get(abs_url, 0), sc)

    ranked_html = [u for u, _ in sorted(html_candidates.items(), key=lambda kv: (-kv[1], len(kv[0])))]
    fallback_paths = (
        "/contact",
        "/contact-us",
        "/terms",
        "/terms-and-conditions",
        "/policies/terms-of-service",
        "/policies/legal-notice",
        "/privacy-policy",
        "/legal",
        "/about",
        "/about-us",
    )
    for fallback_path in fallback_paths[: (6 if not html_candidates else 10)]:
        fb = urljoin(base_url, fallback_path)
        if fb not in ranked_html and fb.rstrip("/") != base_url.rstrip("/"):
            ranked_html.append(fb)

    fetched_sub = 0
    failed_probes = 0
    for sub_url in ranked_html:
        if fetched_sub >= max_subpages or failed_probes >= 6 or (time.monotonic() - t_dom) > 15.0:
            break
        if sub_url in page_texts:
            continue
        try:
            st, fu, ct, body = _safe_get(sess, sub_url, timeout_sec)
            if st == 200 and ("html" in ct or "text" in ct) and len(body) > 150:
                _, txt, sub_links = _extract_visible_text(body)
                page_texts[fu] = txt
                fetched_sub += 1
                sub_host = _strip_www(urlparse(fu).netloc)
                if sub_host == base_host:
                    for href, atext in sub_links:
                        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                            continue
                        abs_pdf = urljoin(fu, href).split("#")[0]
                        pp = urlparse(abs_pdf)
                        if pp.scheme in ("http", "https") and _strip_www(pp.netloc) == base_host and pp.path.lower().endswith(".pdf"):
                            sc = _score_link_priority(pp.path, atext) + (
                                5 if any(k in (pp.path + atext).lower() for k in ("term", "credit", "invoice", "vat", "account", "iso", "cert")) else 1
                            )
                            pdf_candidates[abs_pdf] = max(pdf_candidates.get(abs_pdf, 0), sc)
            else:
                failed_probes += 1
        except Exception:
            failed_probes += 1
            continue

    # try /sitemap.xml if homepage and subpages had no vat yet
    if (time.monotonic() - t_dom) <= 15.0 and not extract_candidates_from_text("\n".join(page_texts.values()), include_crn=False)["vat_candidates"]:
        try:
            sm_st, _, _, sm_body = _safe_get(sess, urljoin(base_url, "/sitemap.xml"), 3.0, max_bytes=300_000)
            if sm_st == 200 and b"<loc>" in sm_body[:4000]:
                sm_txt = sm_body.decode("utf-8", errors="ignore")
                locs = re.findall(r"<loc>\s*(https?://[^<\s]+)\s*</loc>", sm_txt, re.I)
                sm_html: list[tuple[int, str]] = []
                for loc in locs:
                    lp = urlparse(loc)
                    if _strip_www(lp.netloc) != base_host:
                        continue
                    sc = _score_link_priority(lp.path, "")
                    if lp.path.lower().endswith(".pdf") and sc >= 6:
                        pdf_candidates[loc] = max(pdf_candidates.get(loc, 0), sc + 3)
                    elif sc >= 8 and loc not in page_texts:
                        sm_html.append((sc, loc))
                sm_html.sort(key=lambda x: (-x[0], len(x[1])))
                for _, sm_url in sm_html[:2]:
                    if (time.monotonic() - t_dom) > 15.0:
                        break
                    try:
                        st_sm, fu_sm, _, b_sm = _safe_get(sess, sm_url, timeout_sec)
                        if st_sm == 200 and len(b_sm) > 150:
                            _, txt_sm, _ = _extract_visible_text(b_sm)
                            page_texts[fu_sm] = txt_sm
                    except Exception:
                        continue
        except Exception:
            pass

    pdfs_fetched = 0
    ranked_pdfs = [u for u, _ in sorted(pdf_candidates.items(), key=lambda kv: (-kv[1], len(kv[0])))]
    for pdf_url in ranked_pdfs[:max_pdfs]:
        if (time.monotonic() - t_dom) > 15.0:
            break
        try:
            st_p, fu_p, _, b_p = _safe_get(sess, pdf_url, 7.0, max_bytes=3_500_000)
            if st_p == 200 and b_p[:4] == b"%PDF":
                pdf_txt = _extract_pdf_text(b_p)
                if pdf_txt:
                    page_texts[fu_p] = pdf_txt
                    pdfs_fetched += 1
        except Exception:
            continue

    combined = "\n".join(page_texts.values())
    return {
        "reachable": True,
        "final_url": base_url,
        "parked": False,
        "pages_fetched": list(page_texts.keys()),
        "pdfs_fetched": pdfs_fetched,
        "combined_text": combined,
        "page_texts": page_texts,
        "error": None,
    }


def _extract_core_tokens(raw_name: str) -> list[str]:
    tokens = [re.sub(r"[^A-Z0-9]", "", t) for t in (raw_name or "").upper().split()]
    core = [t for t in tokens if t and t not in LEGAL_SUFFIXES and t not in {"AND", "OF", "IN", "FOR", "THE"}]
    while len(core) >= 2 and core[-1] in {"HOLDINGS", "HOLDING", "GROUP"} and any(len(x) >= 4 for x in core[:-1]):
        core.pop()
    return core


def evaluate_website_identity(
    ch_record: dict[str, Any],
    combined_text: str,
    postcode_company_count: int | None = None,
) -> dict[str, Any]:
    """check if crawled site text matches the target ch company."""
    target_crn = normalize_crn(ch_record["company_number"])
    target_pc = extract_postcode(ch_record.get("postcode") or "")
    cands = extract_candidates_from_text(combined_text)
    page_crns = cands["crn_candidates"]
    conflicting_crns = [c for c in page_crns if c != target_crn]

    upper_text = combined_text.upper()
    crn_digits_only = target_crn.lstrip("0")
    crn_found = (target_crn in page_crns) or bool(
        len(crn_digits_only) >= 6
        and re.search(rf"\b0*{re.escape(crn_digits_only)}\b", upper_text)
        and re.search(r"COMPANY|REGISTERED|REG\.?\s*NO", upper_text)
    )

    pc_found = False
    if target_pc:
        pc_compact = target_pc.replace(" ", "")
        pc_found = bool(re.search(rf"\b{re.escape(pc_compact[:-3])}\s*{re.escape(pc_compact[-3:])}\b", upper_text))

    # check distinctive name tokens on current and previous name
    core_tokens = _extract_core_tokens(ch_record.get("company_name", ""))
    prev_core_tokens = _extract_core_tokens(ch_record.get("prev_name1", ""))
    name_found = bool(core_tokens) and all(re.search(rf"\b{re.escape(t)}\b", upper_text) for t in core_tokens)
    prev_name_found = bool(prev_core_tokens) and all(re.search(rf"\b{re.escape(t)}\b", upper_text) for t in prev_core_tokens)
    any_core_token_found = any(
        len(t) >= 4 and re.search(rf"\b{re.escape(t)}\b", upper_text)
        for t in (core_tokens + prev_core_tokens)
    )

    if pc_found and postcode_company_count is None and target_pc:
        postcode_company_count = get_postcode_company_count(target_pc)
    pc_density = postcode_company_count or 0

    town = (ch_record.get("post_town") or "").upper().strip()
    addr1 = (ch_record.get("addr1") or "").upper().strip()
    street_tokens = [t for t in re.split(r"\W+", addr1) if len(t) >= 4 and not t.isdigit()]
    loc_found = bool(
        (town and len(town) >= 3 and re.search(rf"\b{re.escape(town)}\b", upper_text))
        or any(re.search(rf"\b{re.escape(st)}\b", upper_text) for st in street_tokens[:2])
    )

    shared_postcode_blocked = False
    if crn_found:
        tier = "TIER1_CRN"
        verified = True
    elif pc_found:
        if name_found or prev_name_found:
            tier = "TIER2_POSTCODE"
            verified = True
        elif not conflicting_crns and (any_core_token_found or pc_density < 10):
            tier = "TIER2_POSTCODE"
            verified = True
        else:
            tier = "TIER4_COLLISION"
            verified = False
            shared_postcode_blocked = bool(pc_density >= 10)
    elif (name_found or prev_name_found) and loc_found and not conflicting_crns:
        tier = "TIER3_NAME_TOWN"
        verified = True
    else:
        tier = "TIER4_COLLISION"
        verified = False

    return {
        "identity_tier": tier,
        "identity_verified": verified,
        "crn_on_page": crn_found,
        "postcode_on_page": pc_found,
        "postcode_company_count": pc_density,
        "shared_postcode_blocked": shared_postcode_blocked,
        "name_on_page": name_found,
        "prev_name_on_page": prev_name_found,
        "page_crns": page_crns,
        "conflicting_crns": conflicting_crns,
        "vat_candidates": cands["vat_candidates"],
    }

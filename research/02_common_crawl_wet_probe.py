"""initial probe of one common crawl wet shard (cc-main-2026-43) for uk vat and crn signals."""

from collections import Counter
import gzip
import json
from pathlib import Path
import re
import time
from urllib.parse import urlparse

WET_PATH = Path("research/raw/cc_sample_00000.warc.wet.gz")
OUT_PATH = Path("research/cc_wet_probe_00000.json")

RE_UK_VAT_CTX = re.compile(
    r"(?:VAT(?:\s+Reg(?:istration)?|\s+No\.?|\s+Number|\s+ID)?\s*[:#]?\s*|(?<![A-Z0-9])GB\s*)(\d{3}\s*\d{4}\s*\d{2}|\d{9})(?!\d)",
    re.I,
)
RE_GB_EXPLICIT = re.compile(r"\bGB\s*(\d{3}\s*\d{4}\s*\d{2}|\d{9})\b", re.I)
RE_CRN = re.compile(
    r"(?:Company\s+(?:Reg(?:istration)?\s*)?(?:No\.?|Number)|Registered\s+No\.?|Co\.?\s*Reg\.?\s*No\.?)\s*[:#]?\s*((?:SC|NI|OC|SO|NC|R0)?\d{6,8})\b",
    re.I,
)


def is_valid_uk_vat_checksum(nine_digits: str) -> tuple[bool, str]:
    """check 9-digit uk vat checksum under mod 97 and mod 97/55."""
    if len(nine_digits) != 9 or not nine_digits.isdigit():
        return False, "bad_len"
    if int(nine_digits) == 0:
        return False, "zero_body"
    first7 = int(nine_digits[:7])
    weights = (8, 7, 6, 5, 4, 3, 2)
    s = sum(int(nine_digits[i]) * weights[i] for i in range(7))
    chk = int(nine_digits[7:9])

    def _cd(val: int) -> int:
        rem = val
        while rem > 0:
            rem -= 97
        return abs(rem)

    is_old_range_valid = not (
        (9990001 <= first7 <= 9999999)
        or (100000 <= first7 <= 999999)
        or (9490001 <= first7 <= 9700000)
    )
    mod_old = is_old_range_valid and (_cd(s) == chk)
    mod_new = _cd(s + 55) == chk
    if mod_old and mod_new:
        return True, "both"
    if mod_old:
        return True, "mod97"
    if mod_new:
        return True, "mod9755"
    return False, "fail"


def iter_wet_records(path: Path):
    """yield (url, text) for conversion records in a .warc.wet.gz file."""
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        in_headers = False
        in_body = False
        url = ""
        warc_type = ""
        buf = []
        for line in f:
            if line.startswith("WARC/1."):
                if warc_type == "conversion" and url:
                    yield url, "".join(buf)
                in_headers = True
                in_body = False
                url = ""
                warc_type = ""
                buf = []
                continue
            if in_headers:
                s = line.strip()
                if s == "":
                    in_headers = False
                    in_body = True
                elif line.startswith("WARC-Type:"):
                    warc_type = line.split(":", 1)[1].strip()
                elif line.startswith("WARC-Target-URI:"):
                    url = line.split(":", 1)[1].strip()
            elif in_body:
                buf.append(line)
        if warc_type == "conversion" and url:
            yield url, "".join(buf)


def main() -> None:
    t0 = time.time()
    total_pages = 0
    uk_pages = 0
    uk_hosts = set()
    uk_vat_raw_pages = 0
    uk_vat_valid_pages = 0
    uk_gb_explicit_valid_pages = 0
    uk_crn_pages = 0
    uk_both_pages = 0

    non_uk_gb_explicit_valid = 0
    non_uk_both = 0

    path_buckets = Counter()
    examples_both = []
    examples_vat_only = []
    examples_invalid_checksum = []

    for url, text in iter_wet_records(WET_PATH):
        total_pages += 1
        parsed = urlparse(url)
        host = (parsed.netloc or "").lower().split(":")[0]
        is_uk_tld = host.endswith(".uk")

        if is_uk_tld:
            uk_pages += 1
            uk_hosts.add(host)

            raw_matches = RE_UK_VAT_CTX.findall(text)
            gb_matches = RE_GB_EXPLICIT.findall(text)
            crn_matches = RE_CRN.findall(text)

            valid_vats = []
            for m in raw_matches:
                d = re.sub(r"\s+", "", m)
                ok, mode = is_valid_uk_vat_checksum(d)
                if ok:
                    valid_vats.append((d, mode))
                elif len(examples_invalid_checksum) < 10:
                    examples_invalid_checksum.append((url, d))

            valid_gb = []
            for m in gb_matches:
                d = re.sub(r"\s+", "", m)
                ok, mode = is_valid_uk_vat_checksum(d)
                if ok:
                    valid_gb.append((d, mode))

            if raw_matches:
                uk_vat_raw_pages += 1
            if valid_vats:
                uk_vat_valid_pages += 1
                p = (parsed.path or "/").lower()
                if any(k in p for k in ["term", "condition", "legal", "policy", "policies"]):
                    path_buckets["terms_legal_policy"] += 1
                elif "privacy" in p:
                    path_buckets["privacy"] += 1
                elif "contact" in p or "about" in p:
                    path_buckets["contact_about"] += 1
                elif p in ("", "/"):
                    path_buckets["homepage"] += 1
                else:
                    path_buckets["other"] += 1
            if valid_gb:
                uk_gb_explicit_valid_pages += 1
            if crn_matches:
                uk_crn_pages += 1
            if valid_vats and crn_matches:
                uk_both_pages += 1
                if len(examples_both) < 15:
                    examples_both.append({
                        "url": url,
                        "vats": list({v[0] for v in valid_vats}),
                        "crns": list(set(crn_matches)),
                    })
            elif valid_vats and len(examples_vat_only) < 10:
                examples_vat_only.append({
                    "url": url,
                    "vats": list({v[0] for v in valid_vats}),
                })
        else:
            # check non-.uk pages that still have explicit gb + 9 digits + uk crn
            gb_matches = RE_GB_EXPLICIT.findall(text)
            if gb_matches:
                valid_gb = [re.sub(r"\s+", "", m) for m in gb_matches if is_valid_uk_vat_checksum(re.sub(r"\s+", "", m))[0]]
                if valid_gb:
                    non_uk_gb_explicit_valid += 1
                    crns = RE_CRN.findall(text)
                    if crns:
                        non_uk_both += 1
                        if len(examples_both) < 20:
                            examples_both.append({
                                "url": url,
                                "vats": list(set(valid_gb)),
                                "crns": list(set(crns)),
                            })

    elapsed = time.time() - t0
    res = {
        "wet_file": WET_PATH.name,
        "elapsed_sec": round(elapsed, 2),
        "total_pages": total_pages,
        "uk_pages": uk_pages,
        "uk_unique_hosts": len(uk_hosts),
        "uk_vat_raw_regex_pages": uk_vat_raw_pages,
        "uk_vat_checksum_valid_pages": uk_vat_valid_pages,
        "uk_gb_explicit_valid_pages": uk_gb_explicit_valid_pages,
        "uk_crn_pages": uk_crn_pages,
        "uk_both_vat_and_crn_pages": uk_both_pages,
        "non_uk_gb_explicit_valid_pages": non_uk_gb_explicit_valid,
        "non_uk_both_vat_and_crn_pages": non_uk_both,
        "uk_valid_vat_path_buckets": dict(path_buckets),
        "examples_both": examples_both,
        "examples_vat_only": examples_vat_only,
        "examples_invalid_checksum": examples_invalid_checksum,
    }
    OUT_PATH.write_text(json.dumps(res, indent=2))
    print(json.dumps({k: v for k, v in res.items() if not k.startswith("examples")}, indent=2))
    print("Sample BOTH (VAT + CRN):", examples_both[:5])


if __name__ == "__main__":
    main()

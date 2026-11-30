"""verify common crawl wet crn+vat and eori hits against companies house and hmrc."""

import csv
import http.cookiejar
import io
import json
from pathlib import Path
import re
import time
import urllib.parse
import urllib.request
import zipfile

ZIP_PATH = Path("research/raw/BasicCompanyDataAsOneFile-2026-11-01.zip")
PROBE_PATH = Path("research/cc_wet_probe_00000.json")
OUT_PATH = Path("research/cc_wet_verified_00000.json")


def hmrc_check(opener: urllib.request.OpenerDirector, vat9: str) -> dict:
    url = "https://www.tax.service.gov.uk/check-vat-number/enter-vat-details"
    h = opener.open(url, timeout=15).read().decode("utf-8", errors="ignore")
    m_csrf = re.search(r'name="csrfToken"\s+value="([^"]+)"', h)
    csrf = m_csrf.group(1) if m_csrf else ""
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode({"csrfToken": csrf, "target": vat9}).encode(),
        method="POST",
    )
    resp = opener.open(req, timeout=15)
    rh = resp.read().decode("utf-8", errors="ignore")
    status_slug = resp.geturl().rstrip("/").split("/")[-1]
    main_m = re.search(r"<main.*?</main>", rh, re.S)
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", main_m.group(0) if main_m else rh[:1500]))
    name_m = re.search(r"Registered business name\s+(.+?)\s+Registered business address", txt)
    addr_m = re.search(r"Registered business address\s+(.+?)\s+Search completed", txt)
    return {
        "vat": vat9,
        "valid": status_slug == "known",
        "status_slug": status_slug,
        "hmrc_name": name_m.group(1).strip() if name_m else None,
        "hmrc_address": addr_m.group(1).strip() if addr_m else None,
        "raw_snippet": txt[:250],
    }


def main() -> None:
    probe = json.loads(PROBE_PATH.read_text())
    targets = {}
    for item in probe["examples_both"]:
        for c in item["crns"]:
            c_norm = c.zfill(8) if c.isdigit() else c.upper()
            targets.setdefault(c_norm, []).append(item)

    found_ch = {}
    with zipfile.ZipFile(ZIP_PATH) as zf:
        with zf.open(zf.namelist()[0]) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
            hdr = [h.strip() for h in next(reader)]
            idx_name = hdr.index("CompanyName")
            idx_num = hdr.index("CompanyNumber")
            idx_stat = hdr.index("CompanyStatus")
            idx_post = hdr.index("RegAddress.PostCode")
            idx_addr1 = hdr.index("RegAddress.AddressLine1")
            idx_acc = hdr.index("Accounts.AccountCategory")
            for row in reader:
                if len(row) <= idx_acc:
                    continue
                cn = row[idx_num].strip()
                if cn in targets:
                    found_ch[cn] = {
                        "company_name": row[idx_name].strip(),
                        "status": row[idx_stat].strip(),
                        "postcode": row[idx_post].strip(),
                        "addr1": row[idx_addr1].strip(),
                        "accounts_category": row[idx_acc].strip(),
                    }
                    if len(found_ch) == len(targets):
                        break

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [("User-Agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)")]

    results = []
    vat_cache = {}
    for item in probe["examples_both"]:
        crns_norm = [c.zfill(8) if c.isdigit() else c.upper() for c in item["crns"]]
        ch_records = {cn: found_ch.get(cn) for cn in crns_norm}
        hmrc_records = {}
        for v in item["vats"]:
            if v not in vat_cache:
                time.sleep(0.8)
                vat_cache[v] = hmrc_check(opener, v)
            hmrc_records[v] = vat_cache[v]
        results.append({
            "url": item["url"],
            "ch_records": ch_records,
            "hmrc_records": hmrc_records,
        })

    # also check eori-derived vat from oc-motorsport.co.uk: gb264687169000 -> 264687169
    time.sleep(0.8)
    eori_res = hmrc_check(opener, "264687169")

    OUT_PATH.write_text(json.dumps({"cc_both_verified": results, "eori_test": eori_res}, indent=2))
    print("Verified pairs:", len(results))
    for r in results:
        ch_str = [(k, v["company_name"] if v else None, v["postcode"] if v else None) for k, v in r["ch_records"].items()]
        hm_str = [(k, v["valid"], v["hmrc_name"], v["hmrc_address"]) for k, v in r["hmrc_records"].items()]
        print(f"URL: {r['url'][:55]}")
        print(f"  CH:   {ch_str}")
        print(f"  HMRC: {hm_str}")
    print("EORI test (oc-motorsport GB264687169000):", eori_res)


if __name__ == "__main__":
    main()

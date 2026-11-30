"""build indexed sqlite database of active uk companies and census summary."""

from collections import Counter
import csv
import io
import json
from pathlib import Path
import re
import sqlite3
import time
import zipfile

ZIP_PATH = Path("research/raw/BasicCompanyDataAsOneFile-2026-11-01.zip")
DB_PATH = Path("research/raw/ch_active.sqlite")
CENSUS_PATH = Path("research/ch_census_2026_11.json")


def norm_name(s: str) -> str:
    s = s.upper().strip()
    s = re.sub(r"\bL\s*I\s*M\s*I\s*T\s*E\s*D\b", "LTD", s)
    s = re.sub(r"\bPUBLIC\s+LIMITED\s+COMPANY\b", "PLC", s)
    s = re.sub(r"\bCOMMUNITY\s+INTEREST\s+COMPANY\b", "CIC", s)
    return re.sub(r"[^A-Z0-9]", "", s)


def main() -> None:
    t0 = time.time()
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=OFF")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("""
        CREATE TABLE companies (
            company_number TEXT PRIMARY KEY,
            company_name TEXT,
            norm_name TEXT,
            postcode TEXT,
            addr1 TEXT,
            post_town TEXT,
            country TEXT,
            company_category TEXT,
            accounts_category TEXT,
            incorporation_date TEXT,
            sic1 TEXT,
            mort_charges INTEGER,
            prev_name1 TEXT
        )
    """)

    total = 0
    statuses = Counter()
    active_categories = Counter()
    active_accounts = Counter()
    active_origins = Counter()
    active_reg_country = Counter()
    active_inc_years = Counter()
    active_sic_section = Counter()
    active_has_prev_name = 0
    active_has_mort = 0

    batch = []
    with zipfile.ZipFile(ZIP_PATH) as zf:
        with zf.open(zf.namelist()[0]) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
            hdr = [h.strip() for h in next(reader)]
            idx = {h: i for i, h in enumerate(hdr)}

            i_name = idx["CompanyName"]
            i_num = idx["CompanyNumber"]
            i_stat = idx["CompanyStatus"]
            i_cat = idx["CompanyCategory"]
            i_acc = idx["Accounts.AccountCategory"]
            i_orig = idx["CountryOfOrigin"]
            i_ctry = idx["RegAddress.Country"]
            i_post = idx["RegAddress.PostCode"]
            i_addr1 = idx["RegAddress.AddressLine1"]
            i_town = idx["RegAddress.PostTown"]
            i_inc = idx["IncorporationDate"]
            i_sic1 = idx["SICCode.SicText_1"]
            i_mort = idx["Mortgages.NumMortCharges"]
            i_prev1 = idx["PreviousName_1.CompanyName"]

            for row in reader:
                if len(row) <= i_prev1:
                    continue
                total += 1
                st = row[i_stat].strip()
                statuses[st] += 1
                if st != "Active":
                    continue

                cn = row[i_num].strip()
                name = row[i_name].strip()
                cat = row[i_cat].strip()
                acc = row[i_acc].strip()
                orig = row[i_orig].strip()
                ctry = row[i_ctry].strip().upper()
                post = row[i_post].strip().upper()
                addr1 = row[i_addr1].strip()
                town = row[i_town].strip()
                inc = row[i_inc].strip()
                sic1 = row[i_sic1].strip()
                mort_s = row[i_mort].strip()
                mort = int(mort_s) if mort_s.isdigit() else 0
                prev1 = row[i_prev1].strip()

                active_categories[cat] += 1
                active_accounts[acc] += 1
                active_origins[orig] += 1
                active_reg_country[ctry] += 1
                if len(inc) == 10 and inc[6:].isdigit():
                    active_inc_years[inc[6:]] += 1
                if sic1 and sic1[:5].isdigit():
                    active_sic_section[sic1[:2]] += 1
                elif sic1:
                    active_sic_section[sic1[:30]] += 1
                else:
                    active_sic_section["NONE"] += 1
                if prev1:
                    active_has_prev_name += 1
                if mort > 0:
                    active_has_mort += 1

                batch.append((
                    cn, name, norm_name(name), post, addr1, town, ctry,
                    cat, acc, inc, sic1, mort, prev1
                ))
                if len(batch) >= 50000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO companies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        batch,
                    )
                    batch.clear()

            if batch:
                conn.executemany(
                    "INSERT OR IGNORE INTO companies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    batch,
                )

    conn.execute("CREATE INDEX idx_norm_name ON companies(norm_name)")
    conn.execute("CREATE INDEX idx_acc_cat ON companies(accounts_category)")
    conn.execute("CREATE INDEX idx_postcode ON companies(postcode)")

    conn.execute("CREATE TABLE prev_names (norm_prev_name TEXT, company_number TEXT)")
    prev_rows = conn.execute("SELECT company_number, prev_name1 FROM companies WHERE prev_name1 != ''").fetchall()
    conn.executemany(
        "INSERT INTO prev_names VALUES (?, ?)",
        [(norm_name(p), cn) for cn, p in prev_rows if p],
    )
    conn.execute("CREATE INDEX idx_norm_prev_name ON prev_names(norm_prev_name)")
    conn.commit()
    conn.close()

    active_total = statuses.get("Active", 0)
    summary = {
        "snapshot_file": ZIP_PATH.name,
        "total_rows": total,
        "statuses": dict(statuses.most_common()),
        "active_total": active_total,
        "active_has_previous_name": active_has_prev_name,
        "active_has_mortgage_charges": active_has_mort,
        "active_categories": dict(active_categories.most_common()),
        "active_accounts_category": dict(active_accounts.most_common()),
        "active_country_of_origin": dict(active_origins.most_common(20)),
        "active_reg_country": dict(active_reg_country.most_common(20)),
        "active_inc_year_recent": {y: active_inc_years[y] for y in sorted(active_inc_years.keys())[-15:]},
        "active_top_sic_2digit": dict(active_sic_section.most_common(20)),
        "elapsed_sec": round(time.time() - t0, 2),
    }
    CENSUS_PATH.write_text(json.dumps(summary, indent=2))
    print(f"Built ch_active.sqlite in {summary['elapsed_sec']}s | Active: {active_total:,} | PrevName: {active_has_prev_name:,} ({active_has_prev_name/active_total*100:.1f}%)")


if __name__ == "__main__":
    main()

"""population breakdown of companies house basiccompanydata snapshot."""

from collections import Counter
import csv
import io
import json
from pathlib import Path
import zipfile

ZIP_PATH = Path("research/raw/BasicCompanyDataAsOneFile-2026-11-01.zip")
OUT_PATH = Path("research/ch_census_2026_11.json")


def main() -> None:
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

    with zipfile.ZipFile(ZIP_PATH) as zf:
        csv_name = zf.namelist()[0]
        with zf.open(csv_name) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
            for row in reader:
                total += 1
                st = (row.get("CompanyStatus") or "").strip()
                statuses[st] += 1
                if st != "Active":
                    continue
                active_categories[(row.get("CompanyCategory") or "").strip()] += 1
                active_accounts[(row.get("Accounts.AccountCategory") or "").strip()] += 1
                active_origins[(row.get("CountryOfOrigin") or "").strip()] += 1
                active_reg_country[(row.get("RegAddress.Country") or "").strip().upper()] += 1

                inc = (row.get("IncorporationDate") or "").strip()
                if len(inc) == 10 and inc[6:].isdigit():
                    active_inc_years[inc[6:]] += 1

                sic1 = (row.get("SICCode.SicText_1") or "").strip()
                if sic1 and sic1[:5].isdigit():
                    active_sic_section[sic1[:2]] += 1
                elif sic1:
                    active_sic_section[sic1[:30]] += 1
                else:
                    active_sic_section["NONE"] += 1

                if (row.get("PreviousName_1.CompanyName") or "").strip():
                    active_has_prev_name += 1
                mort = (row.get("Mortgages.NumMortCharges") or "0").strip()
                if mort.isdigit() and int(mort) > 0:
                    active_has_mort += 1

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
    }
    OUT_PATH.write_text(json.dumps(summary, indent=2))
    print(f"Total rows: {total:,} | Active: {active_total:,}")
    print("Statuses:", summary["statuses"])
    print("Active Accounts.AccountCategory:", summary["active_accounts_category"])
    print("Active CompanyCategory (top 10):", dict(list(summary["active_categories"].items())[:10]))
    print("Has previous name:", f"{active_has_prev_name:,} ({active_has_prev_name/active_total*100:.1f}%)")
    print("Has mortgage charges:", f"{active_has_mort:,} ({active_has_mort/active_total*100:.1f}%)")


if __name__ == "__main__":
    main()

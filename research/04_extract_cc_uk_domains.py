"""extract .uk domains and top legal/contact/homepage warc pointers from cc-main-2026-43."""

import gzip
import time
import urllib.request
from pathlib import Path
import duckdb

UK_PART_INDICES = [29, 57, 89, 217, 236, 267, 271, 288]
OUT_PARQUET = Path("research/raw/cc_uk_domains_best.parquet")


def main() -> None:
    t0 = time.time()
    paths = gzip.decompress(
        urllib.request.urlopen(
            "https://data.commoncrawl.org/crawl-data/CC-MAIN-2026-43/cc-index-table.paths.gz"
        ).read()
    ).decode().splitlines()
    warc_paths = [p for p in paths if "subset=warc/" in p]
    urls = ["https://data.commoncrawl.org/" + warc_paths[i] for i in UK_PART_INDICES]

    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute("SET enable_progress_bar=false;")
    con.execute("SET threads=8;")

    # rank pages likely to hold crn and vat disclosures (1=legal/terms, 2=contact/about, 3=privacy, 4=home)
    query = f"""
    COPY (
        WITH uk_rows AS (
            SELECT
                url_host_registered_domain AS domain,
                url_host_name AS host,
                url,
                url_path,
                warc_filename,
                warc_record_offset,
                warc_record_length,
                CASE
                    WHEN regexp_matches(lower(url_path), '^/(terms|legal|imprint|impressum|policies|conditions|company-info|about-us/terms)') THEN 1
                    WHEN regexp_matches(lower(url_path), '^/(contact|about|company)') THEN 2
                    WHEN regexp_matches(lower(url_path), '^/privacy') THEN 3
                    WHEN url_path IN ('/', '') THEN 4
                    ELSE 5
                END AS prio
            FROM read_parquet({urls})
            WHERE url_host_tld = 'uk'
              AND fetch_status = 200
              AND content_mime_detected IN ('text/html', 'application/xhtml+xml', 'application/pdf')
        ),
        ranked AS (
            SELECT *,
                   row_number() OVER (PARTITION BY domain, prio ORDER BY length(url_path), url) AS rn
            FROM uk_rows
        )
        SELECT domain, host, prio, url, url_path, warc_filename, warc_record_offset, warc_record_length
        FROM ranked
        WHERE (prio <= 4 AND rn <= 2) OR (prio = 5 AND rn = 1)
    ) TO '{OUT_PARQUET}' (FORMAT PARQUET, COMPRESSION ZSTD);
    """
    con.execute(query)
    stats = con.execute(f"""
        SELECT COUNT(*) AS rows, COUNT(DISTINCT domain) AS unique_domains,
               COUNT(DISTINCT domain) FILTER (WHERE prio <= 3) AS domains_with_legal_or_contact
        FROM read_parquet('{OUT_PARQUET}')
    """).fetchone()
    print(f"Done in {time.time() - t0:.1f}s -> rows={stats[0]:,}, unique_domains={stats[1]:,}, with_legal_contact={stats[2]:,}")


if __name__ == "__main__":
    main()

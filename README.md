# UK VAT Identifier Discovery — Empirical Research, Proof of Concept & Production Architecture

> **Core Thesis:** Can a high-precision UK company VAT dataset be built from the open web and open e-invoicing/procurement registries without a commercial reference file? **Yes — as a sparse, high-precision enrichment layer (~5–15% of active B2B firms directly from open web crawls + OpenPeppol/TED e-invoicing, and ~15–25% of commercial procurement suppliers with marketplace/PDF/SERP expansion), not as a complete census.** Trying to force high recall by guessing company domains or skipping entity resolution corrupts downstream joins: in our stratified Companies House experiment, **60.0% (`45 / 75`) of reachable guessed domains belonged to the wrong company**, creating a **66.7% (`2 / 3`) naive web false-positive rate** unless gated by on-site Companies House Registration Numbers (CRNs), postcodes, and HMRC entity matching.

---

## Executive Summary & Headline Empirical Numbers

| Experiment / Probe | Scope & Sampling | Key Quantitative Finding | Operational & Modeling Implication |
| :--- | :--- | :--- | :--- |
| **UK Corporate Universe Census** (`BasicCompanyData`, Nov 2026) | `5,711,779` total rows (`5,179,256` `Active`) | `69.2%` of active entities are `MICRO ENTITY` (`1.69M`), `NO ACCOUNTS FILED` (`1.34M`), or `DORMANT` (`557k`); `43,927` are foreign (`FC*`/`OE*`); `9.3%` (`480k`) changed names | Uniform random sampling spends ~70% of crawl budget on shells and micro-entities; `FC*`/`OE*` skews the `FULL` tier; matching must check `PreviousName_1` |
| **Bulk Accounts Dead-End Audit** (`Accounts_Bulk_Data` iXBRL) | `8,437` daily UK filings (`2026-09-05`) | **`0 / 8,437` (`0.00%`)** contain a VAT number; only `1.4%` (`120`) tag `Turnover` | Statutory accounts cannot yield VAT numbers or reliably screen the £90k VAT threshold |
| **Exp A — Supply-Side Common Crawl Shard Audit** | `1` WET shard (`61 MiB`, `21,463` pages, `412` `.uk` domains) | **`48`** `(domain, VAT)` pairs (`100%` zero-keyword shard recall) -> **`48 / 48` (`100%`) HMRC verified (`0` hold-outs)**, **`47 / 48` (`97.92%`) HMRC valid** -> **`47` unique CH companies** (`46 / 47` Grade `A`); **`6.28s–6.33s` total** | Bulk web corpora self-join `CRN + VAT` at `$0` SERP cost (~$1.50–$1.80 compute across all 100k WET shards on AWS `us-east-1` S3); `4 / 4` VAT Group pairs confirmed via CH PSC |
| **Exp B — Demand-Side Stratified CH POC** (Web + `OpenPeppol`) | `N = 150` UK companies (`5` strata x `30`, seed `20261122`) | `96` DNS (`64.0%`), `75` reachable (`50.0%`), **`30` identity-verified (`19.03%` weighted)**, **`66.7%` (`2 / 3`) naive web FP rate** vs **`0%` gated FP**, **`3` verified VATs (`2.06%` all UK / `3.19%` active trading)** in **`54.98s`** | Two-stage filtering (`TIER4_COLLISION` + HMRC entity matching) blocks collisions like `micron.com` & `adam.co.uk -> cicontinuity.co.uk`, while OpenPeppol recovers `MICRON SEMICONDUCTOR LTD` (`376871014`) |
| **Exp C — Controlled Hop-2 Domain Bridge** (*Find a Tender*) | `N = 60` active `GB-COH` B2B suppliers with corporate email domains | **`55 / 60` (`91.7%`)** reachable, **`46 / 60` (`76.7%`)** identity-verified, **`12 / 60` (`20.0%`)** checksum-valid VAT on site (**`10 / 60 = 16.67%` verified positive**, **`10 / 10` Grade `A`**, **`12 / 12 = 100%` HMRC valid**, `2` PSC-confirmed sibling flags, `0` hold-outs) | TLS 1.3 `curl` fallback recovered `574171535` (`evolvehousing.org.uk`) & `882235907` (`a-ets.co.uk`); `43 / 55` (`78.2%`) reachable sites omit VAT publicly, and HMRC caught `SC114142`'s stale `PEPPOL_PREV_NAME` VAT |
| **Multi-Registry Direct VAT Index** (`OpenPeppol` + `EU TED eForms` + `Wikidata`) | `9.96M` Peppol Business Cards + `3,366` TED UK notices + Wikidata `P3608` | **`19,602` active CH companies** directly linked with checksum-valid UK VATs in SQLite (`19,329` Peppol [incl. `427` `prev_names`, `46` `GB`-CRNs], `160` TED eForms, `113` Wikidata); HMRC sample audit: **`16 / 17` (`94.1%`) valid, `16 / 16` (`100%`) positive** | ~223x larger than Wikidata alone; bypasses Hop 1 & Hop 2 for B2B/NHS suppliers whose sites omit VAT (`01694255` `376871014`, `06520013` `932547615`), while showing why HMRC verification stays mandatory (`SC114142` `481234360` deregistered) |
| **Open-Data Hop-1 Domain Bridge** (`CC` + `Wikidata` + `ROR` + `FTS` + `TED`) | E&W Charity Reg + Wikidata `P2622` + ROR CC0 + FTS + TED + Peppol | **`31,666` active CH companies** mapped to corporate domains (`25,107` Charity Commission, `4,489` Wikidata, `1,351` ROR CC0, `503` FTS, `191` TED, `25` Peppol) | Solves Hop 1 at `$0` SERP cost for `31k+` PLCs, R&D firms, public suppliers, and charitable companies with non-obvious domains (`07127101 -> nras.org.uk`, `02174990 -> softcat.com`) |
| **Exp D — EU VIES Cross-Border Benchmark** (`XI`, `GB`, `DE`, `FR`) | `120` `NI*` companies + `2` CC `NI*` + `GB`/`DE`/`FR` benchmarks | **`3 / 3`** `NI*` valid on `XI` VIES (`NI001071`, `NI710297` `quzo.co.uk`, `NI019993` `shelbournemotors.com`) + `TESCO PLC`; `DE` returns `valid: true` with `name: "---", address: "---"`; `FR` SIREN `775670417` derives `FR81775670417` | UK HMRC returns full name and address (with 32-char splits & `C/O` quirks); Germany has easy discovery (`Impressum`) but blind verification |

---

## Part 1: Research — Sources Tested, Viable Paths, and Quantified Dead Ends

### 1.1 Anatomy of the UK Baseline (`BasicCompanyDataAsOneFile-2026-11-01.zip`)
A complete scan of the November 2026 Companies House snapshot ([`research/01b_build_ch_sqlite.py`](research/01b_build_ch_sqlite.py) -> [`research/ch_census_2026_11.json`](research/ch_census_2026_11.json)) explains the structural gap noted in the prompt (*"~4.2M live companies vs ~2.18M VAT registrations"*):

- **Status filtering:** Out of `5,711,779` rows, `5,179,256` are `Active`, `417,325` are `Active - Proposal to Strike off`, and `107,871` are in `Liquidation`.
- **Why most UK companies are not VAT-registered:** Among the `5,179,256` `Active` rows:
  - `MICRO ENTITY`: **`1,686,224` (`32.6%`)** — many trading below the £90,000 VAT registration threshold.
  - `NO ACCOUNTS FILED`: **`1,342,126` (`25.9%`)** — predominantly recent incorporations (`650,524` incorporated in 2026 through Nov 1; `623,107` in 2025).
  - `DORMANT`: **`557,408` (`10.8%`)** — legally non-trading (`0%` expected VAT rate).
  - `TOTAL EXEMPTION FULL`: **`1,230,643` (`23.8%`)** and `UNAUDITED ABRIDGED`: **`148,847` (`2.9%`)** — core active SME trading base.
  - `FULL` (`79,059`) + `SMALL` (`62,361`) + `AUDIT EXEMPTION SUBSIDIARY` (`34,872`) + `GROUP` (`27,160`) + `MEDIUM` (`6,209`) = **`209,661` (`4.0%`)** — larger commercial firms where VAT registration approaches 100% (except VAT-exempt financial/insurance/property entities and subsidiaries inside parent VAT groups).
- **Non-trading / VAT-exempt SIC concentration:** The top 2-digit SIC code is `68` (Real Estate, **`609,863`** firms), followed by `64` (Financial/Holding, **`191,024`**) and `99` (Dormant, **`96,008`**). Residential property and financial intermediation are predominantly VAT-exempt under UK law.
- **Data quality traps caught before sampling:**
  1. **Foreign Establishments (`FC*`, `OE*`):** `BasicCompanyData` mixes `13,762` `FC*` foreign establishments and `30,165` `OE*` overseas entities into active `FULL` rows (e.g., `FC036336 "FELDA EUROPE" S.R.L.`, `FC018262 "AUTOCONTEX" AUTOMOBIL CONTAINER EXPRESS GMBH`), many lacking UK postcodes. Filtering to UK-domiciled active entities with a valid postcode yields **`5,063,702`** entities (`5,062,803` across our 5 account-tier strata).
  2. **Leading-whitespace CSV headers:** Raw column names contain leading spaces (`' CompanyNumber'`, `' PreviousName_1.CompanyName'`). Unstripped `DictReader` calls silently drop `PreviousName_1` (`480,308` active companies = **`9.3%`** changed names).
  3. **Virtual-Office & Formation-Agent Postcode Concentration (`47.9%` of UK companies):** Out of `5,089,757` active entities with postcodes, **`563,767` (`11.1%`)** sit in `140` high-density postcodes (`>= 1,000` firms at one postcode, led by `WC2H 9JQ` = **`84,042`** and `EC1V 2NX` = **`68,107`**), `1,743,930` (`34.3%`) share a postcode with `>= 100` firms (`5,262` accountant/virtual-office postcodes), and **`2,439,849` (`47.9%`)** share a postcode with `>= 20` firms. Unchecked postcode matching risks colliding unrelated tenant companies.

### 1.2 Quantified Dead Ends (What Failed & Exact Evidence)

| Source Tested | What Was Run / Sample Size | Exact Result Observed | Why It Failed / Disqualification Reason |
| :--- | :--- | :--- | :--- |
| **Companies House `Accounts_Bulk_Data` (iXBRL)** | Downloaded `Accounts_Bulk_Data-2026-09-05.zip` (`67.5 MiB`), scanned all `8,437` filings | **`0 / 8,437` (`0.00%`)** VAT numbers; `543` (`6.4%`) mention `"VAT"` only in accounting policy boilerplate; `120` (`1.4%`) tag `Turnover` | UK statutory accounts omit VAT IDs; micro/small filleted accounts (FRS 105 / FRS 102 1A) legally omit P&L turnover. Only external links were `icaew.com` / `accaglobal.com` |
| **Contracts Finder & Find a Tender OCDS APIs (direct VAT)** | Queried 100 Contracts Finder + 100 Find a Tender latest OCDS releases (`153` supplier records) | **`0` VAT identifiers**, `0` structured `contactPoint.url` fields | UK OCDS procurement feeds identify suppliers via `GB-COH` and `GB-PPON`, never `GB-VAT`. *(However, FTS proved a 96.4% email-domain bridge — see §1.3)* |
| **The Gazette (Insolvency Notices)** | Queried `noticetypes=2450` JSON feed + scraped 5 full corporate winding-up notices | `3 / 5` listed CRNs; **`0 / 5` contained VAT numbers**; rapid `/data.json` calls returned `HTTP 429` | Statutory winding-up/CVL notices identify companies by CRN and registered office, not VAT number |
| **UK Gov Transparency Spend >£25k CSVs** | Inspected GOV.UK Cabinet Office spend collection (`621` CSVs; sampled Jul–Sep 2026 headers) | Columns: `Ref, Entity, Date, Expense Type, Supplier, Transaction number, Amount` — **`0` VAT / `0` CRN** | Public spend disclosures list raw supplier names and internal ERP transaction numbers only |
| **Wikidata SPARQL (`query.wikidata.org`)** | Live SPARQL count of items with `wdt:P2622` (Companies House ID) + `P3608` (VAT) + `P856` (website) | `8,415` CH entities (`0.16%` of active UK firms); `4,848` websites; **`147` VAT numbers (`0.003%`)** | Severe coverage skew toward FTSE PLCs and cultural institutions |
| **GLEIF LEI API (`api.gleif.org`)** | Queried `filter[entity.legalAddress.country]=GB` | `234,862` GB LEIs (`~4.5%` of CH); exposes `registeredAs` (CRN) but **no website, no VAT** | ISO 17442 schema does not store tax/VAT IDs; useful only for parent-child corporate hierarchy resolution |
| **Nominet `.uk` RDAP (`rdap.nominet.uk`)** | Tested `rdap.nominet.uk/uk/domain/draindepot.co.uk` | Returned `"rdapConformance": ["redacted", "rdap_level_0"]` + ToS banning high-volume automation | Post-GDPR redaction hides registrant details; anti-automation ToS prevents bulk CRN/domain matching |
| **Third-Party Aggregator (`vat-lookup.co.uk`)** | Inspected `robots.txt`, homepage HTML, `/search/?q=TESCO` | `robots.txt` sets `Disallow: /verify/vat_check.php/...`; `/search/` returns `404` | Legacy ad-supported cache (`datalog.co.uk`) with unclear provenance and explicit anti-crawl `robots.txt` |
| **Unauthenticated Search Engine Scraping** | Tested `html.duckduckgo.com/html/` on 10 sequential company queries (`1.5s` delay) | Queries 1–3 `HTTP 200`; **Queries 4–10 blocked (`HTTP 202 anomaly=True`, `0` links)**; Bing returned bot-check flags | Unauthenticated SERP HTML scraping fails immediately; requires commercial Search APIs in production (Part 3) |
| **Other UK Registers & Bulk APIs Checked** | Probed `uktradeinfo.com`, `ICO Register`, `Overpass OSM`, `CH REST API`, `FCA`, `CQC` | `uktradeinfo` omits VAT/EORI by policy; `ICO` gated by Cloudflare JS (no website column); `Overpass` `HTTP 502`/timeout on UK-wide `ref:vatin`; `CH API` `401`; `FCA` `403`; `CQC` `502` | Cannot serve as standalone unauthenticated bulk VAT sources |

### 1.3 Viable Channels & Open-Data Bridges

1. **Common Crawl Columnar Parquet + WET Bulk Scan (`CC-MAIN-2026-43`):**
   - **Parquet Shard Localization:** Reading the Parquet footer metadata of all `300` `subset=warc` index files over DuckDB `httpfs` (`21.2s`) showed that **100% of `.uk` URLs sit in `8` of the `300` Parquet shards** (`[29, 57, 89, 217, 236, 267, 271, 288]`). Querying `part-00267` alone scanned **`7,099,671` `.uk` pages across `159,763` unique `.uk` domains** (`119,342` legal/terms/contact/privacy/about URLs) in **`2.48s`**.
   - **Operational Constraint:** Rapid concurrent HTTP range reads from `data.commoncrawl.org` triggered **CloudFront `HTTP 403` rate-limiting**, showing why production bulk processing belongs inside **AWS `us-east-1` reading `s3://commoncrawl/` directly** ($0 S3 egress, no CloudFront WAF).
   - **Same-Page `CRN + VAT` Self-Join (UK Statutory Hook):** Under the *Companies (Trading Disclosures) Regulations 2008* and *Electronic Commerce Regulations 2002*, online UK sellers and service providers frequently publish **both** their Companies House number and VAT number in footers, terms, or about pages. Scanning a single `61 MiB` WET shard (`21,463` pages) yielded **`40` `(domain, VAT)` pairs where CRN and VAT co-occurred on the same domain** — including opaque trading brands like `exambeacon.com` -> `EXAM PAPERS PLUS LTD` and `aliestreet.com` -> `TIFFANY ROSE LIMITED`.
2. **Adjacent Identifier — UK EORI (`GB` + `9-digit VAT` + `000`):**
   - UK VAT-registered importers/exporters receive a GB EORI constructed deterministically as `GB` + `9-digit VAT` + `000`. In our WET shard, `oc-motorsport.co.uk` published `GB264687169000` (without a standard VAT label), which yielded `264687169` — confirmed valid on both the HMRC VAT checker and the HMRC EORI checker (`OC MOTORSPORT LTD`).
3. **Open-Data Hop-1 Domain Bridges — *Charity Commission*, *Wikidata*, *ROR CC0*, *Find a Tender*, *EU TED* & *OpenPeppol* (`OGL v3.0` / `CC0`):**
   - Although procurement notices lack VAT numbers, **`27 / 28` (`96.4%`)** of `GB-COH` suppliers in our initial 100-release probe exposed their **corporate email domain** in `contactPoint.email` (`KAAMIL EDUCATION LTD` -> `daryelcare.co.uk`, `SFJ Awards Ltd` -> `wdtrust.org.uk`). Combining the **Charity Commission for England & Wales** (`OGL v3.0`), **Wikidata `P2622 -> P856`** (`CC0`), **Research Organization Registry (ROR CC0)** (`6,118` non-education UK orgs), **Find a Tender OCDS** (`OGL v3.0`), **EU TED eForms API v3**, and **OpenPeppol** via [`research/05_build_open_domain_bridges.py`](research/05_build_open_domain_bridges.py) and [`research/07_build_ted_wikidata_ror_index.py`](research/07_build_ted_wikidata_ror_index.py) indexed **`31,666` active Companies House firms** with corporate domains (`25,107` Charity Commission, `4,489` Wikidata, `1,351` ROR CC0, `503` FTS, `191` EU TED, `25` Peppol) in `ch_active.sqlite`.
4. **HMRC Verifier Mechanics & Empirical Rate Limit Boundary:**
   - **API v1 vs v2:** HMRC **retired API v1 on 17 February 2025**. API v2 requires Developer Hub registration (~2 weeks), OAuth 2.0, and restricts usage to *"the sole purpose of allowing traders to do due diligence on VAT-registered businesses"*.
   - **Public Web Checker (`tax.service.gov.uk/check-vat-number/enter-vat-details`):** Works via session cookie + `csrfToken` POST without CAPTCHA, **but enforces an empirical rolling IP cap of 40 lookups**, after which Envoy (`x-envoy-upstream-service-time: 3`) returns `HTTP 429` and refills gradually at **~1 lookup every ~4m22s** (lookup #41 succeeded 4m21s after #40, and 3 more tokens cleared ~13 minutes later before #45 hit `429`).
   - **Mainframe String Quirks Observed Live:** HMRC outputs wrap at 32 characters mid-word (`"PESTCONTROL.CO.UK (RH) LIMIT ED"`, `"PAUL JACKSON LANDSCAPING & F ENCING LTD"`, `"THE BEAUTY ROOM (SPALDING) L IMITED"`, `"BSRIA LT D"`), append accountant `C/O` suffixes (`"TOUCH-BASE LTD C/O SSM ACCOUNTANTS LTD"`), spell out numerals (`"TEN OUT OF TEN"` vs `"10 OUT OF 10"`), and report the *principal place of business* postcode rather than the Companies House *registered office* postcode.
5. **Multi-Registry Direct VAT Index — *OpenPeppol* + *EU TED eForms* + *Wikidata `P3608`* ([`research/06_build_peppol_uk_index.py`](research/06_build_peppol_uk_index.py), [`research/07_build_ted_wikidata_ror_index.py`](research/07_build_ted_wikidata_ror_index.py)):**
   - Because NHS Supply Chain and pan-European public procurement mandate Peppol BIS 3.0 / TED eForms, UK B2B suppliers register their tax and legal identifiers publicly in `https://directory.peppol.eu/export/businesscards-csv` and `https://api.ted.europa.eu/v3/notices/search`.
   - Streaming **`9,964,287`** global Peppol Business Cards (`23,713` UK rows, **`22,727` unique UK VATs**) and joining via `GB`-prefixed `OrgNr` CRNs, cleaned department/`T/A`/`CIC` names, and our `480,308`-row `prev_names` table linked **`19,329` active Companies House firms**, while single-winner UK **EU TED eForms** (`1,029` notices -> `+160` CH VATs) and **Wikidata `P2622 + P3608`** (`+113` net-new CH VATs) brought the SQLite `peppol_vats` index to **`19,602` active UK Companies House firms**.
   - **Live HMRC Audits (`16 / 17 = 94.1%` Valid & `100%` of Valid Matched Positive; `1` Stale Rebrand Caught):** Across `13` OpenPeppol audits (including PSC-proven `03942728 BSRIA LIMITED -> 00632760`, `00883094 LONDON CONTEMPORARY DANCE`, and `00986729 LONDON AND SOUTH EAST UNIVERSITY GROUP`) and `4` `TED` / `Wikidata` checks (`REED EXHIBITIONS`, `TOTAL SKILLS`, `MANAGING GENERAL AGENTS' ASSOCIATION`, `FORRESTER RESEARCH`), **`16 / 16` HMRC-valid entries resolved as positive Grade `A`/`B` matches**, while **`SC114142 BELL GROUP LTD` (`481234360`, linked via prior name `Bell Decorating Group Ltd`) returned `valid: False` on HMRC** — showing concretely why even official e-invoicing registries require HMRC verification. OpenPeppol also directly recovers **`01694255 MICRON SEMICONDUCTOR LIMITED`** (`376871014`) and **`06520013 C & M RAPID LIMITED`** (`932547615`) in Experiment B.

---

## Part 2: Proof of Concept & Empirical Evaluation

### 2.1 Pipeline Architecture ([`src/vat_pipeline.py`](src/vat_pipeline.py), [`src/web_discovery.py`](src/web_discovery.py))
1. **Checksum Gate (`validate_uk_vat_checksum`):** Implements both **Modulus 97** (excluding reserved ranges `100000–999999`, `9490001–9700000`, `9990001–9999999`) and **Modulus 97/55** (post-2009 series), rejecting ~97.9% of random 9-digit strings (phone numbers, PO numbers, CRNs) before any network call.
2. **Multi-Signal Candidate Extraction (`extract_candidates_from_text`):** Uses a C-level substring pre-check (including Schema.org `vatID`/`taxID` and multilingual EU/Welsh labels) + `RE_PRECHECK_9DIG` + two-pass `include_crn` flag, strips zero-width Unicode separators (`\u200b\u200c\u200d\ufeff`), extracts `eori_derived` (`(GB|XI)\d{9}000`), `explicit_gb` (`(GB|XI)\d{9}`), multi-token `vat_context` (`VAT Registration Number:`, `VAT Reg. No.`, `Our VAT number is`, `Tax ID`, Schema.org `taxID`/`vatID`, `.ukVAT`), and `RE_VAT_MULTILINGUAL` (`TVA`, Welsh `TAW`, `USt-IdNr.`, `Partita IVA`, `BTW` while rejecting foreign `FR`/`DE` prefixes), plus `England & Wales` / French (`enregistrée en Angleterre`) / Welsh (`Cofrestredig yng Nghymru`) CRNs, `legal_entity_names`, UK postcodes, and UK regulatory corroboration.
3. **Multi-Registry Lookup, Open-Data Domain Bridge & Crawler (`lookup_peppol_vats` + `lookup_domain_bridge` + `evaluate_website_identity`):** Queries **`19,602`** registry VATs (`peppol_vats`) and **`31,666`** open-data `CRN -> domain` mappings (`domain_bridges`) in `<2.5 ms`; strips dot-initials and trailing `"AND"` / `"HOLDINGS"` / `"GROUP"` words and enables `.org.uk` slugs for non-profit `company_category` records (`GUAR`/`CHARIT`/`CIC` -> `FAMOUS TRAINS LTD -> famoustrains.org.uk`); checks up to `4` thread-safe DNS candidates; falls back to system TLS 1.3 `curl` (`-A Mozilla/5.0 --max-time 4`) only on HTTPS `SSLError` or disconnect errors (working around Python 3.9's LibreSSL 2.8.3 TLS 1.3 gap while respecting HTTP `403`/`429` status codes); enforces wall-clock tarpit caps (`timeout + 1.5s` per GET, `15s` per domain) + `1.5 MB` byte limit; fetches up to `6` subpages + `/sitemap.xml` fallback + up to `2` PDFs; preserves rich HTML + horizontal `<table>` header-cell pairs; blocks `TIER2_POSTCODE` on high-density virtual-office postcodes (`pc_density >= 10`); and classifies sites into Tiers 1–4.
4. **HMRC Verification, 2-Hop PSC Ownership Check & Third-Party VAT Filter (`HMRCVerifier` + `verify_corporate_group_link` + `audit_batch_cardinality`):** Fails fast (`max_retries_on_429=0`) on `HTTP 429`, supports deterministic `HMRC_CACHE_ONLY=1` offline audits, queries indexed `norm_name` + `prev_names` (`480,308` renamed companies) + `idx_postcode` (`1,126x` SQLite speedup, capped at `<= 500` firms/postcode), repairs 32-char `L\s*I\s*M\s*I\s*T\s*E\s*D` / `L\s*T\s*D` splits, verifies corporate group/parent ownership up to 2 hops via Companies House PSC (`data/cache/ch_psc_cache.json`, `25` statutory records, including `DIRECT_PSC_*` parent proofs regardless of footer CRN), rejects unrelated third-party footer VATs (`UNRELATED_THIRD_PARTY_VAT` + `audit_batch_cardinality`), isolates registry VAT resolution from collided page CRNs (`discover_vat_cli.py`), and assigns calibrated `confidence_score` and `quality_grade`.

**Key Design Choices (Why These Methods Over Common Alternatives):**
- **Indexed SQLite (`ch_active.sqlite`) over in-memory Pandas or the CH REST API:** Loading 5.18M rows into Pandas adds ~3.5–4 GB RAM and 15–25s startup latency per run, while the Companies House REST API caps throughput at 600 requests / 5 min. Local SQLite B-tree indexes (`company_number`, `norm_name`, `prev_names`, `postcode`) have zero startup overhead and resolve postcode/name lookups in `2.3 ms` (`1,126x` faster than a scan).
- **DuckDB Parquet footer range reads over full index downloads or Athena:** Reading Parquet column min/max footers over HTTP `Range` isolated the `8 / 300` `.uk` shards of `CC-MAIN-2026-43` in `21.2s` without downloading ~300 GB of index files.
- **Streaming `requests` + `lxml` + `PyMuPDF` (`fitz`) over headless browsers in the POC pass:** Headless Chromium requires 300–500 MB RAM and 5–15s/page; bounded HTTP streaming (`1.5 MB` cap, `15s` monotonic per-domain deadline against slow-drip tarpits, targeted `/usr/bin/curl` fallback for TLS 1.3-only hosts on macOS LibreSSL) plus C-backed `lxml` and `PyMuPDF` crawls 150 multi-page/PDF targets in `55s`, keeping headless rendering for Stage 3 JS-only storefronts.
- **Deterministic 4-tier identity gate + postcode density check over LLM classification:** Because `60.0%` of reachable guessed domains are homonym collisions (`micron.com`) and virtual-office postcodes like `WC2H 9JQ` host `84,042` active companies, an LLM reading page copy is prone to brand-name hallucinations and lacks register density context. Checking statutory CRNs, SQLite postcode density (`< 10`), and core name tokens achieves `0%` false positives at `$0` inference cost.
- **`rapidfuzz.fuzz.token_sort_ratio` + 2-hop PSC traversal over `token_set_ratio` or strict equality:** `token_set_ratio` has a subset trap (`"FENWICKS ESTATES LTD"` scores `100.0` against `"FENWICKS ESTATES (LEE AND GOSPORT) LTD"`), while strict name matching drops valid VAT Groups (`25%` of verified B2B hits in Exp C). Pairing `token_sort_ratio` with 2-hop Companies House PSC checks retains genuine corporate groups while filtering out third-party web-agency footer VATs.
- **Stratified sampling + Horvitz–Thompson + Wilson 95% CIs over simple random sampling + Wald intervals:** Uniformly sampling 150 UK companies spends ~104 draws on micro, dormant, and unfiled shells while leaving ~4 `FULL`/`GROUP` firms; 30-per-stratum sampling gives balanced resolution per tier, Horvitz–Thompson recovers unbiased population projections, and Wilson score intervals remain well-behaved near `0%` and `100%` where Wald intervals break down.

### 2.2 Experiment A — Supply-Side Common Crawl Audit ([`scripts/01_common_crawl_full_audit.py`](scripts/01_common_crawl_full_audit.py))
Scanning all `21,463` pages in `cc_sample_00000.warc.wet.gz` (`61 MiB`, `445` `.uk` pages, `412` unique `.uk` domains) runs in **`6.27s` WET scan + `0.06s` indexed SQLite & PSC linkage = `6.33s` total in `HMRC_CACHE_ONLY=1` mode** (`23.8x` faster than an unindexed single-pass baseline of `150.46s`):

- **Extracted `(domain, VAT)` pairs:** **`48`** (`vat_context`: `48`, `explicit_gb`: `21`, `eori_derived`: `1`; multi-label) — `+41.2%` over a single-word English `VAT` regex (`34` pairs), reaching **`0` missed valid-checksum numbers (`100%` zero-keyword shard recall)** across all `21,463` pages, including translated `.uk`/UK corporate pages (`nras.org.uk` `/fr/` `TVA : 371541506` and `thetrainline.com` `/de/` `USt-IdNr.: 791726106`).
- **HMRC Verification Rate (`100%` Verified, Zero Hold-Outs):** **`48 / 48` (`100.0%`)** pairs verified live against HMRC (**`47 / 48 = 97.92%` valid**, `95%` Wilson CI: `[89.10%, 99.63%]`; `0` `UNVERIFIED_HMRC_RATE_LIMITED`). The sole invalid number across all `48` pairs (`748852779` on a 2014 `zensoftware.co.uk` blog post) belonged to CRN `04097823` (`Active - Proposal to Strike off`).
- **Companies House Linkage (1-to-1 Bijection Across All 47 HMRC-Valid Pairs):** **`47 / 47` (`100%`)** of HMRC-valid pairs mapped cleanly to **`47` unique active UK companies** (`max_distinct_crns_per_vat = 1`, `0` cardinality anomalies):
  - `40` pairs via **`PAGE_CRN_JOIN`** (same-page `CRN + VAT`, including `999inks.co.uk`, `helsbysports.co.uk`, `polymax.co.uk`, `quzo.co.uk` [`NI710297`, HMRC + VIES `XI267755458`], `tjcarsales.co.uk`, `firststep.ltd` [`07140080`], `funkifabrics.com` [`00817040 FRIEDMAN'S LIMITED`], `shelbournemotors.com` [`NI019993`, HMRC + VIES `XI810330978`], `vittascientific.com` [`13546793 VITTA GROUP LIMITED` -> PSC-verified parent `09261556 SPECIALIST HEALTH SOLUTIONS LIMITED`], and `nras.org.uk` [`07127101 THE NATIONAL RHEUMATOID ARTHRITIS SOCIETY` via French footer])
  - `7` pairs via **`HMRC_REVERSE_CH_JOIN`** (`clevertouch.com`, `gasgas.com`, `oc-motorsport.co.uk` via EORI `GB264687169000`, `awdry.law` -> `OC434696 AWDRY LAW LLP` via indexed `prev_names` `"AWDRY BAILEY & DOUGLAS LLP"`, `cellderma.com` -> `12758350 CELLDERMA LTD`, `tyre-shopper.co.uk` -> `00103161 HALFORDS LIMITED`, and `thetrainline.com` -> `03846791 TRAINLINE.COM LIMITED`)
  - `1` pair via **`HMRC_OVERRIDE_PAGE_CRN_TYPO`** (`fenwicks-estates.co.uk` -> `12870350`)
- **Entity Resolution & Match Quality Grades:** `EXACT_MATCH` = **`42`**, `VAT_GROUP_OR_PARENT_MATCH` = **`4`** (**`4 / 4 = 100%` proven via Companies House PSC**: `00889832 -> 00636445 Wolseley UK`, `08930241 & 03327360 -> 09206065 Constellation Software UK`, `07969715 -> 02631064 Citizens Advice Gateshead`, `13546793 -> 09261556 Specialist Health Solutions`), `ACCOUNTANT_CO_MATCH` = **`1`**, `HMRC_INVALID` = **`1`**. Quality grades: **`46 / 47` (`97.87%`) Grade `A`** (`42` `A_EXACT_STATUTORY`, `4` `A_PSC_GROUP_VERIFIED`) + `1` `B_CORROBORATED`.

### 2.3 Experiment B — Demand-Side Stratified Sample (`N = 150`, [`scripts/02_stratified_sample_poc.py`](scripts/02_stratified_sample_poc.py))
We drew a reproducible (`seed = 20261122`), mutually exclusive stratified sample of `N = 150` UK-domiciled active companies (`30` per stratum) from the `5,062,803` clean Companies House universe, enabling **Horvitz–Thompson population reweighting** without cherry-picking:

| Stratum (`n = 30` each) | UK Population ($N_h$) | DNS Resolved | Reachable Non-Parked | Identity Verified (`T1/T2/T3`) | Domain Collisions (`T4`) | Web VAT Cands | Naive Web FP Rate | Gated Web VAT | Peppol VAT | Combined Verified VAT |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `S1_LARGE_GROUP_FULL` | `142,171` | `18` (`60.0%`) | `17` (`56.7%`) | **`11`** (`36.7%`) | `6` | `0` | — | `0` | `0` | **`0`** (`0.0%`) |
| `S2_SME_SMALL_ABRIDGED` | `212,557` | `19` (`63.3%`) | `13` (`43.3%`) | **`1`** (`3.3%`) | `12` | `0` | — | `0` | **`1`** | **`1`** (`3.3%`) |
| `S3_SME_TOTAL_EXEMPTION` | `1,230,255` | `24` (`80.0%`) | **`21`** (`70.0%`) | **`8`** (`26.7%`) | `13` | `1` | `100%` (`1/1`) | `0` | **`1`** | **`1`** (`3.3%`) |
| `S4_MICRO_ENTITY` | `1,685,657` | `16` (`53.3%`) | **`13`** (`43.3%`) | **`6`** (`20.0%`) | `7` | `2` | `50.0%` (`1/2`) | **`1`** | `0` | **`1`** (`3.3%`) |
| `S5_DORMANT_OR_NEW` (15+15) | `1,792,163` | `19` (`63.3%`) | `11` (`36.7%`) | **`4`** (`13.3%`) | `7` | `0` | — | `0` | `0` | **`0`** (`0.0%`) |
| **Total (`N = 150`)** | **`5,062,803`** | **`96` (`64.0%`)** | **`75` (`50.0%`)** | **`30` (`20.0%`)** | **`45` (`60.0%` of reach)** | **`3`** | **`66.7%` (`2/3`)** | **`1` (`0.67%`)** | **`2` (`1.33%`)** | **`3` (`2.00%`)** |

**Horvitz–Thompson Population Projections & Collision Case Studies:**
- **Identity-Verified Website Coverage:** **`19.03%` weighted** (`~963,369` UK companies; **`20.00%` unweighted**, with `S1_LARGE_GROUP_FULL` reaching `11 / 30 = 36.7%` via `domain_bridges` + dot-initial/trailing-`AND` slug generation like `H.J. BANKS AND COMPANY -> banksgroup.co.uk`, `SILVERLAKE AUTOMOTIVE RECYCLING -> silverlake.co.uk`, and `FUNKY MONKEYS -> funkymonkeys.co.uk`, and `S4` reaching `6 / 30 = 20.0%` via non-profit `company_category` `.org.uk` slugs like `08188572 FAMOUS TRAINS LTD -> famoustrains.org.uk`) vs **`47.83%`** weighted reachable rate (**`60.0%`** of reachable slug hits are false domain collisions, while `/lander` JS-parking detection filters parked domains). Full crawl runtime across all `150` firms is **`54.98s`** with the `15s` per-domain wall-clock cap.
- **Two-Stage Filtering Caught `2 / 3` (`66.7%`) Naive Web False Positives (`0%` Gated FP Rate):**
  1. **Stage 1 (`TIER4_COLLISION`) + OpenPeppol Recovery:** For `01694255 MICRON SEMICONDUCTOR LIMITED` (`S3`, `BN16 1SB`), guessing `micronsemiconductor.com` redirected to US chipmaker `micron.com`, surfacing `544397814` (`MICRON EUROPE LIMITED`, `RG12 1WA`). The identity gate blocked the web collision (`TIER4_COLLISION`), and OpenPeppol simultaneously supplied `01694255`'s true HMRC-verified VAT `376871014` (`EXACT_MATCH` `100.0`).
  2. **Stage 2 (`resolve_entity_match`) Catching a `TIER3_NAME_TOWN` Leak:** For `11416949 ADAM HEALTHCARE LIMITED` (`S4`, Birmingham `B28 8AB`), `adam.co.uk` redirected to `cicontinuity.co.uk` (formerly *Adam Continuity*, mentioning both `"Adam"` and `"Birmingham"`), passing `TIER3_NAME_TOWN` and exposing VAT `112172171`. Querying HMRC returned **`CENTERPRISE INTERNATIONAL HOLDINGS LTD`** (`RG24 8GQ`, score `33.3`) — rejected cleanly at entity resolution (`FALSE_POSITIVE_COLLISION`).
- **Combined Verified VAT Yield (`Web + OpenPeppol`):** Combining verified web extraction (`08817893 AMY BEECROFT LIMITED` -> `119879366`) with OpenPeppol (`01694255 MICRON SEMICONDUCTOR LIMITED` -> `376871014` and `06520013 C & M RAPID LIMITED` -> `932547615`) raised verified yield from `1` to **`3 / 150` (`2.00%`)** — projecting via Horvitz–Thompson to **`2.06%` (`~104,282` firms)** across all `5.06M` UK companies, **`3.19%`** across `3.27M` active trading firms (excl. dormant/new), and **`3.03%` (`~48,094` firms)** across `1.58M` SME & Large B2B firms (`S1–S3`). Across the `11` verified `S1` corporate websites, `11 / 11` omitted VAT publicly — illustrating why non-crawl registries like OpenPeppol add orthogonal coverage.

### 2.4 Experiment C — Controlled Hop-2 Ceiling on Known B2B Domains ([`scripts/03_fts_domain_bridge_poc.py`](scripts/03_fts_domain_bridge_poc.py))
To isolate Hop 2 from Hop 1 domain-guessing failure, we collected `N = 60` active `GB-COH` B2B suppliers from *Find a Tender* whose corporate domains were known from `contactPoint.email` (`data/cache/fts_crawled_60.json`):

- **Why slug-guessing fails on real B2B firms:** Only **`26 / 60` (`43.3%`)** corporate domains would have been guessed by deterministic slugs; **`56.7%`** use non-obvious domains (`PHOENIX HEALTHCARE PRODUCTS LIMITED` -> `physiosupplies.co.uk`, `VERSION 2 LIGHTS LIMITED` -> `v2lights.co.uk`, `BABCOCK AEROSPACE LIMITED` -> `babcockinternational.com`, `WORKFORCE MANAGEMENT SOFTWARE LIMITED` -> `advt-group.com`).
- **Crawl & Hop-2 Extraction:** Handling TLS 1.3 via system `curl` fallback raised reachability from `51` to **`55 / 60` (`91.7%`)**, identity-verified sites from `42` to **`46 / 60` (`76.7%`, recovering `abpmer.co.uk`, `evolvehousing.org.uk`, `a-ets.co.uk`, `candchealthcare.co.uk`)**, and on-site checksum-valid VAT hits from `10` to **`12 / 60` (`20.0%` overall; `21.8%` of reachable sites)** across up to `6` priority subpages + up to `2` PDFs (`10` PDF-bearing firms, `sitemap.xml`, Shopify `/policies/*`, rich HTML `JSON-LD`/`<noscript>`/`<meta>`/`<img alt/title>`). Still, **`43 / 55` (`78.2%`) reachable B2B websites published no VAT number anywhere on public pages.**
- **HMRC Verification (`100%` Cohort Verified — `60 / 60`, Zero Hold-Outs):**
  - All **`12 / 12` (`100%`)** on-site candidates were verified live against HMRC and confirmed valid:
    - **`9` `EXACT_MATCH` (`Grade A`):** `CERTAS ENERGY UK LIMITED` (`844283419`), `SOFTCAT PLC` (`491848503`), `VERSION 2 LIGHTS LIMITED` (`241085532`), `GLOBAL RESOURCING LTD` (`739705601`), `PHOENIX HEALTHCARE PRODUCTS LIMITED` (`610762760`), `AQUA ALLIES LTD` (`288085363`, score `100.0`), `VANDU LANGUAGE SERVICES LIMITED` (`807397310`, score `100.0`), `EVOLVE HOUSING + SUPPORT` (`574171535`, score `100.0`, TLS 1.3 recovery), and `A-TO-E TRAINING AND SOLUTIONS LTD` (`882235907`, score `100.0`, TLS 1.3 recovery).
    - **`1` `VAT_GROUP_OR_PARENT_MATCH` (`Grade A`):** `L.A. INTERNATIONAL COMPUTER CONSULTANTS LIMITED` (`844273325` -> `L A INTERNATIONAL HOLDINGS`, `TIER1_CRN`, PSC-proven).
    - **`2` `AMBIGUOUS_MULTI_ENTITY` (Conservative `Grade C` Hold-Out):** `EQUINOX PROFESSIONAL CONSULTANCY LIMITED` (`844278800` -> `PERTEMPS LTD`, shared postcode `CV7 7PT`) and `SHIELD MECHANICAL ELECTRICAL & FACILITIES SERVICES LTD` (`880223831` -> `SHIELD ENVIRONMENTAL SERVICES LIMITED`, shared postcode `BS15 3QY`) — both PSC-proven sibling groups.
    - **Stale Registry Rebrand Caught Live:** `SC114142 BELL GROUP LTD` matched `481234360` in OpenPeppol via prior name `Bell Decorating Group Ltd`, **but live HMRC verification returned `valid: False`** and rejected it before output.
  - **Resulting Verified Yield:** **`10 / 60` (`16.67%`, `95%` Wilson CI: `[9.31%, 28.03%]`)** overall (**`10 / 55 = 18.18%`** of reachable B2B sites, `[10.19%, 30.33%]`; **`20.00%`** total public-site VAT prevalence including sibling group hits). **`3 / 12` (`25.0%`)** of HMRC-verified on-site hits involved parent/group/sibling registrations.

### 2.5 Real-World Edge-Case Taxonomy Discovered Across Experiments A–D

| Edge Case Category | Concrete Observed Example | Why Naive Pipelines Fail | How Our Pipeline Handles It |
| :--- | :--- | :--- | :--- |
| **VAT Group Representative** | `cphart.co.uk` (CRN `00889832` `C.P. HART & SONS LIMITED`) -> HMRC returns `WOLSELEY UK LIMITED` (`HG4 1SL`) | Name similarity (`38.9`) looks like a false positive and gets discarded | `TIER1_CRN` + 2-hop PSC check confirms parent link as `VAT_GROUP_OR_PARENT_MATCH` |
| **Website CRN Copy-Paste Typo + Subset Trap** | `fenwicks-estates.co.uk` footer repeats `12870723` next to `Lee and Gosport Ltd` (true CRN `12870350`), while `token_set_ratio` scores `100.0` for parent `05394595` | `token_set_ratio` assigns all 3 VATs to `05394595`; naive `PAGE_CRN_JOIN` assigns wrong CRN | `token_sort_ratio` + multi-CRN `HMRC_OVERRIDE_PAGE_CRN_TYPO` recovers `12870350` 1-to-1 |
| **Multi-Entity Group Site** | `joinrooster.co.uk` lists both `ROOSTER FINANCIAL SERVICES LTD` and `ROOSTER TECHNOLOGY LTD`; VAT `480657861` belongs only to `Technology` | Assigns Tech VAT to Financial Services (largely VAT-exempt) | `other_page_ch_records` detects sibling match and flags `AMBIGUOUS_MULTI_ENTITY` |
| **Stale / Strike-Off VAT** | `blog.zensoftware.co.uk` (2014) -> `748852779` passes Mod-97 checksum | Assumes valid checksum = live VAT; corrupts customer dataset | HMRC verification catches `unknown`; Companies House shows `Proposal to Strike off` |
| **Mainframe Splits & `C/O`** | `PESTCONTROL.CO.UK (RH) LIMIT ED`, `THE BEAUTY ROOM (SPALDING) L IMITED`, `TOUCH-BASE LTD C/O SSM ACCOUNTANTS LTD` | Exact/simple fuzzy match fails on broken `LIMITED` or `C/O ...` suffix | `normalize_company_name` repairs split tokens, strips `C/O`, maps `TEN` <-> `10` |
| **Registered vs Trading Postcode** | `10 OUT OF 10 PRODUCTIONS LTD` (`TR15 3JQ` in CH vs `SE26 5BW` on HMRC); `TIFFANY ROSE LTD` (`SM2 7AJ` vs `GU52 6JH`) | Strict postcode join drops ~40% of true positive UK SMEs | Postcode boosts confidence, never acts as a hard veto when name/CRN match |
| **Cross-Domain Brand** | `salonmanageronline.co.uk` -> VAT `691316824` (`GLADSTONE LIMITED`); `gasgas.com` -> `KTM SPORTMOTORCYCLE UK LIMITED` | Forward name-to-domain matching cannot link brand to legal entity | `HMRC_REVERSE_CH_JOIN` + postcode fuzzy fallback (`NN12 8TJ`) joins cleanly |

### 2.6 Component Ablation & Empirical Ceiling Checks

To quantify what each engineering component contributes to recall, precision, and runtime — and verify where static open-web extraction hits a hard ceiling — the table below breaks down each subsystem added over a naive single-token baseline:

| Pipeline Component | Mechanism Addressed | Measured Recall / Coverage Gain | Precision & Runtime Impact |
| :--- | :--- | :--- | :--- |
| **Multi-word `VAT Registration Number:` regex + `.ukVAT` boundary** | Baseline single-qualifier regex missed `"VAT Registration Number: 837876176"`, `"VAT Reg. 867 3129 03"`, `"Our VAT number is 378065958"`, and borderless `.ukVAT No:` | **`+5` `.uk` domains** (`34` -> `39`; `999inks.co.uk`, `helsbysports.co.uk`, `polymax.co.uk`, `tjcarsales.co.uk`, `tyre-shopper.co.uk`) | **`5 / 5` HMRC-checked = `100%` valid** (`100.0` `EXACT_MATCH`, including `tyre-shopper.co.uk` -> `HALFORDS LIMITED`) |
| **Zero-width Unicode (`\u200b\u200c\u200d\ufeff`) stripping** | `quzo.co.uk` (`NI710297`) injected `U+200B` inside `"VAT: GB\u200b 267755458"` | **`+1` NI domain** (`quzo.co.uk` -> `NI710297 IAJ TECHNOLOGIES LIMITED`) | Valid on **both HMRC and EU VIES `XI267755458`** (`100.0` `EXACT_MATCH`) |
| **`England & Wales` / parenthesized CRNs + subpage/PDF crawl** | Expands footer CRN matching and prioritizes `/terms`, `/legal`, `/privacy`, `/cookie-policy`, plus `GENERIC_TAIL_WORDS` | `PAGE_CRN_JOIN`: `28` -> **`35`** (`+25%`); Exp B weighted identity rate: `14.24%` -> **`15.32%`**; Exp C identity: `41` -> **`42 / 60` (`70.0%`)** | Direct CH self-joins replace fuzzy reverse matching; `0%` FP preserved |
| **UK-corroborated non-`.uk` extraction (`.com`, `.ltd`, `.law`)** | Non-`.uk` UK companies routinely publish UK VAT numbers *without* `GB` alongside a UK CRN, UK postcode, or `"trading name of ... LLP"` | **`+6` UK domains** (`40` -> **`46`**, `+35.3%` over baseline): `vittascientific.com` (`13546793`), `firststep.ltd` (`07140080`), `funkifabrics.com` (`00817040`), `shelbournemotors.com` (`NI019993`), `awdry.law` (`OC434696`), `cellderma.com` (`12758350`) | **`6 / 6` HMRC-checked = `100%` valid** (`NI019993` also valid on **EU VIES `XI810330978`**) |
| **C-level substring pre-check + WARC block-split + two-pass `include_crn`** | Skips regex on non-VAT pages (`21,463` -> `~1.4k` candidates), caches non-active ZIP lookups in `ch_non_active_cache.json`, disables `429` retry sleeps | Preserves 100% of shard pairs and HMRC-confirmed CH entities | WET scan: `20.22s` -> **`4.65s–6.27s`**; end-to-end Exp A audit: `150.46s` -> **`6.28s–6.33s`** (**`~24x` speedup**) |
| **Rich HTML (`JSON-LD`/`<noscript>`/`<meta>`/`<img alt>`), `prev_name1` + virtual-office guard** | Preserves Schema.org `"taxID"`/`"vatID"`, `<noscript>`, and `<img alt>`, harvests subpage PDFs, and blocks uncorroborated `TIER2_POSTCODE` when postcode density `>= 10` (`WC2H 9JQ` = `84,042` firms) | Exp C verified cohort rises to **`8 / 60` (`13.33%`)** (`AQUA ALLIES LTD` `288085363`, `VANDU LANGUAGE SERVICES` `807397310`) | Blocks shared virtual-office false positives (`0%` FP); enables single/batch CSV CLI |
| **Multilingual (`TVA`/`USt-IdNr.`/`TAW`), HTML `<table>` pairing & SQLite `idx_postcode` + `prev_names`** | Captures translated UK footers (`nras.org.uk` `/fr/` `TVA : 371541506` & `thetrainline.com` `/de/` `USt-IdNr.: 791726106`), pairs `<th>`/`<td>` columns, and indexes `postcode` + `prev_names` (`480k` rows) | **`+2` domains** (`46` -> **`48`**, `+41.2%` over baseline); Exp A reaches **`48 / 48` (`100%`) HMRC verification** (`47 / 48` valid across `47` CH firms) | Postcode SQLite lookup drops **`2,612.6 ms` -> `2.3 ms` (`1,126x` faster; `0.05s` for all 48 CH joins)** |
| **2-Hop CH PSC Group Verifier (`ch_psc_cache.json`), Third-Party VAT Filter & Cardinality Audit** | Replaces blind single-CRN `VAT_GROUP` acceptance with 2-hop Companies House PSC checks (`00889832 -> 00636445`, `08930241 & 03327360 -> 09206065`, `07969715 -> 02631064`, `13546793 -> 09261556`) + `audit_batch_cardinality` | **`4 / 4` (`100%`)** Exp A group pairs & **`3 / 3` (`100%`)** Exp C group/sibling pairs verified via PSC (`46 / 47` Grade `A` in Exp A) | Rejects unrelated web-agency/platform footer VAT leaks (`UNRELATED_THIRD_PARTY_VAT`, `0%` FP) |
| **OpenPeppol + EU TED + Wikidata VAT Index (`19,602` firms) & Domain Bridge (`31,666` firms)** | Streams `9.96M` Peppol Business Cards (`prev_names` + `GB`-CRNs) + `TED eForms` + `Wikidata P3608` + `ROR CC0`; fixes dot-initial/trailing-`AND` slugs (`banksgroup.co.uk`, `silverlake.co.uk`) and non-profit `.org.uk` slugs (`famoustrains.org.uk`) | Exp B verified sites reach **`30 / 150` (`19.03%` weighted)**; Exp B verified VATs **triple (`1 -> 3 / 150`: `2.06%` all UK / `3.19%` active trading)**, recovering `01694255` (`376871014`) + `06520013` (`932547615`) | Live registry HMRC audit = **`16 / 17` (`94.1%`) valid & `16 / 16` positive**, catching `SC114142`'s deregistered `prev_name` VAT |
| **TLS 1.3 `curl` Fallback, `15s` Per-Domain Tarpit Cap & Registry CLI Isolation** | Routes HTTPS `SSLError`/disconnects on Python 3.9 (`LibreSSL 2.8.3`) to `/usr/bin/curl -A Mozilla/5.0`, enforces `15s` wall-clock cap per domain, and isolates registry checks from collided page CRNs | Exp C verified VATs rise **`+25%`** (`8 -> 10 / 60 = 16.67%`, `55 / 60` reachable, `10 / 10` Grade `A`), recovering `574171535` + `882235907` | Exp B runtime cut `>3x` (`168.3s` -> **`54.98s`**); **`12 / 12` unit tests pass in `~0.01s`** |

**Two Empirical Ceiling Checks (Why Static Open-Web Crawls Top Out Here):**
1. **Common Crawl Shard Zero-Keyword Recall Check (`100%` of Valid-Checksum Shard VATs Captured):** We ran an unconstrained scan across all `445` `.uk` pages and all UK-CRN/postcode pages in `cc_sample_00000.warc.wet.gz` (`21,463` total pages) testing every 9-digit or 12-digit (`000`) Modulus 97 / 97-55 number regardless of keyword label. After adding `RE_VAT_MULTILINGUAL` (`nras.org.uk` `TVA` and `thetrainline.com` `USt-IdNr.`), **0 additional valid-checksum UK VAT numbers remained anywhere in the shard** (`48 / 48 = 100%`).
2. **Static B2B Website Ceiling Across Experiments B & C:** Across all verified no-VAT firms in Experiment B and all **`43`** reachable no-VAT B2B procurement suppliers in Experiment C, sweeps across `sitemap.xml`, Shopify/CMS legal endpoints (`/policies/*`), `<meta>`/`<noscript>`/`JSON-LD`, and subpage `.pdf` + `<img alt/title>` tags show that **`78.2%` (`43 / 55`)** of reachable B2B procurement websites omit VAT publicly on static pages — confirming that further coverage must come from **e-invoicing/procurement registries (`19,602` UK CH firms via OpenPeppol/TED/Wikidata) and Stage 3 production signals** (JS-rendered checkout drawers, marketplace disclosures, PSC VAT-Group resolution, and invoice OCR), rather than regex changes.

**Engineering Trade-Off — Separating Extraction from Verification:**
1. **CPU/Network Extraction Layer (High Recall & Fast Throughput):** Because C-level substring pre-filtering + `RE_PRECHECK_9DIG` + Mod-97/9755 discards `~97.9%` of false 9-digit noise locally in milliseconds, making extraction thorough costs zero precision and runs in `6.33s` end-to-end (`6.27s` WET scan + `0.06s` indexed SQLite linkage), while `evaluate_website_identity` blocks domain collisions and wall-clock caps keep `150`-firm batch crawls under `55s`.
2. **External Verification Layer (Bounded by HMRC Quota):** HMRC limits verification throughput (`40` web lookups/IP initial cap with gradual refill; `3 req/s` on API v2). Decoupling parallel extraction/entity-linking from verification lets us queue clean, pre-linked `(CH CRN, VAT)` candidates without spending HMRC calls on noise — and catches stale `prev_names` rebrands (`SC114142`) before release.

### 2.7 Critical Self-Audit & Statistical Confidence Intervals

Before using these numbers for production scoping, we checked both statistical confidence intervals and potential sampling biases:

1. **Confidence Intervals & Sample Size Limits:**
   - **Experiment A (`N = 48`, `100%` HMRC-verified):** **`47 / 48` (`97.92%`, `95%` Wilson CI: `[89.10%, 99.63%]`)** validates end-to-end Common Crawl extraction and CH linkage (**`47 / 47` 1-to-1 bijection**, `0` hold-outs).
   - **Experiment B (`N = 150`):** Unweighted combined VAT yield reached **`3 / 150` (`2.00%`, `95%` Wilson CI: `[0.68%, 5.71%]`)**, with Horvitz–Thompson weighted yield at **`2.06%` (`~104,282` firms; `3.19%` across active trading firms)** vs **`1.11%`** web-only (`1 / 150 = 0.67%`, `[0.12%, 3.68%]`). Observing `0 / 30` gated web hits in `S1_LARGE_GROUP_FULL` does *not* prove true website VAT prevalence is 0% — under the **Rule of Three** (`3/30`) and `95%` Wilson CI (`[0.00%, 11.35%]`), true website discovery in `S1` under slug-guessing can be up to ~10–11%. By contrast, the **domain collision problem is statistically tight**: **`45 / 75` (`60.00%`, `95%` Wilson CI: `[48.70%, 70.33%]`)**, and the **`30 / 150` (`20.00%` unweighted, `[14.39%, 27.11%]`; `19.03%` weighted)** identity-verified site rate bounds how often slug-guessing + open bridges land on the right entity.
   - **Naive Web False-Positive Rate CI (`2 / 3 = 66.7%`):** Observed across `3` web candidates (`[20.77%, 93.85%]`), directly reflecting the `60.0%` collision base rate: whenever a guessed domain lands on another firm's site (`micron.com`, `adam.co.uk -> cicontinuity.co.uk`) that publishes a VAT, an ungated matcher emits a false link.
   - **Multi-Registry HMRC Audit (`n = 17`: `13` OpenPeppol + `4` TED/Wikidata):** **`16 / 17` (`94.12%`, `95%` Wilson CI: `[73.02%, 98.96%]`)** verified live on HMRC as valid (`16 / 16` positive Grade `A`/`B` matches), while catching `1` deregistered `prev_name` VAT (`SC114142`).
   - **Experiment C (`N = 60`):** The `43.33%` slug-guessability rate (`[31.57%, 55.90%]`), **`91.67%` reachability (`55 / 60`, `[81.93%, 96.39%]`)**, **`76.67%` identity-verified rate (`46 / 60`, `[64.56%, 85.57%]`)**, **`20.00%` on-site checksum VAT prevalence (`12 / 60`, `[11.83%, 31.78%]`)**, and **`16.67%` confirmed positive yield (`10 / 60`, `[9.31%, 28.03%]`; `10 / 55 = 18.18%` given reachable, `[10.19%, 30.33%]`)** with **`100%` HMRC verification** put clear empirical bounds on what public B2B corporate websites disclose.
2. **Sample & Methodological Biases Explicitly Acknowledged:**
   - **Exp A Selection Bias:** `cc_sample_00000.warc.wet.gz` samples web *pages* rather than companies uniformly, naturally over-representing e-commerce sites and content-heavy sites with many indexed URLs (where VAT publication is legally incentivized under the E-Commerce Regulations 2002).
   - **Exp C Selection Bias:** *Find a Tender* suppliers skew toward mid/large B2B and public-sector contractors; pure online retailers (B2C Shopify/WooCommerce sellers) publish VAT numbers at higher rates than public-sector consultancies.
   - **Crawler Scope Limits:** Our lightweight POC fetched up to 6 static HTML subpages + up to 2 PDFs without headless JS rendering (SPAs/React checkout drawers) and without querying marketplaces (Amazon UK/eBay UK), meaning Exp C's `16.7%` public-site figure measures **static open-site disclosure**, while **Stage 3 production** captures additional JS/marketplace/PDF coverage.
   - **Matching Bug Caught During Audit (`token_set_ratio`):** Early runs using `fuzz.token_set_ratio` scored `"FENWICKS ESTATES LIMITED"` at `100.0` against `"FENWICKS ESTATES (PORTCHESTER) LTD"` (subset trap), collapsing 3 distinct Fenwicks entities into 1. Switching to `fuzz.token_sort_ratio` + multi-CRN reverse override resolved this cleanly.

---

## Part 3: Production Architecture & Unit Economics With Real Resources

If Veridion wants to resolve the **missing two-thirds of a customer's 40,000 UK suppliers** (and scale toward a **5.06M UK company asset**), crawling company homepages from a single machine fails at both Hop 1 and Hop 2. Below is the production design grounded in our measured benchmarks.

### 3.1 Four-Stage Production Architecture

1. **Stage 1 — Supply-Side Bulk Web Corpus Pass (AWS `us-east-1` S3 `s3://commoncrawl/`):**
   - Scan full Common Crawl WET & Parquet (`url_host_tld = 'uk'` + non-`.uk` pages containing `GB\d{9}`, `GB\d{9}000` EORI, or UK-corroborated VAT/multilingual `TVA`/`USt-IdNr.`) across multiple quarterly releases inside **`us-east-1`** (eliminating both CloudFront `403` limits and S3 egress fees).
   - **Throughput Extrapolation (`Exp A`):** A single laptop core scanned `61 MiB` (`21,463` pages) in **`4.65s–6.27s`** (`9.8–13.1 MiB/s` with full multi-signal + multilingual extraction; **`6.33s`** end-to-end audit), extracting **`48`** `(domain, VAT)` pairs (**`47` unique HMRC-verified Companies House firms across `48 / 48` checked**, `97.92%` valid). Across `100,000` WET shards (`~6.1 TiB` compressed):
     - Compute required: `~129` core-hours (~**2.0 hours on one `c7g.16xlarge` Spot instance**, `64` vCPUs, ~$0.75/hr -> **~$1.50 per crawl release**).
     - Using Parquet `subset=warc` byte-range extraction on `/terms`, `/legal`, `/contact`, `/privacy`, `/policies` across the `8` `.uk` shards yields higher density per byte while indexing **~1.2–1.5M `.uk` domains** locally for candidate matching.
2. **Stage 2 — OpenPeppol/TED/Wikidata Direct VAT Ingestion & Multi-Source Identity Graph (Solving Hop 1 & Bypassing Hop 2):**
   - Ingest **OpenPeppol Business Cards** (`directory.peppol.eu`), **EU TED eForms API v3** (`winner-country=GBR/1A0`), and **Wikidata `P3608`** — already linking **`19,602` active UK CH companies** to VATs at `$0` crawl cost — and merge OGL v3 / CC0 URL bridges (*Charity Commission*, *Wikidata `P2622`*, *ROR CC0*, *Find a Tender*, *Contracts Finder*, *ICO Fee Payers* DPO domains/trading names — **`31,666` active CH domains** already indexed) with **Commercial SERP API queries** (`"<company_name>" "<postcode_outward>"` + targeted `"<company_name>" "VAT" filetype:pdf`) for unresolved active companies (`S1–S4`, ~3.27M non-dormant firms; skipping `557k` `DORMANT` and `SIC 68/64/99` shells unless requested by customer).
   - Every candidate domain must pass our **4-Tier Website Identity Gate** (`CRN`, `postcode`, or `name+town`).
3. **Stage 3 — Residential-Proxy Deep Crawler + Marketplace & Document Extraction (Solving Hop 2):**
   - For verified domains, fetch `sitemap.xml`, legal/terms/contact/checkout/policy pages (via headless browser rendering for Shopify/React JS footers), and **on-site PDFs** (T&Cs, credit account applications, ISO certificates, sample invoices).
   - For B2C/retail/trade suppliers whose own site hides VAT, query **UK Online Marketplaces** (Amazon UK & eBay UK business seller disclosures, legally required to display seller VAT + CRN) via licensed marketplace feeds or customer-supplied URLs.
   - Run **Companies House Group / PSC Ownership Graph Resolution** (`PSC` + `Accounts_Bulk_Data` parent notes + `GLEIF` Level-2) so VAT-Group hits (`C.P. Hart -> Wolseley UK`, `Shield Mechanical -> Shield Environmental`) are programmatically verified against corporate ownership trees instead of guessed.
4. **Stage 4 — Authorized Verification & Active Human Annotation:**
   - **HMRC API v2 Production Approval:** Apply commercially via HMRC Software Developer Hub (negotiating commercial/due-diligence scope or restricting customer-triggered checks to onboarding/invoice-verification workflows where the buyer has a legitimate trader due-diligence interest).
   - **Human Annotation Queue:** Route only `AMBIGUOUS_MULTI_ENTITY` and `VAT_GROUP_OR_PARENT_MATCH` candidates without automated PSC parent proof to an analyst team (~2–4% of discovered candidates) to verify group VAT membership via parent annual reports.

### 3.2 Cost & Coverage Projection (40,000 Customer Suppliers vs. 5.06M UK Universe)

| Cost Component | Unit Pricing Assumption | Customer Batch (`40,000` UK Suppliers) | Full Trading CH Universe (`~3.27M` Non-Dormant) |
| :--- | :--- | ---: | ---: |
| **Common Crawl Multi-Crawl S3 Scan** (3 releases) | `c7g.16xlarge` Spot in `us-east-1` ($1.50/release) | `$4.50` (shared base asset) | `$4.50` |
| **Commercial SERP API** (`2` queries/unresolved firm: domain + PDF/VAT) | `$0.50 – $1.00` per 1,000 queries (Serper / DataForSEO) | `$40 – $80` | `$3,270 – $6,540` |
| **Proxy + Headless Rendering + PDF Parsing** (~20 pages/PDFs per firm) | `~150 KB/page` (~`3 MB/firm`) @ `$1.50/GB` residential + Spot workers | `$180 – $300` | `$14,700 – $24,500` |
| **HMRC API / Verification Throughput** | Free API (rate-limit negotiation) or commercial compliance gateway (`$0.005/check`) | `$0 – $200` | `$0 – $16,350` |
| **Human QA / Group-VAT Annotation** (~3% of hits) | `$12/hr` @ `40` complex cases/hr (`$0.30/case`) | `~250` cases = `$75` | `~20,000` cases = `$6,000` |
| **Total Estimated Cost** | — | **`$300 – $660`** (**`$0.008 – $0.017 / supplier`**) | **`$24,000 – $53,400`** (**`$0.007 – $0.016 / company`**) |
| **Expected Verified Yield** | — | **~22–35% of total list** (**~45–60% of VAT-registered B2B suppliers**, higher for e-commerce/public suppliers) | **~10–18% of all 3.27M** (structural ceiling: ~50%+ of UK SMEs never publish VAT on the open web) |

### 3.3 What Breaks First & Production Monitoring
- **What breaks first at scale:**
  1. **HMRC Verification Bottleneck:** At the unauthenticated web cap (`40` lookups/IP per rolling window) or default HMRC Developer Hub API throttle (`3 req/s`), verifying 1M candidates takes **3.8+ days sequentially** even at `3 req/s` (assuming zero 429s) and is legally gated by HMRC's *"sole purpose"* clause.
  2. **VAT Group & Multi-Brand Entity Ambiguity:** As seen in **Experiment C** (`3 / 12 = 25.0%` of HMRC-verified B2B suppliers were parent/group/sibling names), without automated PSC/parent-subsidiary graphs, either precision drops or recall is cut by a quarter.
  3. **B2B Non-Publication Ceiling:** As **Experiment C** showed (`43 / 55` reachable B2B procurement sites omit VAT), **no crawler budget can scrape a VAT number that only exists on private PDF invoices**. Reaching >50–60% coverage requires **customer-contributed invoice OCR / ERP feedback loops**, not just open-web crawling.
- **Production Monitoring Invariants:**
  - Track weekly **HMRC invalidation rate** on previously valid records (canary alert if >2%/quarter).
  - Alert if **VAT cardinality** (`distinct CRNs per VAT`) exceeds `10` outside known `GROUP` accounts (detects accidental scraping of a payment processor like Stripe/Worldpay or web agency footer).
  - Track **domain-collision rejection ratio** (`TIER4_COLLISION %`) and **identity-tier drift** (`TIER1_CRN` share) per industry SIC.

---

## Debate Topics

### 1. Enumerating 9-Digit Checksum Combinations Against HMRC — What Happens & Is It a Good Idea?
- **Combinatorics:** Out of $10^9$ (`1,000,000,000`) 9-digit strings, excluding reserved blocks (`100000–999999`, `9490001–9700000`, `9990001–9999999`) leaves **~19.7 million** combinations passing either Modulus 97 or Modulus 97/55 (~`1.97%` hit rate).
- **What happens operationally:**
  1. **Web checker:** HMRC Envoy enforces **~40 lookups per IP rolling window** (~1 refill per 4m20s). `19.7M` lookups from 1 IP would take **~162 years**; distributed across proxies it constitutes unauthorized bulk enumeration / DoS against UK government tax infrastructure.
  2. **API v2:** At HMRC's baseline `3 req/s` per `client_id`, `19.7M` calls takes **76 continuous days** and triggers anomaly detection on HMRC's **mandatory Fraud Prevention Headers** + `client_id` audit — resulting in **OAuth credential revocation** (HMRC moved v2 behind auth explicitly *"so we can fully understand our users"*).
- **What happens to the data even if you had all ~2.18M records:** Roughly **~30–40%+ are sole traders or unincorporated partnerships** with no Companies House CRN, while corporate registrations often list **principal trading addresses** (`SE26 5BW` vs `TR15 3JQ`) or **accountant C/O names**, leaving an unresolved entity-resolution problem back to Companies House. **Conclusion: Technically slow, legally unacceptable, and certain to get Veridion blocked by HMRC.**

### 2. How to Keep the Dataset Current
- **Continuous registration/deregistration drift:** Our `BasicCompanyData` census recorded `650,524` new incorporations in 2026 alone alongside `417,325` companies in `Proposal to Strike off`, and Experiment A caught a live example (`ZEN SOFTWARE LIMITED`, `Active - Proposal to Strike off`) whose cached 2014 VAT (`748852779`) is no longer valid on HMRC, while Experiment C caught `SC114142 BELL GROUP LTD`'s deregistered `481234360` entry in OpenPeppol.
- **Event-driven refresh policy:**
  1. **Companies House Streaming / Monthly Diff Trigger:** Whenever a company's status changes to `Proposal to Strike off`, `Liquidation`, or `Dissolved`, or its `CompanyName` changes (`9.3%` lifetime rate), immediately flag and re-verify its VAT record.
  2. **Risk-stratified TTLs:** Re-verify `FULL`/`GROUP` companies annually (low churn), `TOTAL EXEMPTION`/`MICRO` every 6 months, and newly incorporated/recent-VAT firms (`mod9755`) every 90 days.
  3. **Passive Web Change Detection:** Monitor Common Crawl quarterly snapshots for changed VAT strings on previously linked domains (`PAGE_CRN_JOIN`).

### 3. How to Detect Dataset Corruption at Scale Without Ground Truth
1. **Canary & Triangulation Sets:** Hold out ~2,000 companies verified via dual independent channels (e.g., `PAGE_CRN_JOIN` + `EXACT_MATCH` on HMRC, plus customer invoice ground truth) to continuously track recall and precision drift.
2. **Cardinality & Graph Invariants:** Flag any VAT attached to `>1` unrelated Companies House parent tree (catches web-agency footer leaks like a Shopify developer putting their own VAT in client footers, or payment processors).
3. **Domain/SIC Coherence Checks:** Flag VATs returned by HMRC whose registered name contains incompatible SIC keywords (e.g., assigning a VAT registered to `"ACME ACCOUNTANCY LTD"` to a construction firm) or whose HMRC `postcode` fails both exact and regional proximity checks without a shared corporate parent.
4. **Downstream Customer Feedback Loop:** Track procurement invoice-rejection signals (`supplier_vat_mismatch_rate`) — if a customer's ERP flags an invoice VAT different from our record, automatically quarantine and re-audit that cluster.

### 4. Commercial Red Lines — Which Sources Would We NOT Use in a Sold Product?
1. **HMRC API v2 (as an unapproved commercial data-building scraper):** Explicitly licensed *"for the sole purpose of allowing traders to do due diligence on VAT-registered businesses"*. Harvesting HMRC responses to build a resold database violates Terms of Use 2.0 unless Veridion obtains an explicit commercial data-licensing/reseller exception or runs verification only as an authenticated trader due-diligence workflow.
2. **Third-Party VAT Caches (`vat-lookup.co.uk`):** Violates explicit `robots.txt` `Disallow:` rules, lacks provenance/freshness guarantees, and carries derivative database-right liability.
3. **Nominet `.uk` RDAP:** Explicitly forbids high-volume automated querying and commercial harvesting in its Terms of Service.
4. **Unlicensed Marketplace Scraping (Amazon UK / eBay UK):** Violates platform ToS (CFAA/breach-of-contract litigation risk for a commercial B2B vendor), even though seller VAT numbers are publicly visible — safe only via licensed third-party marketplace data partners or customer-supplied URLs.
5. **What IS commercially clean:** **Companies House Bulk Data** (Open Government Licence v3.0), **OpenPeppol Public Directory Exports** (`directory.peppol.eu`, public supplier e-invoicing directory), **Find a Tender / Contracts Finder OCDS** (OGL v3.0), **EU TED eForms** (EU Open Data), **Wikidata / ROR** (`CC0`), **Common Crawl** (first-party public corporate disclosures crawled under standard `robots.txt` compliance), and **UK Open Government Registries** (Charity Commission, FSA, Gazette under OGL v3.0).

---

## Beyond the UK: Germany vs. UK & European Prioritization

To test how discovery and verification invert across jurisdictions, **Experiment D** ([`scripts/04_vies_ni_de_benchmark.py`](scripts/04_vies_ni_de_benchmark.py) -> [`data/results/exp_d_vies_ni_and_de.json`](data/results/exp_d_vies_ni_and_de.json)) benchmarked Northern Ireland (`XI`), Great Britain (`GB`), Germany (`DE`), and France (`FR`) live against the **EU VIES REST API**:

| Dimension | United Kingdom (`GB` & `XI`) | Germany (`DE`) | France (`FR`) |
| :--- | :--- | :--- | :--- |
| **Legal Web Publication** | **No general requirement** (only e-commerce/online services; B2B firms routinely omit VAT -> `16.7%` verified positive on B2B procurement sites in Exp C) | **Mandatory** for nearly every commercial website under **§ 5 DDG** (*Impressumpflicht*: must publish legal name, *Handelsregister* ID, and *USt-IdNr.* if issued) | Common on *Mentions légales*, **but unnecessary for discovery** because VAT is deterministically derived |
| **VAT vs Other ID Traps** | Confusing 9-digit phone/PO numbers and 8-digit CRNs; **Mod-97 & Mod-97/55** filters noise cleanly | **Two separate tax IDs:** *Steuernummer* (local tax number, e.g., `143/123/12345`, not an EU VAT ID) vs *USt-IdNr.* (`DE` + 9 digits) | **SIREN (9 digits)** is universal; VAT = `FR` + key + `SIREN` where $K = (12 + 3 \times (\text{SIREN} \bmod 97)) \bmod 97$ |
| **Verifier Behavior (Observed Live)** | **HMRC** returns full `Registered business name` + `address` (40-lookup IP cap on web; OAuth on v2). **Northern Ireland (`XI`)** works on VIES returning full name & address (`NI001071 HUNTER APPAREL SOLUTIONS LTD`, `NI710297 IAJ TECHNOLOGIES LIMITED`, `NI019993 SHELBOURNE MOTORS LTD`, `TESCO PLC` `XI220430231`, while `GB`-only firms return `false`) | **Blind Verification:** Live VIES query for Siemens (`DE129274202`) & BMW (`DE129273398`) returned **`"valid": true, "name": "---", "address": "---"`** (Germany suppresses trader name and address on VIES) | **Rich Verification + Open Registry:** French INSEE API (`recherche-entreprises.api.gouv.fr`) gave LVMH SIREN `775670417` -> formula derived **`FR81775670417`** -> VIES confirmed `valid: true` with full `"SE LVMH MOET HENNESSY LOUIS VUITTON"` + `"22 AV MONTAIGNE 75008 PARIS"` (VIES burst hit `MS_MAX_CONCURRENT_REQ` before succeeding on retry) |
| **Strategic Verdict** | **Hard Discovery, Rich Verification** | **Easy Discovery, Blind Verification** | **Zero Discovery Needed, Rich Verification** |

**What Breaks When Moving Our UK Pipeline to Germany:**
1. **Downstream Verifier Entity Matching Collapses:** Our UK pipeline relies on comparing the **name and address returned by HMRC** against Companies House to catch `TIER4_COLLISION` and `VAT_GROUP_OR_PARENT_MATCH` errors. Because Germany's VIES returns `"name": "---", "address": "---"`, **you cannot detect a wrong-company VAT via VIES.** Instead, German entity resolution must shift *upstream* to the **`Impressum` page itself**, extracting the **Handelsregister ID (`HRB 12345` + *Amtsgericht*)** and legal name right next to the `USt-IdNr.` and joining against *Handelsregister / OffeneRegister* before trusting the `DE` number.
2. **Where VAT Is Barely "Discovered" at All & Market Prioritization:**
   - **Tier 1 — Deterministic / Registry-Published (Build First, Lowest Cost):** **France** (SIREN -> algebraic TVA + INSEE open API), **Italy** (*Partita IVA* published in *Registro Imprese* / public *fatturazione* metadata), **Spain** (NIF = CIF directly), **Norway / Finland / Denmark** (open national business registers directly publish VAT/MVA/ALV registration status and IDs). Minimal web crawling needed.
   - **Tier 2 — Easy Web Discovery, Blind/Partial Verification:** **Germany, Austria, Switzerland** (mandatory *Impressum* / UID register, with Switzerland's open UID API exposing `CHE-xxx.xxx.xxx MWST` directly).
   - **Tier 3 — Hard Discovery, Rich Verification (UK & Ireland):** High crawl/SERP cost per found VAT, capped by voluntary B2B publication (~15–20% on websites alone); prioritize for high-ACV customers or combine with OpenPeppol + marketplace/customer-invoice ingestion.

---

## Repository Structure & Reproducibility

```text
├── src/
│   ├── vat_pipeline.py             # mod-97/9755, peppol/ted/wikidata/bridge lookups, hmrc client, psc group check
│   └── web_discovery.py            # slug generator (.org.uk non-profit), tls 1.3 fallback, tarpit caps, identity check
├── scripts/
│   ├── 01_common_crawl_full_audit.py   # exp a: audit of cc-main-2026-43 wet shard 00000
│   ├── 02_stratified_sample_poc.py     # exp b: stratified ch n=150 poc + openpeppol + horvitz-thompson
│   ├── 03_fts_domain_bridge_poc.py     # exp c: find a tender n=60 known-domain b2b benchmark
│   ├── 04_vies_ni_de_benchmark.py      # exp d: eu vies benchmark (ni xi, gb, de, fr algebraic siren)
│   └── discover_vat_cli.py             # single-company and batch csv enrichment cli
├── tests/
│   └── test_pipeline.py                # 12 unit tests (checksums, peppol, psc, third-party filter, slugs)
├── research/
│   ├── 01_companies_house_census.py    # initial census script
│   ├── 01b_build_ch_sqlite.py          # strip-header census + 5.18m sqlite builder (postcode & prev_names indexes)
│   ├── 02_common_crawl_wet_probe.py    # initial wet probe
│   ├── 03_verify_cc_hits.py            # initial hmrc verification script
│   ├── 04_extract_cc_uk_domains.py     # duckdb parquet uk partition extractor
│   ├── 05_build_open_domain_bridges.py # builds crn->domain bridge (charity commission, wikidata, fts/cf)
│   ├── 06_build_peppol_uk_index.py     # streams 9.96m peppol business cards -> 19,329 ch-linked uk vats
│   ├── 07_build_ted_wikidata_ror_index.py # adds eu ted eforms, wikidata p3608 & ror cc0 -> 19,602 vats / 31,666 domains
│   ├── ch_census_2026_11.json          # nov 2026 companies house population metrics
│   ├── cc_wet_probe_00000.json         # initial wet probe output
│   └── cc_wet_verified_00000.json      # initial verified pairs
├── data/
│   ├── samples/ch_stratified_sample_150.csv
│   ├── cache/                          # cached hmrc (83), ch psc (25), peppol/multi-registry & fts snapshots
│   └── results/                        # json and csv outputs for experiments a, b, c, and d
├── requirements.txt
└── README.md
```

### Reproducing the Experiments
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# download companies house nov 2026 bulk snapshot and build sqlite index (~80s)
mkdir -p research/raw
curl -sL -o research/raw/BasicCompanyDataAsOneFile-2026-11-01.zip \
  "https://download.companieshouse.gov.uk/BasicCompanyDataAsOneFile-2026-11-01.zip"
python research/01b_build_ch_sqlite.py

# optional: build openpeppol/ted/wikidata vat index (19,602 firms) and crn->domain bridge (31,666 firms)
curl -sL -o research/raw/publicextract.charity.zip \
  "https://ccewuksprdoneregsadata1.blob.core.windows.net/data/txt/publicextract.charity.zip"
python research/05_build_open_domain_bridges.py
python research/06_build_peppol_uk_index.py
python research/07_build_ted_wikidata_ror_index.py

# download one common crawl wet shard (~61 mib) and run experiment a (48/48 hmrc verified)
curl -sL -o research/raw/cc_sample_00000.warc.wet.gz \
  "https://data.commoncrawl.org/crawl-data/CC-MAIN-2026-43/segments/1791170053823.21/wet/CC-MAIN-20261005105623-20261005135623-00000.warc.wet.gz"
python scripts/01_common_crawl_full_audit.py

# run experiment b (stratified ch n=150), experiment c (fts n=60), and experiment d (vies)
python scripts/02_stratified_sample_poc.py
python scripts/03_fts_domain_bridge_poc.py
python scripts/04_vies_ni_de_benchmark.py

# run unit tests and cli examples
python -m unittest discover -s tests -v
python scripts/discover_vat_cli.py --crn 06478686 --domain draindepot.co.uk --no-hmrc
python scripts/discover_vat_cli.py --crn 04796537 --domain evolvehousing.org.uk --no-hmrc
python scripts/discover_vat_cli.py --crn 01694255 --no-hmrc
```
*(Note: All `83` HMRC responses in `data/cache/hmrc_cache.json` (`81` valid, `2` invalid) allow Experiments A (`48 / 48`), B (`N = 150`), C (`60 / 60`), the `16 / 17` Peppol/TED/Wikidata audit, and offline CLI checks to reproduce deterministically — e.g. `HMRC_CACHE_ONLY=1 python scripts/01_common_crawl_full_audit.py` — with `0` rate-limited hold-outs.)*

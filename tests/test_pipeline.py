"""unit tests for uk vat extraction, checksum, identity check, and entity matching."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.vat_pipeline import (
    extract_candidates_from_text,
    normalize_company_name,
    normalize_crn,
    resolve_entity_match,
    validate_uk_vat_checksum,
)
from src.web_discovery import _extract_visible_text, _strip_www, evaluate_website_identity


class TestVATChecksumAndExtraction(unittest.TestCase):
    def test_checksum_mod97_and_mod9755_and_excluded_ranges(self) -> None:
        # standard mod 97
        self.assertEqual(validate_uk_vat_checksum("GB 220 4302 31"), (True, "220430231", "mod97"))
        self.assertEqual(validate_uk_vat_checksum("938145311"), (True, "938145311", "mod97"))
        # post-2009 mod 97/55 series
        self.assertEqual(validate_uk_vat_checksum("XI267755458"), (True, "267755458", "mod9755"))
        self.assertEqual(validate_uk_vat_checksum("378065958"), (True, "378065958", "mod9755"))
        # reserved range 100000-999999 should fail standard mod97
        ok, _, scheme = validate_uk_vat_checksum("010000097")
        self.assertNotEqual(scheme, "mod97")
        self.assertNotEqual(scheme, "both")
        self.assertFalse(ok and scheme == "mod97")
        # invalid numbers
        self.assertFalse(validate_uk_vat_checksum("000000000")[0])
        self.assertFalse(validate_uk_vat_checksum("123456788")[0])

    def test_extract_edge_cases(self) -> None:
        # missing space between .uk and vat
        res1 = extract_candidates_from_text("https://draindepot.co.ukVAT No: 938145311. Company Registration Number: 6478686.")
        self.assertEqual(res1["vat_candidates"][0]["vat"], "938145311")
        self.assertEqual(res1["crn_candidates"], ["06478686"])

        # zero-width unicode char inside gb vat
        res2 = extract_candidates_from_text("Company number: NI710297 VAT: GB\u200b 267755458")
        self.assertEqual(res2["vat_candidates"][0]["vat"], "267755458")
        self.assertEqual(res2["crn_candidates"], ["NI710297"])

        # multi-word vat phrase + crn in parentheses
        res3 = extract_candidates_from_text("Registered in England & Wales (12995340). Our VAT number is 378 0659 58.")
        self.assertEqual(res3["vat_candidates"][0]["vat"], "378065958")
        self.assertEqual(res3["crn_candidates"], ["12995340"])

        # 12-digit eori with 000 suffix
        res4 = extract_candidates_from_text("Registered VAT No. GB264687169000")
        self.assertEqual(res4["vat_candidates"][0]["vat"], "264687169")
        self.assertIn("eori_derived", res4["vat_candidates"][0]["methods"])

        # trading-name disclosure + json-ld taxid
        res5 = extract_candidates_from_text('Awdry Law is the trading name of Awdry Law LLP. {"taxID":"137523963"}')
        self.assertEqual(res5["vat_candidates"][0]["vat"], "137523963")
        self.assertEqual(res5["legal_entity_names"], ["AWDRY LAW LLP"])

        # ignore phone numbers and crns that happen to pass checksum
        res6 = extract_candidates_from_text("Tel: 220430231 Company No: 938145311")
        self.assertEqual(res6["vat_candidates"], [])

    def test_rich_html_extraction(self) -> None:
        html_doc = (
            b'<html><head>'
            b'<meta name="description" content="Supplier VAT: GB 220430231">'
            b'<script type="application/ld+json">{"taxID":"938145311"}</script>'
            b'</head><body>'
            b'<noscript>Registered in England No. 06478686</noscript>'
            b'<img src="/logo.png" alt="Certificate VAT Reg. No. 837876176">'
            b'<script>console.log("ignore");</script>'
            b'</body></html>'
        )
        _, txt, _ = _extract_visible_text(html_doc)
        c = extract_candidates_from_text(txt)
        vats = {v["vat"] for v in c["vat_candidates"]}
        self.assertEqual(vats, {"220430231", "938145311", "837876176"})
        self.assertIn("06478686", c["crn_candidates"])


class TestEntityResolutionAndIdentityGate(unittest.TestCase):
    def test_mainframe_quirks_and_fenwicks_subset_trap(self) -> None:
        self.assertEqual(normalize_company_name("PESTCONTROL.CO.UK (RH) LIMIT ED"), "PESTCONTROL CO UK RH LTD")
        self.assertEqual(normalize_company_name("TEN OUT OF TEN PRODUCTIONS LIMITED"), "10 OUT OF 10 PRODUCTIONS LTD")
        self.assertEqual(normalize_crn("6478686"), "06478686")

        # parent vs subsidiary on same page: parent should not get subsidiary's vat
        parent = {"company_number": "05394595", "company_name": "FENWICKS ESTATES LIMITED", "postcode": "PO16 0BG", "prev_name1": ""}
        sub = {"company_number": "12870350", "company_name": "FENWICKS ESTATES (LEE AND GOSPORT) LTD", "postcode": "PO13 9DA", "prev_name1": ""}
        hmrc_sub = {"valid": True, "hmrc_name": "FENWICKS ESTATES (LEE AND GOSPORT) LTD", "hmrc_address": "PO13 9DA GB"}

        r_parent = resolve_entity_match(parent, hmrc_sub, crn_on_page=True, other_page_ch_records=[parent, sub])
        r_sub = resolve_entity_match(sub, hmrc_sub, crn_on_page=True, other_page_ch_records=[parent, sub])
        self.assertEqual(r_parent["match_class"], "AMBIGUOUS_MULTI_ENTITY")
        self.assertFalse(r_parent["is_positive_assignment"])
        self.assertEqual(r_sub["match_class"], "EXACT_MATCH")
        self.assertTrue(r_sub["is_positive_assignment"])

    def test_vat_group_accountant_co_and_prev_name(self) -> None:
        # single-crn site linked via psc to parent vat group
        cphart = {"company_number": "00889832", "company_name": "C.P. HART & SONS LIMITED", "postcode": "SE1 8DY", "prev_name1": ""}
        hmrc_group = {"valid": True, "hmrc_name": "WOLSELEY UK LIMITED", "hmrc_address": "HG4 1SL GB"}
        r_grp = resolve_entity_match(cphart, hmrc_group, crn_on_page=True)
        self.assertEqual(r_grp["match_class"], "VAT_GROUP_OR_PARENT_MATCH")
        self.assertTrue(r_grp["is_positive_assignment"])

        # strip c/o accountant suffix
        tb = {"company_number": "02170438", "company_name": "TOUCH-BASE LIMITED", "postcode": "RG12 7PB", "prev_name1": ""}
        hmrc_co = {"valid": True, "hmrc_name": "TOUCH-BASE LTD C/O SSM ACCOUNTANTS LTD", "hmrc_address": "BH14 8UF GB"}
        r_co = resolve_entity_match(tb, hmrc_co, crn_on_page=True)
        self.assertEqual(r_co["match_class"], "ACCOUNTANT_CO_MATCH")
        self.assertTrue(r_co["is_positive_assignment"])

    def test_virtual_office_postcode_density_guard(self) -> None:
        ch_rec = {
            "company_number": "14999999",
            "company_name": "ALPHA HORIZON WIDGETS LTD",
            "prev_name1": "LEGACY BETA WIDGETS LTD",
            "postcode": "WC2H 9JQ",
            "post_town": "LONDON",
            "addr1": "71-75 SHELTON STREET",
        }
        # unrelated page at high-density virtual office postcode (84k companies) without company name
        bad_text = "Unrelated Consulting LLP Registered office: 71-75 Shelton Street London WC2H 9JQ VAT GB 220430231"
        ev_bad = evaluate_website_identity(ch_rec, bad_text, postcode_company_count=84042)
        self.assertEqual(ev_bad["identity_tier"], "TIER4_COLLISION")
        self.assertFalse(ev_bad["identity_verified"])
        self.assertTrue(ev_bad["shared_postcode_blocked"])

        # page showing previous legal name + shared postcode passes tier 2
        prev_text = "Welcome to Legacy Beta Widgets Ltd, 71-75 Shelton Street, London WC2H 9JQ"
        ev_prev = evaluate_website_identity(ch_rec, prev_text, postcode_company_count=84042)
        self.assertEqual(ev_prev["identity_tier"], "TIER2_POSTCODE")
        self.assertTrue(ev_prev["identity_verified"])
        self.assertTrue(ev_prev["prev_name_on_page"])

    def test_multilingual_vat_and_crn_extraction(self) -> None:
        # french uk charity disclosure
        fr = extract_candidates_from_text("Société enregistrée en Angleterre et au Pays de Galles (7127101). TVA : 371541506.")
        self.assertEqual(fr["vat_candidates"][0]["vat"], "371541506")
        self.assertIn("07127101", fr["crn_candidates"])

        # german impressum for uk company
        de = extract_candidates_from_text("1 Stonecutter Street, London EC4A 4AH, USt-IdNr.: 791726106")
        self.assertEqual(de["vat_candidates"][0]["vat"], "791726106")
        self.assertTrue(de["has_uk_corroboration"])

        # welsh disclosure
        cy = extract_candidates_from_text("Cofrestredig yng Nghymru (12995340). TAW: 378 0659 58")
        self.assertEqual(cy["vat_candidates"][0]["vat"], "378065958")
        self.assertIn("12995340", cy["crn_candidates"])

        # french siren/tva should not match uk vat
        non_uk = extract_candidates_from_text("Numéro de TVA : FR81775670417")
        self.assertEqual(non_uk["vat_candidates"], [])

    def test_horizontal_html_table_and_www_strip(self) -> None:
        html_tbl = (
            b"<html><body><table>"
            b"<tr><th>Company Registration No</th><th>VAT Registration No</th></tr>"
            b"<tr><td>06478686</td><td>938145311</td></tr>"
            b"</table></body></html>"
        )
        _, txt, _ = _extract_visible_text(html_tbl)
        c = extract_candidates_from_text(txt)
        self.assertIn("06478686", c["crn_candidates"])
        self.assertEqual(c["vat_candidates"][0]["vat"], "938145311")

        # make sure _strip_www does not eat leading 'w' on normal domains
        self.assertEqual(_strip_www("www.westermans.com"), "westermans.com")
        self.assertEqual(_strip_www("wdtrust.org.uk"), "wdtrust.org.uk")

    def test_limited_splits_the_prefix_and_group_sibling(self) -> None:
        self.assertEqual(normalize_company_name("THE BEAUTY ROOM (SPALDING) L IMITED"), "THE BEAUTY ROOM SPALDING LTD")
        self.assertEqual(normalize_company_name("ACME WIDGETS LIMITE D"), "ACME WIDGETS LTD")

        nras_ch = {"company_number": "07127101", "company_name": "THE NATIONAL RHEUMATOID ARTHRITIS SOCIETY", "postcode": "SL6 3LW", "prev_name1": ""}
        nras_hmrc = {"valid": True, "hmrc_name": "NATIONAL RHEUMATOID ARTHRITIS SOCIETY", "hmrc_address": "SL6 3LW GB"}
        r_nras = resolve_entity_match(nras_ch, nras_hmrc, crn_on_page=True)
        self.assertEqual(r_nras["match_class"], "EXACT_MATCH")
        self.assertEqual(r_nras["name_score"], 100.0)

        # group sibling on multi-crn page stays on hold instead of getting sibling vat
        shield_mech = {"company_number": "09748445", "company_name": "SHIELD MECHANICAL ELECTRICAL & FACILITIES SERVICES LTD", "postcode": "BS15 3QY", "prev_name1": ""}
        shield_env = {"company_number": "01889657", "company_name": "SHIELD ENVIRONMENTAL SERVICES LIMITED", "postcode": "BS15 3QY", "prev_name1": ""}
        hmrc_env = {"valid": True, "hmrc_name": "SHIELD ENVIRONMENTAL SERVICES LIMITED", "hmrc_address": "BS15 3QY GB"}
        r_sib = resolve_entity_match(shield_mech, hmrc_env, crn_on_page=True, other_page_ch_records=[shield_mech, shield_env])
        self.assertEqual(r_sib["match_class"], "AMBIGUOUS_MULTI_ENTITY")
        self.assertTrue(r_sib["corporate_group_sibling"])
        self.assertTrue(r_sib["psc_verified"])
        self.assertEqual(r_sib["quality_grade"], "C_GROUP_SIBLING_HOLD")
        self.assertFalse(r_sib["is_positive_assignment"])

    def test_psc_group_link_agency_leak_and_cardinality(self) -> None:
        from src.vat_pipeline import audit_batch_cardinality

        # 2-hop psc link: salon software -> jonas -> constellation <- gladstone
        salon = {"company_number": "08930241", "company_name": "SALON SOFTWARE SOLUTIONS LIMITED", "postcode": "OX10 9BT", "prev_name1": ""}
        hmrc_gladstone = {"valid": True, "hmrc_name": "GLADSTONE LIMITED", "hmrc_address": "HITHERCROFT ROAD WALLINGFORD OX10 9BT GB"}
        r_psc = resolve_entity_match(salon, hmrc_gladstone, crn_on_page=True)
        self.assertEqual(r_psc["match_class"], "VAT_GROUP_OR_PARENT_MATCH")
        self.assertTrue(r_psc["psc_verified"])
        self.assertEqual(r_psc["psc_relationship"], "COMMON_PSC_PARENT:09206065")
        self.assertEqual(r_psc["quality_grade"], "A_PSC_GROUP_VERIFIED")
        self.assertEqual(r_psc["confidence_score"], 0.95)
        self.assertTrue(r_psc["is_positive_assignment"])

        # unrelated web agency vat in footer (different postcode, no psc link)
        bobs = {"company_number": "99887766", "company_name": "BOBS PLUMBING SERVICES LTD", "postcode": "SW1A 1AA", "prev_name1": ""}
        hmrc_agency = {"valid": True, "hmrc_name": "PIXEL SHOPIFY AGENCY LTD", "hmrc_address": "10 TECH STREET LONDON EC2A 4NE GB"}
        r_leak = resolve_entity_match(bobs, hmrc_agency, crn_on_page=True)
        self.assertEqual(r_leak["match_class"], "UNRELATED_THIRD_PARTY_VAT")
        self.assertFalse(r_leak["is_positive_assignment"])
        self.assertEqual(r_leak["quality_grade"], "F_REJECTED")
        self.assertEqual(r_leak["confidence_score"], 0.0)

        # batch cardinality check catches unverified reuse of one vat across two crns
        batch = [
            {"vat": "999888777", "ch_number": "11111111", "is_positive_assignment": True, "psc_verified": False},
            {"vat": "999888777", "ch_number": "22222222", "is_positive_assignment": True, "psc_verified": False},
        ]
        card = audit_batch_cardinality(batch, crn_key="ch_number")
        self.assertEqual(card["cardinality_anomalies_count"], 1)
        self.assertFalse(batch[0]["is_positive_assignment"])
        self.assertEqual(batch[0]["match_class"], "CARDINALITY_ANOMALY_QUARANTINE")

    def test_peppol_lookup_and_slug_variants(self) -> None:
        from src.vat_pipeline import lookup_peppol_vats
        from src.web_discovery import generate_domain_candidates

        cands_banks = generate_domain_candidates("H.J. BANKS AND COMPANY LIMITED")
        self.assertNotIn("hjbanksand.co.uk", cands_banks)
        self.assertIn("banksgroup.co.uk", cands_banks)

        cands_silver = generate_domain_candidates("SILVERLAKE GARAGE (MOTOR SALVAGE) LIMITED")
        self.assertIn("silverlake.co.uk", cands_silver)

        self.assertEqual(normalize_company_name("ROBOTT DESIGN CONSULTANCY LT D"), "ROBOTT DESIGN CONSULTANCY LTD")

        pep = lookup_peppol_vats(["01694255", "06520013"])
        self.assertEqual(pep["01694255"]["vat"], "376871014")
        self.assertEqual(pep["06520013"]["vat"], "932547615")

    def test_nonprofit_slugs_and_registry_isolation(self) -> None:
        from src.vat_pipeline import is_explicit_crn_registry_method, lookup_peppol_vats
        from src.web_discovery import generate_domain_candidates

        cands_np = generate_domain_candidates(
            "FAMOUS TRAINS LTD",
            company_category="PRI/LTD BY GUAR/NSC (Private, limited by guarantee, no share capital)",
        )
        self.assertIn("famoustrains.org.uk", cands_np)

        pep_sc = lookup_peppol_vats(["SC114142"])
        self.assertEqual(pep_sc["SC114142"]["vat"], "481234360")

        self.assertTrue(is_explicit_crn_registry_method("peppol_directory:peppol_gb_crn"))
        self.assertTrue(is_explicit_crn_registry_method("TED_EXPLICIT_CRN"))
        self.assertTrue(is_explicit_crn_registry_method("WIKIDATA_P3608"))
        self.assertFalse(is_explicit_crn_registry_method("peppol_directory:peppol_exact_name"))

        # registry lookup with explicit crn stays isolated from unrelated page crns
        vitta = {"company_number": "13546793", "company_name": "VITTA GROUP LIMITED", "postcode": "S12 2DR", "prev_name1": ""}
        hmrc_shs = {"valid": True, "hmrc_name": "SPECIALIST HEALTH SOLUTIONS LIMITED", "hmrc_address": "S12 2DR GB"}
        r_iso = resolve_entity_match(vitta, hmrc_shs, crn_on_page=True, other_page_ch_records=None)
        self.assertEqual(r_iso["match_class"], "VAT_GROUP_OR_PARENT_MATCH")
        self.assertTrue(r_iso["is_positive_assignment"])


if __name__ == "__main__":
    unittest.main()

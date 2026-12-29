"""Direct retailer legal navigation and source provenance remain bounded."""
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup
from shopsleuth import merchant, research, findings, grades

HOME="https://www.shopfixture.co.nz/"
DOMAIN="shopfixture.co.nz"
TERMS=HOME+"terms"
REFUND=HOME+"refund-policy"
CONTACT=HOME+"contact.html"
TRADE="https://www.trademe.co.nz/a/marketplace/stores/fixture-shop"

def soup(html):
    return BeautifulSoup(html,"html.parser")

class LinkedMerchantTests(unittest.TestCase):
    def test_footer_legal_navigation_prioritises_terms_and_refund_not_private_or_other_hosts(self):
        page=soup(f'<footer><a href="/about_us">About Us</a><a href="/terms">Terms &amp; Conditions</a><a href="/refund-policy">Refund Policy</a><a href="/contact.html">Contact Us</a><a href="/account">Contact Us</a><a href="/terms?id=secret">Terms</a><a href="https://evil.example/refund-policy">Refund Policy</a></footer>')
        self.assertEqual(merchant.linked_disclosures(page,HOME),[TERMS,REFUND,CONTACT])

    def test_explicit_we_are_company_declaration_in_terms(self):
        page=soup("<main><p>We are Example Shop Limited, trading as Fixture Shop.</p></main>")
        self.assertEqual(merchant._corporate_operators(page,DOMAIN,True,TERMS),{"Example Shop Limited"})
        self.assertEqual(merchant.inspect(page,DOMAIN,True,page_url=TERMS)[2],["Example Shop Limited"])
        self.assertEqual(merchant._corporate_operators(page,DOMAIN,False,TERMS),set())

    def test_linked_reads_exact_same_origin_once_and_no_search_dependency(self):
        rows=[{"source":"Retailer website","url":HOME,"_merchant_links":[TERMS,REFUND,CONTACT]}]
        def read(url,*args,**kwargs):
            pages={TERMS:b"<main><p>We are Example Shop Limited, trading as Fixture Shop.</p></main>",
                   REFUND:f'<main><p>Our returns policy covers purchases from our website and <a href="{TRADE}">our Trade Me store</a>.</p></main>'.encode()}
            return url,pages[url]
        with patch.object(merchant,"fetch",side_effect=read) as fetch:
            found=merchant.read_linked_disclosures(rows,DOMAIN,())
        self.assertEqual(fetch.call_count,2)
        self.assertIn("Example Shop Limited",found[0]["merchant_names"])
        self.assertEqual(found[1]["_marketplace_links"],[TRADE])
        self.assertTrue(all(call.kwargs["allow_redirects"] is False for call in fetch.call_args_list))

    def test_contact_channels_are_claims_not_personal_text_or_identity(self):
        page=soup('<main><h1>Contact Us</h1><p><a href="mailto:sales@shopfixture.co.nz">Email us</a><a href="tel:0123456789">Call us</a></p></main>')
        facts,signals,names,_=merchant.inspect(page,DOMAIN,True,page_url=CONTACT)
        self.assertIn("merchant_contact",signals)
        self.assertNotIn("merchant_identity",signals)
        self.assertNotIn("sales@",str(facts))
        self.assertNotIn("0123456789",str(facts))

    def test_directory_company_record_requires_exact_website_and_labelled_nzbn(self):
        url="https://www.checkbase.co.nz/company/example-shop-limited"
        html=f'<main><h1>Example Shop Limited</h1><a href="{HOME}">Visit website</a><dl><dt>NZBN</dt><dd>9429041559406</dd></dl></main>'
        row=merchant._directory_claim(soup(html),DOMAIN,url)
        self.assertEqual(row["merchant_names"],["Example Shop Limited"])
        self.assertEqual(row["source"],"Third-party business directory")
        self.assertNotIn("merchant_domain_corroborated",row["signals"])
        self.assertNotIn("_registry_claims",row)
        self.assertIsNone(merchant._directory_claim(soup(html.replace(HOME,"https://shopfixture.co.nz.evil.example/")),DOMAIN,url))
        self.assertIsNone(merchant._directory_claim(soup(html.replace("Visit website","Related website")),DOMAIN,url))
        with patch.object(merchant,"fetch",return_value=(url,html.encode())):
            got=merchant._read(url,False,DOMAIN,())
        self.assertEqual(got["source"],"Third-party business directory")

    def test_legacy_store_link_canonicalised_without_accepting_member_query(self):
        raw='<p>Our returns policy covers purchases made from our <a href="https://www.trademe.co.nz/stores/fixture-shop">Trade Me store</a>.</p>'
        self.assertEqual(merchant.marketplace_links(soup(raw),REFUND),[TRADE])
        self.assertEqual(merchant.marketplace_links(soup(raw.replace("/stores/fixture-shop","/Members/Listings.aspx?member=1234")),REFUND),[])

    def test_marketplace_link_without_direct_feedback_is_context_only(self):
        with patch.object(research,"normalise",side_effect=lambda url,*args:url),patch.object(research,"fetch",side_effect=ValueError("unavailable")):
            rows=research.marketplace_feedback([{"url":REFUND,"_marketplace_links":[TRADE]}],DOMAIN,())
        self.assertTrue(rows[0]["marketplace_linked"])
        self.assertNotIn("marketplace_feedback",rows[0])
        self.assertNotIn("%",str(rows[0]))
        shopping={"mode":"merchant","website":{},"product":{"applicable":False},"reviews":[]}
        self.assertIsNone(grades.assess(shopping,rows)["website"]["grade"])
        self.assertIn("could not be directly verified",findings.summary(shopping,rows,grades.assess(shopping,rows)))

    def test_aggregated_review_directory_does_not_add_second_independent_vote(self):
        vote={"kind":"website","rating":2.2,"count":65}
        original={**vote,"source_host":"nz.trustpilot.com"}
        aggregate={**vote,"source_host":"ratingfacts.com","rating":1.8,"count":21}
        self.assertEqual(research._rating([original,aggregate],"website")["sources"],1)
        self.assertEqual(research._rating([aggregate],"website")["sources"],1)
        shopping={"mode":"merchant","website":{"sources":1},"product":{"applicable":False},"reviews":[aggregate,original]}
        self.assertEqual(grades.assess(shopping,[])["website"]["score"],44)
        self.assertIn("Trustpilot",findings.summary(shopping,[],grades.assess(shopping,[])))
        shopping["reviews"]=[aggregate]
        self.assertIn("may republish",findings.summary(shopping,[],grades.assess(shopping,[])))

if __name__=="__main__": unittest.main()

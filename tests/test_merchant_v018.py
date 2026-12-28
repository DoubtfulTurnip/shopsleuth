"""Synthetic v0.18 merchant-source ranking and identity attribution regressions."""
import json
from unittest import TestCase
from unittest.mock import patch
from bs4 import BeautifulSoup
from shopsleuth import merchant, research, business_registry

DOMAIN="shopfixture.co.nz"
HOME="https://www.shopfixture.co.nz/"
SETTINGS={"SHOPSLEUTH_SEARXNG_ENABLED":"1"}
OWNER="https://operator.example/nz/about/"
POLICY="https://help.shopfixture.co.nz/returns-policy/"
OFFICIAL="https://www.nzx.com/companies/FIX"
NOISE="https://chromewebstore.google.com/detail/extension/fixture"
ABOUT=HOME+"about/"
NAME="Fixture Trading Limited"


def row(url,title="",snippet=""):
    return {"url":url,"title":title,"snippet":snippet}


def evidence(html,url,domain=DOMAIN,own=False,blocked=()):
    with patch.object(merchant,"fetch",return_value=(url,html.encode())):
        return merchant._read(url,own,domain,blocked)


class MerchantV018Tests(TestCase):
    def test_rank_authoritative_and_own_policies_ahead_of_marketplace_extension(self):
        hits=[
            row(NOISE,DOMAIN+" marketplace sellers",DOMAIN+" Marketplace"),
            row("https://random.example/2016/article",DOMAIN+" acquired in 2016"),
            row("https://trustpilot.com/review/"+DOMAIN,DOMAIN+" reviews"),
            row("https://fake.shopfixture.co.nz.evil.example/about",DOMAIN+" About"),
            row(HOME+"products/fixture",DOMAIN+" product returns"),
            row(OWNER,DOMAIN+" operator company",DOMAIN+" retail website"),
            row(POLICY,DOMAIN+" returns policy"),
            row(OFFICIAL,"Fixture Trading Limited company record",DOMAIN),
        ]
        chosen=merchant.candidate_rows(hits,DOMAIN,(),True,operator="operator.example")
        urls=[u for u,_ in chosen]
        self.assertEqual(urls[:2],[OFFICIAL,POLICY])
        self.assertIn(OWNER,urls)
        self.assertNotIn(NOISE,urls)
        self.assertTrue(all("trustpilot" not in u and "evil.example" not in u and "/products/" not in u for u in urls))

    def test_refusal_blocks_all_same_publisher_subdomains_and_redirect_hops(self):
        candidates=[row(ABOUT,DOMAIN+" About","operator.example acquired the brand in 2016."),
                    row(POLICY,DOMAIN+" returns"),
                    row("https://support.shopfixture.co.nz/contact",DOMAIN+" contact"),
                    row(OWNER,DOMAIN+" corporate site",DOMAIN+" retailer")]
        def queries(query,*args):
            return candidates
        calls=[]
        def fetch(url,blocked,*,read_seconds):
            calls.append((url,blocked))
            # Every fetch hop will apply the augmented protected suffix list.
            self.assertIn(DOMAIN,blocked)
            self.assertEqual(url,OWNER)
            return url,b'<p>Operator Limited operates shopfixture.co.nz.</p>'
        with patch.object(research,"query_links",side_effect=queries) as q, patch.object(merchant,"fetch",side_effect=fetch):
            result=merchant.collect(HOME,(),SETTINGS,["identity","policies","complaints"],False)
        self.assertEqual(len(result),1)
        self.assertEqual(len(calls),1)
        self.assertLessEqual(q.call_count,3)
        self.assertNotIn("merchant_domain_corroborated",result[0]["signals"])

    def test_sibling_of_refused_subdomain_is_not_external(self):
        blocked="store.shopfixture.co.nz"
        candidate=row("https://help.shopfixture.co.nz/contact",blocked+" contact")
        self.assertEqual(merchant.candidate_rows([candidate],blocked,(),False),[])

    def test_official_record_exact_structured_legal_name_is_corroboration_not_safety(self):
        data={"@type":"Corporation","legalName":NAME,"url":HOME}
        item=evidence('<script type="application/ld+json">'+json.dumps(data)+'</script>',OFFICIAL)
        self.assertIn("merchant_domain_corroborated",item["signals"])
        self.assertEqual(item["_registry_claims"]["names"],[NAME])
        summary=merchant.assessment([{**item,"id":"E1"}])
        self.assertEqual(summary["identity"]["source_level"],"corroborated")
        self.assertTrue(summary["identity"]["corroborated"])
        self.assertEqual(summary["identity"]["names"],[NAME])
        self.assertEqual(summary["identity"]["corroborating_evidence_ids"],["E1"])
        self.assertFalse(summary["coverage"]["registry_verified"])

    def test_official_website_field_matches_exact_host_not_bare_link(self):
        data='<h1>Fixture Trading Limited (FIX)</h1><table><tr><th>Company website</th><td><a href="'+HOME+'">Website</a></td></tr></table>'
        result=evidence(data,OFFICIAL)
        self.assertIn("merchant_domain_corroborated",result["signals"])
        falsepages=[
            '<h1>'+NAME+'</h1><footer><a href="'+HOME+'">Website</a></footer>',
            '<h1>'+NAME+'</h1><tr><th>News</th><td><a href="'+HOME+'">Website</a></td></tr>',
            '<h1>'+NAME+'</h1><tr hidden><th>Website</th><td><a href="'+HOME+'">Website</a></td></tr>',
            '<h1>'+NAME+'</h1><tr><th>Website</th><td><a href="https://'+DOMAIN+'.fake.example/">Website</a></td></tr>',
        ]
        for html in falsepages:
            with self.subTest(html=html):
                candidate=evidence(html,OFFICIAL)
                self.assertNotIn("merchant_domain_corroborated",(candidate or {}).get("signals",[]))

    def test_unrecognised_publisher_history_and_non_company_route_never_corroborate(self):
        data='<p>'+DOMAIN+' is operated by '+NAME+'.</p>'
        for url in ("https://nzx.com.fake.example/companies/FIX","https://nzx.com/news/FIX",
                    "http://nzx.com/companies/FIX",OWNER):
            with self.subTest(url=url):
                item=evidence(data,url)
                self.assertNotIn("merchant_domain_corroborated",(item or {}).get("signals",[]))
        historical=evidence('<p>Fixture Trading Limited acquired '+DOMAIN+' in 2016.</p>',OFFICIAL)
        self.assertIn("merchant_history",historical["signals"])
        self.assertNotIn("merchant_domain_corroborated",historical["signals"])

    def test_legal_operator_on_retailer_contact_can_be_register_lead(self):
        contact=HOME+"contact-us/"
        item=evidence('<p>Fixture Trading Limited T/A Fixture Shop.</p>',contact,own=True)
        self.assertEqual(item["merchant_names"],[NAME])
        self.assertEqual(item["_registry_claims"]["names"],[NAME])
        self.assertNotIn("merchant_domain_corroborated",item["signals"])
        # Current global LEI lookup requires only a unique explicit legal name;
        # never pass brand names, director names or guesses.
        with patch.object(business_registry,"lookup",return_value=None) as lookup:
            business_registry.collect([item],{"gleif":True},None)
        lookup.assert_called_once_with("gleif",None,NAME,None,None)

    def test_hidden_personal_or_denied_claims_not_promoted(self):
        for html in (
            '<p><span hidden>This website is operated by '+NAME+'.</span></p>',
            '<p>This website is not operated by '+NAME+'.</p>',
            '<p>The director of this site is Jane Doe; this website is operated by '+NAME+'.</p>',
            '<p>alice@'+DOMAIN+' is operated by '+NAME+'.</p>',
            '<p>Unrelated product warranty by '+NAME+'.</p>',
        ):
            result=merchant.inspect(BeautifulSoup(html,"html.parser"),DOMAIN,True,page_url=HOME+"products/fixture")
            self.assertEqual(result,([],[],[],[]))
        # Hidden association on a verified official source still not enough.
        row_=evidence('<p hidden>'+DOMAIN+' is operated by '+NAME+'.</p>',OFFICIAL)
        self.assertIsNone(row_)

    def test_corrobating_name_conflict_overrides_authority(self):
        data={"@type":"Corporation","legalName":NAME,"url":HOME}
        item=evidence('<script type="application/ld+json">'+json.dumps(data)+'</script>',OFFICIAL)
        own={"id":"E2","url":HOME,"source":"Retailer website","signals":["merchant_identity"],"merchant_names":["Different Trading Limited"]}
        summary=merchant.assessment([{**item,"id":"E1"},own])
        self.assertEqual(summary["identity"]["status"],"conflicting")
        self.assertFalse(summary["identity"]["corroborated"])

    def test_bounded_actions_only_and_existing_sources_not_reopened(self):
        hits=[row(ABOUT,DOMAIN+" About"),
              row(POLICY,DOMAIN+" returns"),
              *[row("https://publisher"+str(n)+".example/about",DOMAIN+" company") for n in range(8)]]
        existing=[{"url":ABOUT,"signals":["merchant_identity"]}]
        with patch.object(research,"query_links",return_value=hits) as q, patch.object(merchant,"fetch",side_effect=ValueError("not available")) as f:
            merchant.collect(HOME,(),SETTINGS,["identity","https://evil.example?q=private","policies","complaints"],True,existing=existing)
        self.assertLessEqual(q.call_count,3)
        self.assertLessEqual(f.call_count,4)
        self.assertTrue(any(q_.args[0].startswith("site:"+DOMAIN) for q_ in q.call_args_list))
        self.assertTrue(all("evil.example" not in q_.args[0] for q_ in q.call_args_list))
        self.assertNotIn(ABOUT,[f_.args[0] for f_ in f.call_args_list])

    def test_optional_third_family_dispatches_only_when_not_spent_on_operator(self):
        actions=[]
        with patch.object(research,"query_links",return_value=[row(POLICY,DOMAIN+" returns")]) as q, patch.object(merchant,"fetch",side_effect=ValueError("unavailable")):
            merchant.collect(HOME,(),SETTINGS,["identity","policies","complaints"],True,actions_done=actions)
        self.assertEqual(q.call_count,3)
        self.assertEqual(actions,["identity","policies","complaints"])
        self.assertIn("consumer protection",q.call_args_list[-1].args[0])
        actions=[]
        with patch.object(research,"query_links",return_value=[row(ABOUT,DOMAIN+" About","operator.example acquired this brand.")]) as q, patch.object(merchant,"fetch",side_effect=ValueError("unavailable")):
            merchant.collect(HOME,(),SETTINGS,["identity","policies","complaints"],False,actions_done=actions)
        self.assertEqual(q.call_count,3)
        self.assertEqual(actions,["identity","policies"])
        self.assertIn('site:operator.example "shopfixture.co.nz" about',q.call_args_list[-1].args[0])

    def test_discovered_direct_operator_about_preferred_without_duplicate_homepage(self):
        about_index=row(ABOUT,DOMAIN+" About","operator.example acquired the brand.")
        def query(q,*args):
            if 'site:operator.example' in q:
                return [row("https://operator.example/","Corporate homepage"),
                        row(OWNER,"Corporate About",DOMAIN+" website")]
            return [about_index]
        with patch.object(research,"query_links",side_effect=query), patch.object(merchant,"fetch",side_effect=ValueError("unavailable")) as f:
            merchant.collect(HOME,(),SETTINGS,["identity","policies"],False)
        self.assertEqual([call.args[0] for call in f.call_args_list],[OWNER])

    def test_ambiguous_corporate_prose_does_not_upgrade_official_evidence(self):
        for html in (
            '<p>'+DOMAIN+' is operated by a scammer pretending to be '+NAME+'.</p>',
            '<p>According to a rumour '+NAME+' operates '+DOMAIN+'.</p>',
            '<p>'+DOMAIN+' is not operated by '+NAME+'.</p>',
        ):
            item=evidence(html,OFFICIAL)
            self.assertNotIn("merchant_domain_corroborated",(item or {}).get("signals",[]))

    def test_observed_operator_host_homepage_is_a_bounded_discovery_lead(self):
        about_index=row(ABOUT,DOMAIN+" About","operator.example acquired the brand.")
        def query(q,*args):
            return [] if q.startswith("site:operator.example") else [about_index]
        def read(url,blocked,**kwargs):
            self.assertIn("shopfixture.co.nz",blocked)
            if url=="https://operator.example/":
                return url,b'<footer><a href="/about/">About us</a></footer>'
            if url=="https://operator.example/about/":
                return url,b'<p>Operator owns and operates retail websites including <a href="https://shopfixture.co.nz/">Shop Fixture</a>.</p>'
            raise AssertionError("Unexpected URL")
        with patch.object(research,"query_links",side_effect=query) as q, patch.object(merchant,"fetch",side_effect=read) as f:
            results=merchant.collect(HOME,(),SETTINGS,["identity","policies"],False)
        self.assertEqual(q.call_count,3)
        self.assertEqual(f.call_count,2)
        self.assertEqual(results[0]["url"],"https://operator.example/about/")
        self.assertIn("merchant_identity",results[0]["signals"])
        self.assertNotIn("merchant_domain_corroborated",results[0]["signals"])

    def test_visible_legal_terms_define_reported_contracting_entity(self):
        url=HOME+"terms-conditions/online-orders"
        item=evidence("<p>Fixture Trading Limited (Fixture, we, us, our) is pleased to offer you goods through our website.</p>",url,own=True)
        self.assertIn("merchant_identity",item["signals"])
        self.assertIn(NAME,item["_registry_claims"]["names"])
        self.assertNotIn("merchant_domain_corroborated",item["signals"])
        for html, location in [
            ("<p hidden>Fixture Trading Limited (Fixture, we, us, our) sells goods.</p>",url),
            ("<p>Fixture Trading Limited (Fixture, we, us, our) sells goods.</p>",HOME+"product/thing"),
            ("<p>Third Party Limited (we, us, our) supplies a warranty.</p>",HOME+"returns")]:
            candidate=evidence(html,location,own=True)
            self.assertNotIn("merchant_identity",(candidate or {}).get("signals",[]))

    def test_legal_terms_with_operator_name_rank_ahead_of_generic_policies(self):
        terms=HOME+"terms-conditions/online-orders"
        hits=[row(POLICY,"Returns policy"),row(ABOUT,"About us"),
              row(terms,"Terms of sale","Fixture Trading Limited (Fixture, we, us, our) offers goods.")]
        urls=[link for link,own in merchant.candidate_rows(hits,DOMAIN,(),True)]
        self.assertIn(terms,urls[:2])

    def test_unreadable_legal_page_not_treated_as_identity(self):
        with patch.object(merchant,"fetch",side_effect=ValueError("HTTP 403")):
            self.assertIsNone(merchant._read(HOME+"terms-conditions/online-orders",True,DOMAIN,()))

    def test_unreadable_legal_terms_are_an_unverified_lead_only(self):
        legal=HOME+"terms-conditions/online-sale"
        hits=[row(legal,"Terms of sale")]
        with patch.object(research,"query_links",return_value=hits), patch.object(merchant,"fetch",side_effect=ValueError("HTTP 403")):
            result=merchant.collect(HOME,(),SETTINGS,["identity","policies"],True)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["source"],"Unverified merchant legal terms lead")
        self.assertEqual(result[0]["url"],legal)
        self.assertEqual(result[0]["signals"],[])
        with patch.object(research,"query_links",return_value=hits), patch.object(merchant,"fetch",side_effect=ValueError("HTTP 403")):
            self.assertEqual(merchant.collect(HOME,(),SETTINGS,["identity","policies"],False),[])

    def test_official_directory_reports_domain_without_legal_ownership(self):
        from shopsleuth import trust
        url="https://www.supergold.govt.nz/offers/123"
        page='<main><h2>About Fixture Shop</h2><div><div>Website</div><div><a href="'+HOME+'">'+DOMAIN+'</a></div></div></main>'
        item=evidence(page,url)
        self.assertEqual(item["signals"],["merchant_directory_match"])
        self.assertNotIn("merchant_domain_corroborated",item["signals"])
        t=trust.assessment([{**item,"id":"E1"}],{"identity":{"status":"unknown"}},{})
        self.assertEqual(t["identity"]["label"],"Website listed by public authority")
        self.assertEqual(t["identity"]["evidence_ids"],["E1"])
        self.assertIsNone(evidence(page.replace("Website","Other link"),url))
        self.assertIsNone(evidence(page.replace(HOME,"https://evil.example/"),url))
        self.assertFalse(merchant._official_directory("https://supergold.govt.nz.evil.example/offers/123"))
        self.assertTrue(any(link==url for link,_ in merchant.candidate_rows([row(url,"Fixture Shop")],DOMAIN,(),False)))

    def test_official_directory_variants_count_once(self):
        urls=["https://supergold.govt.nz/offers/123","https://www.supergold.govt.nz/offers/123/"]
        rows=[row(link,DOMAIN) for link in urls]
        chosen=merchant.candidate_rows(rows,DOMAIN,(),False)
        self.assertEqual(len(chosen),1)
        self.assertEqual(merchant.candidate_rows(rows,DOMAIN,(),False,existing=[{"url":urls[0]}]),[])

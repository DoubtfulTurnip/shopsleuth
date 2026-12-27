import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet
from shopsleuth import business_registry as br, db, investigate, settings, provider_probe, sources

COMPANY="Example Retail Limited"
UK="00000006"
GUID="00000000-0000-4000-8000-000000000001"
UKKEY="fixture-key-only"
LEI=br.FIXTURES["gleif"]


def gleif_data(name=COMPANY):
    return {"lei":LEI,"entity":{"legalName":{"name":name},"category":"GENERAL","status":"ACTIVE",
        "legalAddress":{"addressLines":["PRIVATE ADDRESS FIXTURE"]}},
        "registration":{"status":"ISSUED","corroborationLevel":"FULLY_CORROBORATED"}}


class GlobalRegisterTests(TestCase):
    def test_identifier_checksums_and_grouped_footer(self):
        for provider,number in br.FIXTURES.items():
            self.assertTrue(br.valid_id(provider,number),provider)
            self.assertFalse(br.valid_id(provider,number+"!"))
        soup=BeautifulSoup('<p>Company number 99999999</p><footer>ABN 74 172 177 893; Company number 00000006; SIREN 356 000 000</footer>',"html.parser")
        claims=br.claims(soup,"https://example.co.uk/product/kettle")
        self.assertEqual(claims["ids"],{"companies_house":[UK],"abn":[br.FIXTURES["abn"]],"siren":[br.FIXTURES["siren"]]})
        self.assertEqual(br.claims(soup,"https://example.com/product/kettle")["ids"].get("companies_house"),None)
        hidden=BeautifulSoup('<footer><span hidden>ABN 74 172 177 893</span></footer><p>LEI '+LEI+'</p>',"html.parser")
        self.assertEqual(br.claims(hidden,"https://example.com/product/kettle")["ids"],{})

    def test_structured_legal_name_and_lei_same_domain_only(self):
        soup=BeautifulSoup('<script type="application/ld+json">{"@graph":[{"@type":"Organization","url":"https://example.com/","legalName":"Example Retail Limited","leiCode":"'+LEI+'"},{"@type":"Product","url":"https://example.com/","legalName":"Bad Retail Limited","leiCode":"'+LEI+'"},{"@type":"Organization","url":"https://other.example/","legalName":"Different Retail Limited"}]}</script>',"html.parser")
        value=br.claims(soup,"https://www.example.com/product/kettle")
        self.assertEqual(value,{"ids":{"gleif":[LEI]},"names":[COMPANY]})

    def test_nzbn_grouped_footer_and_no_external_registration_claims(self):
        from shopsleuth import nzbn
        soup=BeautifulSoup('<footer>NZBN: 9429 0001 06078</footer>',"html.parser")
        self.assertEqual(br.claims(soup,"https://example.com/product/kettle")["ids"]["nzbn"],[nzbn.FIXTURE])
        row={"source":"External merchant disclosure","url":"https://other.example/","signals":[],"facts":[],
             "merchant_nzbns":[nzbn.FIXTURE]}
        with patch.object(investigate,"site",return_value=[row]),patch.object(nzbn,"lookup") as lookup:
            investigate.investigate("https://example.com/",(),settings={"NZBN_API_KEY":"fixture"},region="NZ")
        lookup.assert_not_called()

    @patch("shopsleuth.business_registry.provider_json")
    def test_global_name_exact_complete_results_only(self,send):
        attrs=gleif_data()
        send.return_value={"data":[{"id":LEI,"attributes":attrs}],"meta":{"pagination":{"total":1}}}
        result=br.lookup("gleif",None,COMPANY)
        self.assertEqual(result["signals"],["registry_record_found"])
        self.assertIn("does not establish",str(result))
        self.assertNotIn("PRIVATE ADDRESS",str(result))
        self.assertEqual(send.call_args.kwargs["params"],{"filter[entity.legalName]":COMPANY,"page[size]":10})
        send.return_value["meta"]["pagination"]["total"]=100
        self.assertIsNone(br.lookup("gleif",None,COMPANY))
        send.return_value["meta"]["pagination"]["total"]=1
        attrs["entity"]["legalName"]["name"]="Other Retail Limited"
        self.assertIsNone(br.lookup("gleif",None,COMPANY))
        send.reset_mock()
        self.assertIsNone(br.lookup("gleif",None,"Jane Doe"))
        send.assert_not_called()

    @patch("shopsleuth.business_registry.provider_json")
    def test_national_authoritative_response_no_ownership_inference(self,send):
        send.return_value={"company_number":UK,"company_name":COMPANY,"type":"ltd","company_status":"active",
                           "registered_office_address":{"address_line_1":"PRIVATE ADDRESS"}}
        result=br.lookup("companies_house",UK,COMPANY,UKKEY)
        self.assertEqual(result["signals"],["registry_record_found"])
        self.assertNotIn("PRIVATE ADDRESS",str(result))
        self.assertTrue(send.call_args.kwargs["headers"]["Authorization"].startswith("Basic "))
        self.assertNotIn(UKKEY,str(result))
        send.return_value["company_name"]="Other Retail Limited"
        self.assertEqual(br.lookup("companies_house",UK,COMPANY,UKKEY)["signals"],[])
        send.return_value={"Abn":br.FIXTURES["abn"],"EntityName":COMPANY,"AbnStatus":"Active","EntityTypeCode":"PRV","Message":"","AddressPostcode":"PRIVATE ADDRESS"}
        result=br.lookup("abn",br.FIXTURES["abn"],None,GUID)
        self.assertEqual(result["signals"],["registry_record_found"])
        self.assertNotIn(GUID,str(result))
        self.assertNotIn("PRIVATE ADDRESS",str(result))
        self.assertEqual(send.call_args.kwargs["jsonp_callback"],"callback")
        send.return_value["EntityTypeCode"]="IND"
        send.return_value["EntityName"]="PRIVATE PERSON"
        self.assertNotIn("PRIVATE PERSON",str(br.lookup("abn",br.FIXTURES["abn"],None,GUID)))
        send.return_value={"results":[{"siren":br.FIXTURES["siren"],"nom_raison_sociale":COMPANY,
                           "etat_administratif":"A","nature_juridique":"5510","statut_diffusion":"O","dirigeants":["PRIVATE NAME"]}],"total_results":1}
        result=br.lookup("siren",br.FIXTURES["siren"],None)
        self.assertEqual(result["signals"],["registry_record_found"])
        self.assertNotIn("PRIVATE NAME",str(result))
        send.return_value["results"][0]["statut_diffusion"]="P"
        self.assertEqual(br.lookup("siren",br.FIXTURES["siren"],None)["signals"],[])

    @patch("shopsleuth.business_registry.provider_json")
    def test_conflicting_claims_and_cap_fail_closed(self,send):
        claims={"ids":{"companies_house":[UK,"12345678"]},"names":[]}
        rows=[{"_registry_claims":claims}]
        results,gaps=br.collect(rows,{"COMPANIES_HOUSE_API_KEY":UKKEY},Mock(return_value=True))
        self.assertEqual(results,[])
        self.assertIn("conflicting",gaps[0])
        self.assertNotIn("_registry_claims",rows[0])
        self.assertEqual(br.collect([{"_registry_claims":{"ids":{"gleif":[LEI]},"names":[]}}],{"gleif":True},Mock(return_value=False))[0],[])
        send.assert_not_called()

    @patch("shopsleuth.business_registry.provider_json")
    def test_real_report_uses_registration_independent_of_shopping_region(self,send):
        send.return_value={"company_number":UK,"company_name":COMPANY,"company_status":"active","type":"ltd"}
        html=b'<script type="application/ld+json">{"@type":"Corporation","url":"https://example.com/","legalName":"Example Retail Limited","identifier":{"@type":"PropertyValue","propertyID":"Companies House","value":"00000006"}}</script>'
        url="https://example.com/"
        with patch.object(investigate,"fetch",return_value=(url,html)),patch.object(investigate.research,"collect",return_value=([],[],[],[],[])):
            report=investigate.investigate(url,(),settings={"COMPANIES_HOUSE_API_KEY":UKKEY},region="NZ")
        send.assert_called_once()
        self.assertTrue(report["shopping"]["merchant"]["registration"]["evidence_ids"])
        self.assertFalse(report["shopping"]["merchant"]["coverage"]["registry_verified"])
        self.assertIsNone(report["shopping"]["website"]["score"])
        self.assertNotIn("_registry_claims",str(report))
        self.assertNotIn(UKKEY,str(report))
        self.assertNotIn(investigate.SCOPE,report["limitations"])

    def test_configuration_cap_test_and_worker_snapshot(self):
        with TemporaryDirectory() as temp,patch.dict(os.environ,{},clear=True):
            path=str(Path(temp)/"db.sqlite")
            key=Fernet.generate_key().decode()
            db.initialise(path)
            settings.save_settings(path,key,{"revision":0,"providers":{
                "gleif":{"enabled":True,"request_limit":1},"siren":{"enabled":True},
                "companies_house":{"enabled":True,"secret":UKKEY},"abn":{"enabled":True,"secret":GUID}}})
            _,active=settings.worker_settings(path,key)
            self.assertTrue(active["gleif"] and active["siren"])
            self.assertEqual(active["COMPANIES_HOUSE_API_KEY"],UKKEY)
            self.assertEqual(active["ABN_LOOKUP_GUID"],GUID)
            self.assertNotIn(UKKEY,str(settings.read_settings(path,key)))
            with patch.object(br,"_request",return_value={}):
                self.assertIn("connected",provider_probe.probe(path,key,"gleif"))
                with self.assertRaises(provider_probe.ProbeUnavailable):
                    provider_probe.probe(path,key,"gleif")

    def test_jsonp_is_parsed_never_evaluated(self):
        class Response:
            status_code=200
            headers={}
            def __init__(self,content):
                self.raw=Mock()
                self.raw.read1.side_effect=[content,b""]
            def __enter__(self): return self
            def __exit__(self,*a): return False
        with patch("shopsleuth.sources.requests.Session") as factory:
            http=factory.return_value.__enter__.return_value
            http.request.return_value=Response(b'callback({"Abn":"test"});')
            self.assertEqual(sources.provider_json(br.AU_API,jsonp_callback="callback"),{"Abn":"test"})
            for content in (b'evil({"Abn":"test"})',b'callback({});evil()',b'callback(alert(1))'):
                http.request.return_value=Response(content)
                with self.assertRaises(ValueError):
                    sources.provider_json(br.AU_API,jsonp_callback="callback")

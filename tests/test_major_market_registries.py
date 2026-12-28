from unittest import TestCase
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup
from shopsleuth import business_registry as br

USCC = "91650104666666175T"
CN_NAME = "示例商贸有限公司"
LEI = "836800IYJNMVJUWIO933"

def china_row(code=USCC, jurisdiction="CN"):
    return {"data":[{"id":LEI,"attributes":{"lei":LEI,"entity":{
        "legalName":{"name":CN_NAME},"registeredAs":code,"jurisdiction":jurisdiction,
        "registeredAt":{"id":"RA000092"},"category":"GENERAL","status":"ACTIVE"},
        "registration":{"status":"ISSUED","corroborationLevel":"FULLY_CORROBORATED"}}}],
        "meta":{"pagination":{"total":1}}}

class MajorMarkets(TestCase):
    def test_china_checksum_and_public_claims(self):
        self.assertTrue(br.valid_id("uscc",USCC))
        self.assertFalse(br.valid_id("uscc",USCC[:-1]+"0"))
        self.assertFalse(br.valid_id("uscc","92350100M000100Y43"))
        soup = BeautifulSoup(f'<footer>统一社会信用代码：{USCC}</footer><p>{USCC}</p>', "html.parser")
        self.assertEqual(br.claims(soup,"https://example.cn/item")["ids"],{"uscc":[USCC]})
        soup = BeautifulSoup(f'<footer hidden>USCC: {USCC}</footer>',"html.parser")
        self.assertEqual(br.claims(soup,"https://example.cn/item")["ids"],{})

    @patch("shopsleuth.business_registry.provider_json")
    def test_china_exact_correlated_registration(self,send):
        send.return_value=china_row()
        evidence=[{"_registry_claims":{"ids":{"uscc":[USCC]},"names":[CN_NAME]}}]
        reserve=Mock(return_value=True)
        rows,gaps=br.collect(evidence,{"gleif":True},reserve)
        self.assertEqual(rows[0]["signals"],["registry_record_found"])
        self.assertIn(USCC,str(rows[0]))
        self.assertIn("does not establish",str(rows[0]))
        self.assertEqual(send.call_args.kwargs["params"]["filter[entity.registeredAs]"],USCC)
        reserve.assert_called_once_with("gleif")
        self.assertNotIn("_registry_claims",evidence[0])
        for record in (china_row(code="wrong"),china_row(jurisdiction="HK")):
            send.return_value=record
            rows,gaps=br.collect([{"_registry_claims":{"ids":{"uscc":[USCC]},"names":[CN_NAME]}}],{"gleif":True},reserve)
            self.assertFalse(any(r["signals"] for r in rows))
            self.assertTrue(any("gsxt.gov.cn" in r["url"] for r in rows))

    @patch("shopsleuth.business_registry.provider_json")
    def test_state_lookup_strict_id_and_no_personal_fields(self,send):
        send.return_value=[{"dos_id":"4424185","current_entity_name":"Example Shop Inc.",
          "entity_type":"DOMESTIC BUSINESS CORPORATION","chairman_name":"PRIVATE PERSON"}]
        row=br.lookup("us_ny","4424185","Example Shop Inc.")
        self.assertEqual(row["signals"],["registry_record_found"])
        self.assertNotIn("PRIVATE PERSON",str(row))
        self.assertNotIn("chairman",str(send.call_args.kwargs["params"]))
        self.assertIn("active corporations dataset",str(row))
        send.return_value *= 2
        self.assertIsNone(br.lookup("us_ny","4424185","Example Shop Inc."))
        send.return_value=[{"entityid":"19931114689","entityname":"Example Shop LLC","entitytype":"DLLC","entitystatus":"Delinquent"}]
        row=br.lookup("us_co","19931114689","Example Shop LLC")
        self.assertIn("delinquent",str(row))
        self.assertIn("registry_registration_concern",row["signals"])
        self.assertEqual(br.lookup("us_co","19931114689","Different Shop LLC")["signals"],[])

    @patch("shopsleuth.business_registry.provider_json")
    def test_state_name_lookup_only_from_own_published_state(self,send):
        soup=BeautifulSoup('''<script type="application/ld+json">{"@type":"Organization","url":"https://example.com/","legalName":"Example Shop LLC","address":{"addressCountry":"US","addressRegion":"CO"}}</script>''',"html.parser")
        claims=br.claims(soup,"https://example.com/")
        send.return_value=[{"entityid":"19931114689","entityname":"EXAMPLE SHOP LLC","entitytype":"DLLC","entitystatus":"Good Standing"}]
        rows,gaps=br.collect([{"_registry_claims":claims}],{"us_co":True,"us_ny":True},Mock(return_value=True))
        self.assertEqual(len(rows),1)
        self.assertIn("Colorado",rows[0]["source"])
        self.assertIn("EXAMPLE SHOP LLC",str(send.call_args.kwargs["params"]).upper())
        send.reset_mock()
        br.collect([{"_registry_claims":{"ids":{},"names":["Example Shop LLC"]}}],{"us_co":True},Mock(return_value=True))
        send.assert_not_called()

    @patch("shopsleuth.business_registry.provider_json")
    def test_texas_only_corporate_sos_or_coa_files(self,send):
        send.return_value=[{"secretary_of_state_sos_or_coa_file_number":"0806762076",
            "taxpayer_name":"Example Shop LLC","taxpayer_organizational_type":"CL",
            "record_type_code":"U","right_to_transact_business_code":"A","taxpayer_number":"PRIVATE TAX ID"}]
        row=br.lookup("us_tx","0806762076","Example Shop LLC")
        self.assertIn("active right to transact business",str(row))
        self.assertNotIn("PRIVATE TAX ID",str(row))
        self.assertNotIn("taxpayer_number",str(send.call_args.kwargs["params"]))
        send.return_value[0]["taxpayer_organizational_type"]="IS"
        self.assertEqual(br.lookup("us_tx","0806762076","Example Shop LLC")["signals"],[])
        send.return_value[0]["taxpayer_organizational_type"]="CL"
        send.return_value[0]["record_type_code"]="X"
        self.assertEqual(br.lookup("us_tx","0806762076","Example Shop LLC")["signals"],[])

    @patch("shopsleuth.business_registry.provider_json")
    def test_chinese_translations_are_not_invented(self,send):
        send.return_value=china_row()
        row=br.lookup("gleif",None,"Example Shop Limited",china_code=USCC)
        self.assertEqual(row["signals"],[])
        self.assertIn("Translations may differ",str(row))
        send.return_value["data"][0]["attributes"]["entity"]["transliteratedOtherNames"]=[{"name":"Example Shop Limited"}]
        self.assertEqual(br.lookup("gleif",None,"Example Shop Limited",china_code=USCC)["signals"],["registry_record_found"])

    def test_caps_and_env_ownership(self):
        import os
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from cryptography.fernet import Fernet
        from shopsleuth import db, settings, provider_probe
        with TemporaryDirectory() as temp,patch.dict(os.environ,{},clear=True):
            path=str(Path(temp)/"db.sqlite")
            key=Fernet.generate_key().decode()
            db.initialise(path)
            settings.save_settings(path,key,{"revision":0,"providers":{"us_ny":{"enabled":True,"request_limit":1},"us_co":{"enabled":True},"us_tx":{"enabled":True}}})
            _,active=settings.worker_settings(path,key)
            self.assertTrue(all(active[n] for n in ("us_ny","us_co","us_tx")))
            with patch.object(br,"_request",return_value={"dos_id":"4424185","current_entity_name":"Example Shop Inc.","entity_type":"DOMESTIC BUSINESS CORPORATION"}):
                self.assertIn("connected",provider_probe.probe(path,key,"us_ny"))
                with self.assertRaises(provider_probe.ProbeUnavailable):
                    provider_probe.probe(path,key,"us_ny")
            with patch.dict(os.environ,{"SHOPSLEUTH_US_TX_ENABLED":"0","SHOPSLEUTH_US_TX_REQUEST_LIMIT":"0"}):
                _,active=settings.worker_settings(path,key)
                self.assertNotIn("us_tx",active)
                self.assertFalse(settings.reserve_security(path,key,"us_tx"))

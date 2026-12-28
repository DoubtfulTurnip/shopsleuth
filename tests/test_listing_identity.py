"""Automatic product attribution regressions using synthetic public HTML."""
import json
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup

from shopsleuth import investigate, research, regions, listing_identity
from shopsleuth.fetch import FetchFailure

URL="https://shop.example/products/desk-lamp"
PRODUCT={"@type":"Product","name":"Example Desk Lamp","brand":{"name":"Example"},
         "mpn":"LMP-100","sku":"SHOP-001","gtin13":"4006381333931",
         "offers":{"@type":"Offer","price":"49.99","priceCurrency":"NZD",
                   "availability":"https://schema.org/InStock","itemCondition":"https://schema.org/NewCondition"}}

def markup(record,extra=""):
    return ("<html lang='en-NZ'><title>Example Desk Lamp</title><script type='application/ld+json'>"+
            json.dumps(record)+"</script>"+extra+"</html>").encode()

def extract(record,url=URL,extra=""):
    return research.product(BeautifulSoup(markup(record,extra),"html.parser"),url)

class ListingIdentityTests(unittest.TestCase):
    def test_graph_main_entity_and_linked_offer(self):
        p=dict(PRODUCT,url=URL,**{"@id":"#lamp","offers":{"@id":"#offer"}})
        graph={"@graph":[{"@type":"WebPage","url":URL,"mainEntity":{"@id":"#lamp"}},
                          p,dict(PRODUCT["offers"],**{"@id":"#offer"}),
                          dict(PRODUCT,name="Other kettle",url="https://shop.example/products/kettle")]}
        found=extract(graph)
        self.assertEqual((found["name"],found["sku"],found["mpn"],found["gtin"],found["price"],found["stock"]),
                         ("Example Desk Lamp","SHOP-001","LMP-100","4006381333931","49.99","InStock"))
        self.assertEqual(found["identity_basis"],"structured product")

    def test_product_group_requires_exact_selected_variant(self):
        blue=dict(PRODUCT,name="Blue Desk Lamp",url=URL+"?variant=blue",color="Blue",mpn="LMP-100B",**{"@id":"#blue"})
        red=dict(PRODUCT,name="Red Desk Lamp",url=URL+"?variant=red",color="Red",mpn="LMP-100R",**{"@id":"#red"})
        group={"@type":"ProductGroup","name":"Example Desk Lamp","brand":{"name":"Example"},"hasVariant":[{"@id":"#blue"},{"@id":"#red"}]}
        graph={"@graph":[group,blue,red]}
        found=extract(graph,URL+"?variant=red&utm_source=fixture")
        self.assertEqual(found["name"],"Red Desk Lamp")
        self.assertEqual(found["variants"],{"color":"Red"})
        self.assertEqual(found["mpn"],"LMP-100R")
        self.assertIsNone(extract(graph,URL))
        self.assertIsNone(extract(graph,URL+"?variant=green"))
        self.assertIsNone(extract(graph,URL+"?variant=red&token=hidden"))
        self.assertFalse(listing_identity.same_listing(URL+"?variant=red",URL+"?variant=blue"))
        self.assertTrue(listing_identity.same_listing(URL+"?variant=red&utm_source=fixture",URL+"?variant=red"))

    def test_https_upgrade_is_identity_only_and_never_widens_matching(self):
        original=URL.replace("https://","http://",1)
        self.assertFalse(listing_identity.same_listing(original,URL))
        self.assertTrue(listing_identity.same_listing(original,URL,allow_https_upgrade=True))
        self.assertTrue(listing_identity.same_listing(original+"?variant=red&utm_source=fixture",URL+"?variant=red",allow_https_upgrade=True))
        for first,second in ((URL,original),(original,URL+"/other"),(original,URL.replace("shop.example","other.example")),
                             (original+"?variant=red",URL+"?variant=blue"),(original+"?variant=red",URL)):
            self.assertFalse(listing_identity.same_listing(first,second,allow_https_upgrade=True))
        with patch.object(investigate,"fetch",return_value=(URL,markup(dict(PRODUCT,url=URL)))), \
             patch.object(investigate,"ordinary_product",return_value=True) as classifier:
            captured=[]
            classified=[]
            rows=investigate.site(original,(),product_capture=lambda p,o:captured.append((p,o)),classify=classified.append)
        self.assertEqual(captured[0][0]["name"],PRODUCT["name"])
        self.assertEqual(research.product_queries(captured[0][0]),[])
        self.assertFalse(captured[0][1])
        self.assertEqual(classified,[])
        classifier.assert_not_called()
        self.assertIn("Retailer-supplied product information"," ".join(rows[0]["facts"]))

    def test_unrelated_or_ambiguous_products_veto_label_and_metadata(self):
        self.assertIsNone(extract(dict(PRODUCT,url="https://shop.example/products/other")))
        self.assertIsNone(extract({"@graph":[PRODUCT,dict(PRODUCT,name="Other product")]}))
        self.assertIsNone(extract({"@type":"ItemList","itemListElement":[PRODUCT]}, "https://shop.example/collection/lamps"))
        self.assertIsNone(extract(PRODUCT, "https://shop.example/"))
        self.assertIsNone(extract({"@graph":[dict(PRODUCT,url="https://shop.example/products/other")]},extra='<meta property="og:type" content="product"><meta property="og:title" content="Desk Lamp">'))

    def test_explicit_microdata_and_addressed_state(self):
        page=f'''<div itemscope itemtype="https://schema.org/Product">
        <meta itemprop="name" content="Example Desk Lamp"><meta itemprop="sku" content="SHOP-001">
        <link itemprop="url" href="{URL}"><div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
        <meta itemprop="price" content="49.99"><meta itemprop="priceCurrency" content="NZD"></div></div>'''
        found=research.product(BeautifulSoup(page,"html.parser"),URL)
        self.assertEqual((found["sku"],found["price"],found["identity_basis"]),("SHOP-001","49.99","product microdata"))
        state={"props":{"pageProps":{"product":dict(PRODUCT,url=URL)}}}
        found=research.product(BeautifulSoup('<script id="__NEXT_DATA__" type="application/json">'+json.dumps(state)+'</script>',"html.parser"),URL)
        self.assertEqual(found["identity_basis"],"addressed product data")
        self.assertEqual(found["sku"],"SHOP-001")
        state["props"]["pageProps"]["product"]["url"]=URL+"/other"
        self.assertIsNone(research.product(BeautifulSoup('<script id="__NEXT_DATA__" type="application/json">'+json.dumps(state)+'</script>',"html.parser"),URL))

    def test_og_is_local_attributed_but_not_product_group_guess(self):
        og='<meta property="og:type" content="product"><meta property="og:title" content="Example Desk Lamp"><meta property="product:price:amount" content="49.99"><meta property="product:price:currency" content="NZD">'
        p=research.product(BeautifulSoup(og,"html.parser"),URL)
        self.assertEqual((p["name"],p["price"],p["identity_basis"]),("Example Desk Lamp","49.99","product page metadata"))
        self.assertIsNone(research.product(BeautifulSoup(og,"html.parser"),URL+"?variant=red"))

    def test_generic_recommendation_cannot_prevent_permitted_renderer(self):
        captured=[]
        settings={"fetch_tools":{"firecrawl":{}}}
        wrong=dict(PRODUCT,name="Other product",url=URL+"/other")
        with patch.object(investigate,"fetch",return_value=(URL,markup(wrong))), \
             patch.object(investigate.renderers,"render",return_value=markup(dict(PRODUCT,url=URL))) as render:
            rows=investigate.site(URL,(),settings=settings,product_capture=lambda p,o:captured.append((p,o)))
        render.assert_called_once()
        self.assertEqual(captured[0][0]["name"],"Example Desk Lamp")
        self.assertFalse(captured[0][1])
        self.assertIn("via Firecrawl",rows[0]["source"])
        self.assertNotIn("Other product",str(rows))

    def test_refused_page_never_uses_renderer_and_no_data_never_invents(self):
        with patch.object(investigate,"fetch",side_effect=FetchFailure("HTTP 403")), \
             patch.object(investigate.renderers,"render") as render:
            with self.assertRaises(FetchFailure):
                investigate.site(URL,(),settings={"fetch_tools":{"firecrawl":{}}})
        render.assert_not_called()
        with patch.object(investigate,"fetch",return_value=(URL,b"<title>Example</title>")):
            report=investigate.investigate(URL,(),settings={})
        self.assertFalse(report["shopping"]["coverage"]["product_identified"])
        self.assertIsNone(report["shopping"]["product"]["listing"])


    def test_nested_product_routes_require_exact_attribution(self):
        for path in ("/collections/lighting/products/desk-lamp","/shop/desk-lamp"):
            url="https://shop.example"+path
            self.assertEqual(extract(dict(PRODUCT,url=url),url)["name"],PRODUCT["name"])
            self.assertIsNone(extract(PRODUCT,url))
            self.assertIsNone(extract(dict(PRODUCT,url=URL),url))
        category="https://shop.example/collections/lighting"
        self.assertIsNone(extract(dict(PRODUCT,url=category),category))
        url="https://shop.example/collections/lighting/products/desk-lamp"
        self.assertIsNone(extract({"@graph":[{"@type":"CollectionPage"},dict(PRODUCT,url=url)]},url))

    def test_microdata_offer_url_must_match_selected_variant(self):
        url=URL+"?variant=red"
        for offer_url,has_price in ((url,True),(URL+"?variant=blue",False)):
            page=f'''<div itemscope itemtype="https://schema.org/Product">
            <meta itemprop="name" content="Red Desk Lamp"><link itemprop="url" href="{url}">
            <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
            <link itemprop="url" href="{offer_url}"><meta itemprop="price" content="49.99">
            <meta itemprop="priceCurrency" content="NZD">
            <link itemprop="availability" href="https://schema.org/InStock"></div></div>'''
            found=research.product(BeautifulSoup(page,"html.parser"),url)
            self.assertEqual(found["name"],"Red Desk Lamp")
            self.assertEqual("price" in found,has_price)
            self.assertEqual("stock" in found,has_price)

    def test_unicode_product_recognised_locally_without_outbound_search(self):
        for name in ("Café Desk Lamp","Sony WH‑1000XM5 Headphones"):
            captured=[]
            with patch.object(investigate,"fetch",return_value=(URL,markup(dict(PRODUCT,name=name,url=URL)))), \
                 patch.object(investigate.renderers,"render") as render, \
                 patch.object(investigate,"ordinary_product",return_value=True) as classifier:
                rows=investigate.site(URL,(),settings={"fetch_tools":{"firecrawl":{}}},
                                     product_capture=lambda p,o:captured.append((p,o)))
            render.assert_not_called()
            classifier.assert_not_called()
            self.assertEqual(captured[0][0]["name"],name)
            self.assertFalse(captured[0][1])
            self.assertEqual(research.product_queries(captured[0][0]),[])
            self.assertIn(name," ".join(rows[0]["facts"]))
        self.assertIsNone(extract(dict(PRODUCT,name="Café private account",url=URL)))

    def test_market_locale_and_conflict_are_estimates_and_private_query_no_search(self):
        p=extract(PRODUCT)
        self.assertEqual(regions.resolve("AUTO",p,URL),("NZ","currency"))
        self.assertEqual(regions.resolve("AUTO",{"locale_country":"NZ"},URL),("NZ","locale"))
        self.assertEqual(regions.resolve("AUTO",{"locale_country":"AU","currency":"NZD"},URL),("WORLD","conflict"))
        self.assertEqual(regions.resolve("GB",p,URL),("GB","selected"))
        self.assertFalse(research.safe_public_url(URL+"?variant=red"))
        self.assertEqual(research.product_queries(extract(dict(PRODUCT,category="medical devices"))),[])


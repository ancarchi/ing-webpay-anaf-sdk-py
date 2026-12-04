"""Provider contracts exercised offline with synthetic inputs."""
import base64
import json
from datetime import datetime,timezone,timedelta
from urllib.parse import parse_qs
import unittest
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.anaf_client import AnafConfig,AnafAmbiguousError,AnafAuthorizationError,AnafExplicitError,create_anaf_client
from ing_anaf_sdk.validator import AnafValidationUnavailable,detect_fiscal_validation_standard,validate_anaf_xml
from ing_anaf_sdk.oauth import OAuthConfig,refresh_access_token


class Transport:
    def __init__(self,response):
        self.response=response
        self.calls=[]
    async def request(self,**kwargs):
        self.calls.append(kwargs)
        return self.response


def reply(data,status=200):
    return HttpResponse(status,json.dumps(data).encode())


class AnafTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload(self):
        t=Transport(HttpResponse(200,b'<header ExecutionStatus="0" index_incarcare="42"/>'))
        c=create_anaf_client(AnafConfig("synthetic-token","12"),t)
        self.assertEqual(await c.upload("<Invoice/>","UBL",False),{"uploadIndex":"42"})
        self.assertTrue(t.calls[-1]["url"].endswith("/upload?standard=UBL&cif=12"))
        self.assertEqual(await c.upload("<CreditNote/>","CN",True),{"uploadIndex":"42"})
        self.assertTrue(t.calls[-1]["url"].endswith("/uploadb2c?standard=CN&cif=12"))
        for xml,standard in (("<Invoice/>","CN"),("<CreditNote/>","UBL"),("<Other/>","UBL"),("<!DOCTYPE Invoice><Invoice/>","UBL")):
            with self.assertRaises(AnafExplicitError):
                await c.upload(xml,standard,False)
        self.assertEqual(len(t.calls),2)
        for response in (HttpResponse(200,b'<header ExecutionStatus="0"/>'),HttpResponse(200,b"\xff"),
                         HttpResponse(429,b"{}"),HttpResponse(500,b"{}"),HttpResponse(302,b"",True),HttpResponse(200,b" "*65537)):
            t.response=response
            with self.assertRaises(AnafAmbiguousError):
                await c.upload("<Invoice/>","UBL",False)
        t.response=HttpResponse(401,b"{}")
        with self.assertRaises(AnafAuthorizationError):
            await c.upload("<Invoice/>","UBL",False)

    async def test_read_operations(self):
        t=Transport(HttpResponse(200,b'<header stare="ok" id_descarcare="55"/>'))
        c=create_anaf_client(AnafConfig("token","12"),t)
        self.assertEqual(await c.status("42"),{"status":"ok","downloadId":"55"})
        t.response=reply({"mesaje":[{"id":"55","tip":"FACTURA","id_solicitare":"42","data_creare":"20261125"}]})
        self.assertEqual((await c.list_messages(60))[0]["requestId"],"42")
        t.response=reply({"eroare":"Nu există mesaje"})
        self.assertEqual(await c.list_messages(1),[])
        for data in ({"mesaje":[],"eroare":"contradiction"},{"mesaje":[{"id":"../x","tip":"FACTURA"}]},{"mesaje":{}},{}):
            t.response=reply(data)
            with self.assertRaises(AnafAmbiguousError):
                await c.list_messages(1)
        t.response=HttpResponse(200,b"synthetic-archive")
        self.assertEqual(await c.download("55"),b"synthetic-archive")
        for invalid in ("../55","", "１"):
            with self.assertRaises(AnafExplicitError):
                await c.download(invalid)
        with self.assertRaises(AnafExplicitError):
            await c.list_messages(61)

    async def test_validation(self):
        t=Transport(reply({"stare":"nok","Messages":[{"message":"codEroare=BR-01; invalid"},{"message":"codEroare=BR-01"}]}))
        result=await validate_anaf_xml("<CreditNote/>",t)
        self.assertFalse(result["valid"])
        self.assertEqual(result["ruleCodes"],["BR-01"])
        self.assertTrue(t.calls[-1]["url"].endswith("/FCN"))
        self.assertEqual(detect_fiscal_validation_standard("<ubl:Invoice/>"),"FACT1")
        for data in ({},{"stare":"ok","Messages":{}},{"stare":"ok","Messages":[{"message":1}]}):
            t.response=reply(data)
            with self.assertRaises(AnafValidationUnavailable):
                await validate_anaf_xml("<Invoice/>",t)

    async def test_oauth(self):
        now=datetime(2026,11,25,tzinfo=timezone.utc)
        t=Transport(reply({"access_token":"synthetic-access","refresh_token":"synthetic-refresh","expires_in":"60"}))
        config=OAuthConfig("synthetic-client","synthetic-secret")
        token=await refresh_access_token(config,"old",t,lambda:now)
        self.assertEqual(token.refresh,"synthetic-refresh")
        self.assertEqual(token.expires_at,now+timedelta(seconds=60))
        self.assertEqual(parse_qs(t.calls[-1]["body"].decode())["grant_type"],["refresh_token"])
        self.assertNotIn("synthetic-access",repr(token))
        payload=base64.urlsafe_b64encode(json.dumps({"exp":int(now.timestamp())+60}).encode()).decode().rstrip("=")
        t.response=reply({"access_token":f"x.{payload}.x"})
        self.assertEqual((await refresh_access_token(config,"old",t,lambda:now)).refresh,"old")
        for data in ({"access_token":"bad token","expires_in":60},{"access_token":"a","expires_in":0},{"access_token":"a","expires_in":True},{"access_token":"a","expires_in":60,"error":None},{"access_token":"a","expires_in":60,"refresh_token":""}):
            t.response=reply(data)
            with self.assertRaises(AnafAmbiguousError):
                await refresh_access_token(config,"old",t,lambda:now)
        t.response=reply({},400)
        with self.assertRaises(AnafAuthorizationError):
            await refresh_access_token(config,"old",t,lambda:now)


# Additional provider contract cases.
from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock,patch
from types import SimpleNamespace
import os
UPLOAD_OK=b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><header xmlns="mfp:anaf:dgti:spv:respUploadFisier:v1" dateResponse="202608251140" ExecutionStatus="0" index_incarcare="3828"/>'

class AnafCanonicalBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_production_route_and_exact_upload(self):
        for prod,env in ((False,"test"),(True,"prod")):
            t=Transport(HttpResponse(200,UPLOAD_OK));cfg=AnafConfig("token-de-test","12345674",prod);c=create_anaf_client(cfg,t)
            with self.assertRaises(FrozenInstanceError):cfg.production=not prod
            with patch.dict(os.environ,{"ANAF_TIMEOUT_MS":"125"}):
                for xml,standard,b2c in (("<Invoice/>","UBL",False),("<Invoice/>","UBL",True),("<CreditNote/>","CN",False)):
                    self.assertEqual(await c.upload(xml,standard,b2c),{"uploadIndex":"3828"})
                    req=t.calls[-1];route="uploadb2c" if b2c else "upload"
                    self.assertEqual(req["url"],f"https://webserviceapl.anaf.ro/{env}/FCTEL/rest/{route}?standard={standard}&cif=12345674")
                    self.assertEqual(req["method"],"POST");self.assertEqual(req["body"],xml.encode());self.assertEqual(req["headers"]["authorization"],"Bearer token-de-test");self.assertEqual(req["timeout_ms"],125)
    async def test_invalid_client_route_and_token(self):
        t=Transport(HttpResponse(200,UPLOAD_OK))
        for cfg in (AnafConfig("token","bad"),AnafConfig("token",123),AnafConfig("token","12345674",None)):
            with self.assertRaises(AnafExplicitError):create_anaf_client(cfg,t)
        for token in ("","bad token","a\nb"):
            with self.assertRaises(AnafAuthorizationError):await create_anaf_client(AnafConfig(token,"12345674"),t).status("123")
        c=create_anaf_client(AnafConfig("token","12345674"),t)
        for xml,standard,b2c in (("<Invoice/>","UBL","false"),("<Unknown/>","UBL",False),("<Invoice/>","CN",False),("<CreditNote/>","UBL",False),("<Invoice/>","INVALID",False),("<Invoice>"+"x"*(5*1024*1024)+"</Invoice>","UBL",False)):
            with self.assertRaises(AnafExplicitError):await c.upload(xml,standard,b2c)
        for id in (123,"not-an-index","../123",""):
            for method in (c.status,c.download):
                with self.assertRaises(AnafExplicitError):await method(id)
        for days in (0,61,1.5,True):
            with self.assertRaises(AnafExplicitError):await c.list_messages(days)
        self.assertEqual(t.calls,[])
    async def test_upload_uncertain_receipt_matrix(self):
        t=Transport(HttpResponse(200,UPLOAD_OK));c=create_anaf_client(AnafConfig("token","12345674"),t)
        for body in (b'<header ExecutionStatus="1" index_incarcare="42"/>',b'<header ExecutionStatus="0"/>',b'<header ExecutionStatus="0" index_incarcare="1" index_incarcare="2"/>',b'<!DOCTYPE header [<!ENTITY x "42">]><header ExecutionStatus="0" index_incarcare="&x;"/>',b'<wrapper><header ExecutionStatus="0" index_incarcare="42"/></wrapper>',b"x"*65537):
            t.response=HttpResponse(200,body)
            with self.assertRaises(AnafAmbiguousError):await c.upload("<Invoice/>","UBL",False)
        for code in (401,403,429,500,503):
            t.response=HttpResponse(code,b"{}")
            with self.assertRaises(AnafAuthorizationError if code in (401,403) else AnafAmbiguousError):await c.upload("<Invoice/>","UBL",False)
    async def test_status_structural_matrix(self):
        t=Transport(HttpResponse(200,b""));c=create_anaf_client(AnafConfig("token","12345674"),t)
        for xml,status in (('<header stare="ok" id_descarcare="42"/>',{"status":"ok","downloadId":"42"}),('<header stare="in prelucrare"/>',{"status":"in prelucrare"}),('<header stare="nok" id_descarcare="42"/>',{"status":"nok","downloadId":"42"})):
            t.response=HttpResponse(200,xml.encode());self.assertEqual(await c.status("3828"),status)
            self.assertTrue(t.calls[-1]["url"].endswith("/stareMesaj?id_incarcare=3828"))
        for xml in ('<html><header stare="ok" id_descarcare="42"/></html>',"""<header note=' stare="ok" id_descarcare="42" '/>""",'<header stare="ok" id_descarcare="42">','<header stare="ok" id_descarcare="42"/>junk','<header stare="ok" id_descarcare="42"><Errors/></header>','<header stare="ok" id_descarcare="42" bad="x" bad="y"/>','<header stare="ok" id_descarcare="not-a-number"/>'):
            t.response=HttpResponse(200,xml.encode())
            with self.assertRaises(AnafAmbiguousError):await c.status("3828")
    async def test_message_envelopes_and_exact_download(self):
        t=Transport(reply({}));c=create_anaf_client(AnafConfig("token","12345674"),t)
        for raw in ({"errorMessage":"Nu exista mesaje in ultimele 3 zile"},{"eroare":"Nu exista mesaje in intervalul selectat","titlu":"Lista Mesaje"},{"mesaje":[]}):
            t.response=reply(raw);self.assertEqual(await c.list_messages(3),[])
            self.assertTrue(t.calls[-1]["url"].endswith("/listaMesajeFactura?zile=3&cif=12345674"))
        for raw in ({},None,[],{"eroare":"Nu aveti drept de interogare pentru CIF"},{"errorMessage":"Token expirat"},{"mesaje":None},{"mesaje":[],"eroare":"Interogare refuzata"},{"mesaje":[None]},{"mesaje":[42]},{"mesaje":[{}]},{"mesaje":[{"id":"123","tip":""}]},{"mesaje":[{"id":"bad","tip":"invoice"}]}):
            t.response=reply(raw)
            with self.assertRaises(AnafAmbiguousError):await c.list_messages(1)
        t.response=reply({"mesaje":[{"id":"9217958","id_solicitare":"3828","tip":"FACTURA TRIMISA","data_creare":"202608251140","detalii":"synthetic"}]})
        self.assertEqual(await c.list_messages(1),[{"id":"9217958","requestId":"3828","messageType":"FACTURA TRIMISA","createdAt":"202608251140","details":"synthetic"}])
        data=b"PK\x03\x04\x00\xff";t.response=HttpResponse(200,data)
        self.assertEqual(await c.download("9217958"),data);self.assertTrue(t.calls[-1]["url"].endswith("/descarcare?id=9217958"))
    async def test_transport_failure_redaction_and_redirect(self):
        t=SimpleNamespace(request=AsyncMock(side_effect=ConnectionError("synthetic-sensitive-error-message")))
        c=create_anaf_client(AnafConfig("token","12345674"),t)
        for call in (lambda:c.status("3828"),lambda:c.list_messages(1),lambda:c.upload("<Invoice/>","UBL",False)):
            with self.assertRaises(AnafAmbiguousError) as e:await call()
            self.assertNotIn("synthetic-sensitive-error-message",str(e.exception))
        t.request.side_effect=None;t.request.return_value=HttpResponse(200,b'<header stare="ok"/>',True)
        with self.assertRaises(AnafAmbiguousError):await c.status("3828")
        t.request.return_value=HttpResponse(200,UPLOAD_OK.ljust(65536,b" "))
        self.assertEqual(await c.upload("<Invoice/>","UBL",False),{"uploadIndex":"3828"})
        t.request.return_value=HttpResponse(200,UPLOAD_OK.ljust(65537,b" "))
        with self.assertRaises(AnafAmbiguousError):await c.upload("<Invoice/>","UBL",False)


    async def test_anaf_client_snapshot_and_malformed_transport_envelope(self):
        cfg=AnafConfig("original-token","12345674")
        payload=b'<header ExecutionStatus="0" index_incarcare="123"/>'
        t=Transport(HttpResponse(200,payload))
        client=create_anaf_client(cfg,t)
        object.__setattr__(cfg,"production",True)
        object.__setattr__(cfg,"token","foreign-token")
        object.__setattr__(cfg,"cui","99999999")
        self.assertEqual(await client.upload("<Invoice/>","UBL",False),{"uploadIndex":"123"})
        self.assertEqual(t.calls[-1]["url"],"https://webserviceapl.anaf.ro/test/FCTEL/rest/upload?standard=UBL&cif=12345674")
        self.assertEqual(t.calls[-1]["headers"]["authorization"],"Bearer original-token")
        for raw in (SimpleNamespace(status=200,body=payload,redirected=False),HttpResponse(200.0,payload),HttpResponse(200,bytearray(payload)),HttpResponse(200,payload,0)):
            t.response=raw
            with self.assertRaises(AnafAmbiguousError):await client.upload("<Invoice/>","UBL",False)

    async def test_status_optional_download_identity(self):
        t=Transport(HttpResponse(200,b'<header stare="ok"/>'))
        client=create_anaf_client(AnafConfig("synthetic-token","12"),t)
        self.assertEqual(await client.status("42"),{"status":"ok"})
        t.response=HttpResponse(200,b'<header stare="ok" id_descarcare="55"/>')
        self.assertEqual(await client.status("42"),{"status":"ok","downloadId":"55"})
        t.response=HttpResponse(200,b'<header stare="ok" id_descarcare=""/>')
        with self.assertRaises(AnafAmbiguousError):
            await client.status("42")

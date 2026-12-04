"""Synthetic exact wire, size, deadline and status boundaries."""
import json
import unittest
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import patch
from ing_anaf_sdk import anaf_client as anaf
from ing_anaf_sdk.anaf_header import parse_anaf_header
from ing_anaf_sdk.anaf_timeout import anaf_timeout_ms
from ing_anaf_sdk.http_transport import HttpResponse
from test_anaf_client import Transport,UPLOAD_OK


class AnafMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_wire_headers_and_response_limits(self):
        token="synthetic-boundary-token"
        cfg=anaf.AnafConfig(token,"12345674")
        self.assertNotIn(token,repr(cfg))
        self.assertFalse(hasattr(cfg,"__dict__"))
        with self.assertRaises(FrozenInstanceError):
            cfg.token="changed"
        t=Transport(HttpResponse(200,UPLOAD_OK))
        c=anaf.create_anaf_client(cfg,t)
        self.assertEqual(await c.upload("<Invoice/>","UBL",False),{"uploadIndex":"3828"})
        self.assertEqual(t.calls[-1]["headers"],{"authorization":"Bearer "+token,"content-type":"application/xml"})
        self.assertEqual(t.calls[-1]["max_bytes"],65536)
        t.response=HttpResponse(200,b'<header stare="ok" id_descarcare="42"/>')
        self.assertEqual(await c.status("42"),{"status":"ok","downloadId":"42"})
        self.assertEqual(t.calls[-1]["max_bytes"],65536)
        self.assertEqual(t.calls[-1]["headers"],{"authorization":"Bearer "+token})
        self.assertIsNone(t.calls[-1]["body"])
        t.response=HttpResponse(200,b'{"mesaje":[]}')
        self.assertEqual(await c.list_messages(1),[])
        self.assertEqual(t.calls[-1]["max_bytes"],1048576)
        t.response=HttpResponse(200,b"archive")
        self.assertEqual(await c.download("42"),b"archive")
        self.assertEqual(t.calls[-1]["max_bytes"],10485760)
        self.assertEqual(t.calls[-1]["headers"],{"authorization":"Bearer "+token})

    async def test_http_status_exact_classification(self):
        t=Transport(HttpResponse(200,b""))
        c=anaf.create_anaf_client(anaf.AnafConfig("synthetic-token","12"),t)
        for status in (200,201,298,299):
            t.response=HttpResponse(status,b"archive")
            self.assertEqual(await c.download("1"),b"archive")
        for status in (199,400,402,428,430,499):
            t.response=HttpResponse(status,b"archive")
            with self.subTest(status=status),self.assertRaises(anaf.AnafExplicitError):
                await c.download("1")
        for status in (300,301,399):
            t.response=HttpResponse(status,b"archive")
            with self.subTest(status=status),self.assertRaisesRegex(anaf.AnafAmbiguousError,"did not complete"):
                await c.download("1")
        for status in (429,500,501,599):
            t.response=HttpResponse(status,b"archive")
            with self.subTest(status=status),self.assertRaisesRegex(anaf.AnafAmbiguousError,"ANAF unavailable"):
                await c.download("1")
        for status in (401,403):
            t.response=HttpResponse(status,b"archive")
            with self.assertRaises(anaf.AnafAuthorizationError):
                await c.download("1")

    async def test_exact_upload_byte_budget(self):
        t=Transport(HttpResponse(200,UPLOAD_OK))
        c=anaf.create_anaf_client(anaf.AnafConfig("synthetic-token","12"),t)
        prefix,suffix="<Invoice>","</Invoice>"
        n=5242880-len(prefix)-len(suffix)
        xml=prefix+"x"*n+suffix
        self.assertEqual(await c.upload(xml,"UBL",False),{"uploadIndex":"3828"})
        self.assertEqual(len(t.calls[-1]["body"]),5242880)
        with self.assertRaisesRegex(anaf.AnafExplicitError,"size limit"):
            await c.upload(prefix+"x"*(n+1)+suffix,"UBL",False)
        self.assertEqual(len(t.calls),1)
        # UTF-8 bytes, not character count, control admission.
        with self.assertRaisesRegex(anaf.AnafExplicitError,"size limit"):
            await c.upload(prefix+"é"*(n//2+1)+suffix,"UBL",False)
        self.assertEqual(len(t.calls),1)

    async def test_exact_deadline_units_without_wall_clock_race(self):
        t=Transport(HttpResponse(200,b"archive"))
        c=anaf.create_anaf_client(anaf.AnafConfig("synthetic-token","12"),t)
        deadlines=[]
        async def bounded(deadline,start):
            deadlines.append(deadline)
            return await start()
        clock=SimpleNamespace(get_running_loop=lambda:SimpleNamespace(time=lambda:100.0))
        with patch.object(anaf,"asyncio",clock),patch.object(anaf,"anaf_timeout_ms",return_value=1250),patch.object(anaf,"_await_before",bounded):
            self.assertEqual(await c.download("1"),b"archive")
        self.assertEqual(deadlines,[101.25])
        self.assertEqual(t.calls[0]["timeout_ms"],1250)


class AnafParserMutationBoundaries(unittest.TestCase):
    def test_exact_header_attributes_and_spaced_close(self):
        fields={f"a{i}":str(i) for i in range(64)}
        attrs=" ".join(f'{k}="{v}"' for k,v in fields.items())
        self.assertEqual(parse_anaf_header("<header "+attrs+"/>"),fields)
        self.assertIsNone(parse_anaf_header("<header "+attrs+' extra="x"/>'))
        self.assertEqual(parse_anaf_header('<header stare="ok"> \t\n </header>'),{"stare":"ok"})
        self.assertIsNone(parse_anaf_header('<header stare="ok">x</header>'))

    def test_timeout_exact_default(self):
        for raw in ("0","-1","bad","NaN","Infinity"):
            with patch.dict("os.environ",{"ANAF_TIMEOUT_MS":raw}):
                self.assertEqual(anaf_timeout_ms(),30000)
        with patch.dict("os.environ",{"ANAF_TIMEOUT_MS":"12.5"}):
            self.assertEqual(anaf_timeout_ms(),12.5)

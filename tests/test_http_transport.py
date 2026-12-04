"""Exercise the concrete httpx streaming adapter with synthetic in-memory streams only."""
import asyncio
import unittest
from unittest.mock import patch
import httpx
from ing_anaf_sdk.http_transport import BoundedHttpTransport,HttpResponse

class Stream(httpx.AsyncByteStream):
    def __init__(self,chunks,*,failure=None):
        self.chunks=chunks;self.failure=failure;self.reads=0;self.closed=0
    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads+=1
            yield chunk
        if self.failure is not None:raise self.failure
    async def aclose(self):self.closed+=1

class HttpTransportTests(unittest.IsolatedAsyncioTestCase):
    async def request(self,stream,headers=None,*,status=200,limit=8):
        calls=[];options=[]
        async def handler(request):
            calls.append(request)
            return httpx.Response(status,headers=headers,stream=stream)
        actual=httpx.AsyncClient
        def client(**kwargs):
            options.append(kwargs)
            return actual(transport=httpx.MockTransport(handler),**kwargs)
        self.calls=calls;self.options=options
        with patch("ing_anaf_sdk.http_transport.httpx.AsyncClient",side_effect=client):
            return await BoundedHttpTransport().request(method="POST",url="https://provider.example.test/status",headers={"Accept-Encoding":"gzip","Authorization":"Bearer synthetic"},body=b"fixture",timeout_ms=1000,max_bytes=limit)

    async def test_exact_limit_and_fixed_transport_options(self):
        stream=Stream([b"1234",b"5678"])
        self.assertEqual(await self.request(stream,{"content-length":"8"}),HttpResponse(200,b"12345678"))
        self.assertEqual(stream.closed,1)
        self.assertEqual(len(self.calls),1)
        req=self.calls[0]
        self.assertEqual(req.headers["accept-encoding"],"identity")
        self.assertEqual(req.headers["authorization"],"Bearer synthetic")
        self.assertEqual(req.content,b"fixture")
        self.assertFalse(self.options[0]["follow_redirects"])
        self.assertFalse(self.options[0]["trust_env"])

    async def test_invalid_declared_length_before_read(self):
        for length in ("9","bad","-1","01","8, 8","9"*13):
            stream=Stream([b"12345678"])
            with self.assertRaisesRegex(ValueError,"size limit"):
                await self.request(stream,{"content-length":length})
            self.assertEqual(stream.reads,0);self.assertEqual(stream.closed,1)

    async def test_stream_overflow_closes_before_next_chunk(self):
        stream=Stream([b"1234",b"56789",b"unread"])
        with self.assertRaisesRegex(ValueError,"size limit"):await self.request(stream)
        self.assertEqual(stream.reads,2);self.assertEqual(stream.closed,1)

    async def test_unexpected_encoding_and_length_mismatch(self):
        for encoding in ("gzip","br","deflate","identity, gzip"):
            stream=Stream([b"compressed"])
            with self.assertRaisesRegex(ValueError,"encoding"):await self.request(stream,{"content-encoding":encoding})
            self.assertEqual(stream.reads,0);self.assertEqual(stream.closed,1)
        for length in ("3","5"):
            stream=Stream([b"1234"])
            with self.assertRaisesRegex(ValueError,"length mismatch"):await self.request(stream,{"content-length":length})
            self.assertEqual(stream.closed,1)

    async def test_redirect_never_followed_or_read(self):
        stream=Stream([b"redirect"])
        self.assertEqual(await self.request(stream,{"location":"https://unrelated.example.test/"},status=302),HttpResponse(302,b"",True))
        self.assertEqual(len(self.calls),1);self.assertEqual(stream.reads,0);self.assertEqual(stream.closed,1)

    async def test_read_failure_closes(self):
        stream=Stream([b"1234"],failure=httpx.ReadError("synthetic"))
        with self.assertRaises(httpx.ReadError):await self.request(stream)
        self.assertEqual(stream.closed,1)

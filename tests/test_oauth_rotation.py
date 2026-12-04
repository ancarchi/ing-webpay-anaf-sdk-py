"""durable commit barrier and malformed ports."""
import json,unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
from ing_anaf_sdk.oauth_rotation import rotate_refresh_token,rotate_anaf_credentials,VerifiedRefreshRejection
from ing_anaf_sdk.oauth import OAuthConfig
from ing_anaf_sdk.http_transport import HttpResponse
FUTURE=datetime(2099,1,1,tzinfo=timezone.utc)
ROW={"version":1,"state":"current","ciphertext":b"sealed-old"}
GOOD={"accessToken":"new-access","refreshToken":"new-refresh","expiresAt":FUTURE}
BLOCK={"kind":"reauthorization_required"}
def fixture():
    return {"store":SimpleNamespace(current=AsyncMock(return_value=dict(ROW)),acquire=AsyncMock(return_value="acquired"),persist=AsyncMock(return_value=True),release_verified_failure=AsyncMock()),"sealer":SimpleNamespace(seal=Mock(return_value=b"sealed-new"),open=Mock(return_value="old-refresh")),"exchange":AsyncMock(return_value=dict(GOOD)),"holder":"worker-1"}
class RotationTests(unittest.IsolatedAsyncioTestCase):
    async def test_commit_barrier(self):
        f=fixture()
        self.assertEqual(await rotate_refresh_token(**f),{"kind":"rotated","accessToken":"new-access","expiresAt":FUTURE})
        f["sealer"].seal.assert_called_once_with("new-refresh",2)
        f["store"].persist.assert_awaited_once_with({"expectedVersion":1,"holder":"worker-1","ciphertext":b"sealed-new"})
    async def test_unknown_and_verified_rejection(self):
        f=fixture();f["exchange"].side_effect=TimeoutError()
        self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].release_verified_failure.assert_not_awaited()
        f=fixture();f["exchange"].side_effect=VerifiedRefreshRejection()
        self.assertEqual(await rotate_refresh_token(**f),{"kind":"verified_rejection"})
        f["store"].release_verified_failure.assert_awaited_once_with(1,"worker-1")
        f["store"].release_verified_failure.side_effect=ConnectionError()
        self.assertEqual(await rotate_refresh_token(**f),BLOCK)
    async def test_decryption_never_releases(self):
        f=fixture();f["sealer"].open.side_effect=VerifiedRefreshRejection()
        self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["exchange"].assert_not_awaited();f["store"].release_verified_failure.assert_not_awaited()
    async def test_invalid_store_rows(self):
        f=fixture()
        with self.assertRaises(ValueError): await rotate_refresh_token(**{**f,"holder":"bad holder"})
        rows=[None,{**ROW,"ciphertext":"plain"},{**ROW,"ciphertext":b""},{**ROW,"ciphertext":bytes(131073)},{**ROW,"state":"reauthorization_required"}]
        rows.extend({**ROW,"version":v} for v in (0,-1,float("nan"),9007199254740991))
        for row in rows:
            f["store"].current.return_value=row
            self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].acquire.assert_not_awaited();f["exchange"].assert_not_awaited()
    async def test_lease_and_decrypted_token(self):
        f=fixture()
        for lease,expected in (("busy",{"kind":"busy"}),("unknown",BLOCK)):
            f["store"].acquire.return_value=lease
            self.assertEqual(await rotate_refresh_token(**f),expected)
        f["store"].acquire.return_value="acquired";f["sealer"].open.return_value="bad token"
        self.assertEqual(await rotate_refresh_token(**f),BLOCK);f["exchange"].assert_not_awaited()
    async def test_invalid_exchange(self):
        f=fixture()
        for value in (None,{**GOOD,"refreshToken":""},{**GOOD,"accessToken":"a b"},{**GOOD,"expiresAt":"bad"},{**GOOD,"expiresAt":datetime(2000,1,1,tzinfo=timezone.utc)},{**GOOD,"expiresAt":datetime(2099,1,1)}):
            f["exchange"].return_value=value
            self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].persist.assert_not_awaited()
    async def test_ciphertext_and_cas(self):
        f=fixture()
        for value in ("plain",b"",bytes(131073)):
            f["sealer"].seal.return_value=value
            self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].persist.assert_not_awaited()
        f["sealer"].seal.return_value=b"sealed"
        for value in (False,"true"):
            f["store"].persist.return_value=value
            self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].persist.side_effect=ConnectionError()
        self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["store"].release_verified_failure.assert_not_awaited()
    async def test_real_sdk_refresh_composition(self):
        for status,expected in ((200,"rotated"),(503,"reauthorization_required")):
            f=fixture();del f["exchange"]
            t=SimpleNamespace(request=AsyncMock(return_value=HttpResponse(status,json.dumps({"access_token":"new-access","refresh_token":"new-refresh","expires_in":3600}).encode())))
            r=await rotate_anaf_credentials(config=OAuthConfig("synthetic","synthetic"),transport=t,**f)
            self.assertEqual(r["kind"],expected);t.request.assert_awaited_once()
            if status==200:
                f["sealer"].seal.assert_called_once_with("new-refresh",2);f["store"].persist.assert_awaited_once()
            else:
                f["store"].persist.assert_not_awaited();f["store"].release_verified_failure.assert_not_awaited()


    async def test_lease_and_commit_callbacks_cannot_replace_token_identity(self):
        f=fixture()
        current=dict(ROW);reply=dict(GOOD)
        f["store"].current.return_value=current;f["exchange"].return_value=reply
        async def acquire(*args):
            current["ciphertext"]=b"foreign";return "acquired"
        async def persist(*args):
            reply["accessToken"]="foreign-access";reply["refreshToken"]="foreign-refresh";return True
        f["store"].acquire.side_effect=acquire;f["store"].persist.side_effect=persist
        result=await rotate_refresh_token(**f)
        self.assertEqual(result,{"kind":"rotated","accessToken":"new-access","expiresAt":FUTURE})
        f["sealer"].open.assert_called_once_with(b"sealed-old",1)
        f["sealer"].seal.assert_called_once_with("new-refresh",2)

    async def test_nonliteral_lease_never_dispatches(self):
        class Hostile:
            def __eq__(self,other):raise AssertionError("nonliteral lease evaluated")
        f=fixture();f["store"].acquire.return_value=Hostile()
        self.assertEqual(await rotate_refresh_token(**f),BLOCK)
        f["exchange"].assert_not_awaited()

    async def test_rotation_snapshots_oauth_config_before_store_await(self):
        import base64
        f=fixture();del f["exchange"]
        config=OAuthConfig("synthetic-client","synthetic-secret")
        async def acquire(*args):
            object.__setattr__(config,"client_id","foreign-client")
            object.__setattr__(config,"client_secret","foreign-secret")
            return "acquired"
        f["store"].acquire.side_effect=acquire
        t=SimpleNamespace(request=AsyncMock(return_value=HttpResponse(200,json.dumps({"access_token":"new-access","refresh_token":"new-refresh","expires_in":3600}).encode())))
        result=await rotate_anaf_credentials(config=config,transport=t,**f)
        self.assertEqual(result["kind"],"rotated")
        auth=t.request.call_args.kwargs["headers"]["authorization"]
        self.assertEqual(base64.b64decode(auth.split(" ",1)[1]),b"synthetic-client:synthetic-secret")

    async def test_hostile_or_invalid_expiry_cannot_escape_rotation_barrier(self):
        from datetime import tzinfo
        class InvalidZone(tzinfo):
            def utcoffset(self,dt):
                raise ValueError("synthetic invalid zone")
        class Subclass(datetime):
            pass
        for expires in (datetime(2099,1,1,tzinfo=InvalidZone()),Subclass(2099,1,1,tzinfo=timezone.utc)):
            f=fixture()
            f["exchange"].return_value={**GOOD,"expiresAt":expires}
            self.assertEqual(await rotate_refresh_token(**f),BLOCK)
            f["store"].persist.assert_not_awaited()
            f["store"].release_verified_failure.assert_not_awaited()

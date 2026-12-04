"""tenant/version/AAD and CAS boundaries."""
import base64,json,unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from ing_anaf_sdk.issuer_credentials import IssuerCredentialCipherConfig,create_issuer_credential_cipher as create,save_issuer_credentials as save,read_issuer_credentials as read
SCOPE={"tenantId":"merchant:one","issuerCui":"12345674"}
TOKENS={"accessToken":"synthetic-access","refreshToken":"synthetic-refresh"}
KEY=bytes([5])*32
def cipher(): return create(IssuerCredentialCipherConfig("v1",{"v1":KEY,"v2":bytes([8])*32}))
def fixture():
    records={}
    def k(s): return (s["tenantId"],s["issuerCui"])
    async def load(s): return records.get(k(s))
    async def cas(i):
        key=k(i["scope"]);prior=records.get(key)
        if (prior["version"] if prior else None)!=i["expectedVersion"]: return False
        records[key]=dict(i["next"]);return True
    async def revoke(s,v):
        r=records.get(k(s))
        if not r or r["version"]!=v:return False
        records[k(s)]={**r,"state":"revoked"};return True
    return SimpleNamespace(read=AsyncMock(side_effect=load),compare_and_swap=AsyncMock(side_effect=cas),revoke=AsyncMock(side_effect=revoke)),cipher(),records
def authenticated(payload):
    iv=bytes([4])*12
    aad=json.dumps(["anaf:issuer-credentials:v1",SCOPE["tenantId"],SCOPE["issuerCui"],1],separators=(",",":")).encode()
    encrypted=AESGCM(KEY).encrypt(iv,json.dumps(payload,separators=(",",":")).encode(),aad)
    def b64(b):return base64.urlsafe_b64encode(b).decode().rstrip("=")
    return {**SCOPE,"version":1,"state":"active","keyId":"v1","encryptedTokens":".".join(map(b64,(iv,encrypted[-16:],encrypted[:-16])))}
class IssuerCredentialTests(unittest.IsolatedAsyncioTestCase):
    async def test_custody_cas_and_revocation(self):
        s,c,records=fixture()
        self.assertIsNone(await read(s,c,SCOPE))
        self.assertTrue(await save(s,c,SCOPE,TOKENS))
        row=next(iter(records.values()))
        self.assertNotIn(TOKENS["refreshToken"],json.dumps(row))
        self.assertEqual(await read(s,c,SCOPE),TOKENS)
        new={**TOKENS,"refreshToken":"refresh-new"}
        self.assertTrue(await save(s,c,SCOPE,new))
        self.assertEqual(next(iter(records.values()))["version"],2)
        self.assertEqual(await read(s,c,SCOPE),new)
        self.assertTrue(await s.revoke(SCOPE,2))
        self.assertIsNone(await read(s,c,SCOPE))
        with self.assertRaises(ValueError): await save(s,c,SCOPE,TOKENS)
    async def test_cross_scope_and_envelope(self):
        s,c,records=fixture();await save(s,c,SCOPE,TOKENS)
        row=next(iter(records.values()))
        for p in ({"keyId":"missing"},{"version":2},{"issuerCui":"12345682"},{"state":"revoked"},{"encryptedTokens":123},{"encryptedTokens":row["encryptedTokens"][:-5]+"xyz"},{"encryptedTokens":row["encryptedTokens"]+"="},{"encryptedTokens":"x"*44001},{"encryptedTokens":"a.b"},{"encryptedTokens":"AA.AA.AA"}):
            with self.assertRaisesRegex(ValueError,"authentication failed"): c.open({**row,**p},SCOPE)
        with self.assertRaisesRegex(ValueError,"authentication failed"): c.open(row,{**SCOPE,"tenantId":"merchant:two"})
        self.assertEqual(c.open(row,SCOPE),TOKENS)
    async def test_prior_fence(self):
        s,c,records=fixture();await save(s,c,SCOPE,TOKENS)
        row=next(iter(records.values()))
        s.compare_and_swap.reset_mock();s.read.side_effect=None
        with patch.object(c,"seal",wraps=c.seal) as seal,patch.object(c,"open",wraps=c.open) as open_:
            for p in ({"tenantId":"merchant:other"},{"issuerCui":"12345682"},{"state":"revoked"},{"version":9007199254740991},{"version":0},{"version":1.5}):
                s.read.return_value={**row,**p}
                with self.assertRaises(ValueError): await save(s,c,SCOPE,TOKENS)
            seal.assert_not_called();open_.assert_not_called();s.compare_and_swap.assert_not_awaited()
    async def test_literal_commit(self):
        s,c,_=fixture();s.compare_and_swap.side_effect=None;s.compare_and_swap.return_value="true"
        self.assertFalse(await save(s,c,SCOPE,TOKENS))
    def test_configuration_and_token_bounds(self):
        for config in (IssuerCredentialCipherConfig("bad id",{"v1":KEY}),IssuerCredentialCipherConfig("missing",{"v1":KEY}),IssuerCredentialCipherConfig("v1",{"v1":bytes(31)}),IssuerCredentialCipherConfig("v1",{"bad id":KEY,"v1":KEY})):
            with self.assertRaises(ValueError): create(config)
        c=cipher()
        for s in ({**SCOPE,"tenantId":"bad id"},{**SCOPE,"issuerCui":"invalid"}):
            with self.assertRaises(ValueError): c.seal(s,1,TOKENS)
        for version in (0,-1,1.5):
            with self.assertRaises(ValueError): c.seal(SCOPE,version,TOKENS)
        for p in ({"accessToken":""},{"refreshToken":"bad token"},{"accessToken":"x"*16001},{"refreshToken":"x"*16001}):
            with self.assertRaises(ValueError): c.seal(SCOPE,1,{**TOKENS,**p})
        with self.assertRaisesRegex(ValueError,"payload limit"): c.seal(SCOPE,1,{"accessToken":'"'*16000,"refreshToken":'"'*16000})
        pair={"accessToken":"x"*16000,"refreshToken":"y"*16000}
        self.assertEqual(c.open({**SCOPE,"version":1,"state":"active",**c.seal(SCOPE,1,pair)},SCOPE),pair)
    def test_authenticated_but_malformed_plaintext(self):
        c=cipher()
        for value in (None,[],123,"text",{}, {**TOKENS,"accessToken":""},{**TOKENS,"refreshToken":""},{**TOKENS,"accessToken":"x"*16001},{**TOKENS,"refreshToken":"x"*16001}):
            with self.assertRaisesRegex(ValueError,"Issuer credential authentication failed"): c.open(authenticated(value),SCOPE)
        self.assertEqual(c.open(authenticated(TOKENS),SCOPE),TOKENS)


    async def test_scope_and_token_snapshot_before_store_read(self):
        s,c,records=fixture()
        scope=dict(SCOPE);tokens=dict(TOKENS)
        async def mutate(i):
            i["tenantId"]="foreign-tenant"
            scope["issuerCui"]="87654329"
            tokens["refreshToken"]="foreign-token"
            return None
        s.read.side_effect=mutate
        self.assertTrue(await save(s,c,scope,tokens))
        row=records[(SCOPE["tenantId"],SCOPE["issuerCui"])]
        self.assertEqual(c.open(row,SCOPE),TOKENS)

    def test_authenticated_extra_token_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            cipher().open(authenticated({**TOKENS,"unexpected":"secret"}),SCOPE)

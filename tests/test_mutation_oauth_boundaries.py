"""Exact OAuth and cryptographic custody boundaries; no real provider requests."""
import base64
import hashlib
import hmac
import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ing_anaf_sdk.anaf_client import AnafAmbiguousError, AnafAuthorizationError
from ing_anaf_sdk.http_transport import HttpResponse
from ing_anaf_sdk.oauth import OAuthConfig, refresh_access_token, RefreshedToken
from ing_anaf_sdk.oauth_authorization import (
    AnafAuthorizationFlowError, create_anaf_authorization_request,
    exchange_anaf_authorization_code,
)
from ing_anaf_sdk.oauth_body import read_oauth_body, valid_oauth_token
from ing_anaf_sdk.oauth_rotation import rotate_refresh_token
from ing_anaf_sdk.issuer_credentials import (
    IssuerCredentialCipherConfig, create_issuer_credential_cipher, save_issuer_credentials,
)
from ing_anaf_sdk.secret_vault import _decode, _encode
from test_oauth_refresh import CONFIG, NOW, fake, jwt
from test_oauth_authorization import APP, GOOD as AUTH_GOOD, store as state_store, transport as auth_transport
from test_oauth_rotation import ROW, GOOD as ROTATION_GOOD, BLOCK, fixture as rotation_fixture
from test_issuer_credentials import SCOPE, TOKENS, KEY, fixture as issuer_fixture, cipher as issuer_cipher
from test_secret_vault import KEY1, FP, make as make_vault

MAX_SAFE = 9007199254740991


class OAuthBodyMutationBoundaries(unittest.TestCase):
    def test_exact_printable_token_limits(self):
        for token in ("!", "~", "x" * 32768):
            self.assertTrue(valid_oauth_token(token))
        for token in ("", " ", "\x7f", "é", "x" * 32769, b"token", None):
            self.assertFalse(valid_oauth_token(token))

    def test_exact_body_size_and_utf8(self):
        for body in (b"", b"x" * 65536, "é".encode() * 32768):
            self.assertEqual(read_oauth_body(body), body.decode("utf-8"))
        with self.assertRaises(ValueError):
            read_oauth_body(b"x" * 65537)
        with self.assertRaises(UnicodeError):
            read_oauth_body(b"\xff")


class RefreshMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_expiration_and_http_boundaries(self):
        for seconds, status in ((1, 200), (366 * 86400, 299), ("0000000001", 200)):
            t = fake({"access_token": "a", "expires_in": seconds}, status)
            result = await refresh_access_token(CONFIG, "r", t, lambda: NOW)
            self.assertEqual(result, RefreshedToken("a", "r", NOW + timedelta(seconds=int(seconds))))
        for status in (199, 300, 399, 402, 404):
            with self.assertRaises(AnafAmbiguousError):
                await refresh_access_token(CONFIG, "r", fake({"access_token": "a", "expires_in": 1}, status), lambda: NOW)
        for seconds in (0, 366 * 86400 + 1):
            with self.assertRaises(AnafAmbiguousError):
                await refresh_access_token(CONFIG, "r", fake({"access_token": "a", "expires_in": seconds}), lambda: NOW)
        for seconds in (1, 366 * 86400):
            token = jwt({"exp": NOW.timestamp() + seconds})
            result = await refresh_access_token(CONFIG, "r", fake({"access_token": token}), lambda: NOW)
            self.assertEqual(result.expires_at, NOW + timedelta(seconds=seconds))
        token = jwt({"exp": NOW.timestamp()})
        with self.assertRaises(AnafAmbiguousError):
            await refresh_access_token(CONFIG, "r", fake({"access_token": token}), lambda: NOW)

    async def test_exact_credentials_and_response_budget(self):
        config = OAuthConfig("c" * 256, "!" + "~" * 4095)
        refresh = "r" * 32768
        payload = json.dumps({"access_token": "a", "expires_in": 1}).encode().ljust(65536, b" ")
        t = fake({})
        t.request.return_value = HttpResponse(200, payload)
        self.assertEqual((await refresh_access_token(config, refresh, t, lambda: NOW)).refresh, refresh)
        req = t.request.call_args.kwargs
        self.assertEqual(req["max_bytes"], 65536)
        self.assertEqual(base64.b64decode(req["headers"]["authorization"].split(" ", 1)[1]), (config.client_id + ":" + config.client_secret).encode())
        self.assertEqual(parse_qs(req["body"].decode())["refresh_token"], [refresh])
        t.request.reset_mock()
        for bad_config, bad_refresh in ((replace(config, client_id="c" * 257), refresh),
                                        (replace(config, client_secret="s" * 4097), refresh),
                                        (config, refresh + "r")):
            with self.assertRaises(AnafAuthorizationError):
                await refresh_access_token(bad_config, bad_refresh, t, lambda: NOW)
        t.request.assert_not_awaited()


class AuthorizationMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_state_entropy_request_and_ttl(self):
        app = replace(APP, client_id="c" * 256)
        states = state_store()
        fixed = datetime(2026, 8, 25, tzinfo=timezone.utc)
        with patch("ing_anaf_sdk.oauth_authorization.datetime") as clock:
            clock.now.return_value = fixed
            with patch("ing_anaf_sdk.oauth_authorization.secrets.token_urlsafe", side_effect=["s" * 43, "n" * 43]) as random:
                auth = await create_anaf_authorization_request(app, states)
        self.assertEqual([x.args for x in random.call_args_list], [(32,), (32,)])
        canonical = json.dumps(["anaf-oauth-state:v2", auth.state, app.client_id, app.redirect_uri], ensure_ascii=False, separators=(",", ":"))
        states.save.assert_awaited_once_with({
            "stateHash": hashlib.sha256(canonical.encode()).hexdigest(),
            "browserHash": hashlib.sha256(auth.browser_nonce.encode()).hexdigest(),
            "expiresAt": fixed + timedelta(minutes=5),
        })

    async def test_exact_callback_and_expiration_limits(self):
        for length, seconds, status in ((32, 1, 200), (128, 365 * 86400, 299)):
            states = state_store()
            states.consume = AsyncMock(return_value=True)
            t = auth_transport({**AUTH_GOOD, "expires_in": seconds}, status)
            fixed = datetime(2026, 8, 25, tzinfo=timezone.utc)
            with patch("ing_anaf_sdk.oauth_authorization.datetime") as clock:
                clock.now.return_value = fixed
                result = await exchange_anaf_authorization_code(
                    code="!" * 4096, state="s" * length, browser_nonce="n" * length,
                    app=APP, client_secret="~" * 4096, states=states, transport=t,
                )
            self.assertEqual(result.expires_at, fixed + timedelta(seconds=seconds))
            self.assertEqual(result.access_token, AUTH_GOOD["access_token"])
            self.assertEqual(result.refresh_token, AUTH_GOOD["refresh_token"])
            req = t.request.call_args.kwargs
            self.assertEqual((req["timeout_ms"], req["max_bytes"]), (20000, 65536))
            self.assertEqual(parse_qs(req["body"].decode())["code"], ["!" * 4096])
            states.consume.assert_awaited_once()
        for seconds in (0, 365 * 86400 + 1):
            states = state_store()
            states.consume = AsyncMock(return_value=True)
            t = auth_transport({**AUTH_GOOD, "expires_in": seconds})
            with self.assertRaises(AnafAuthorizationFlowError):
                await exchange_anaf_authorization_code(
                    code="c", state="s" * 32, browser_nonce="n" * 32,
                    app=APP, client_secret="secret", states=states, transport=t,
                )


class RotationMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_version_ciphertext_and_holder_bounds(self):
        for version, payload, holder in ((1, b"x", "w"), (MAX_SAFE - 1, bytes(131072), "w" * 128)):
            f = rotation_fixture()
            f["holder"] = holder
            f["store"].current.return_value = {**ROW, "version": version, "ciphertext": payload}
            f["sealer"].seal.return_value = payload
            result = await rotate_refresh_token(**f)
            self.assertEqual(result, {"kind": "rotated", "accessToken": ROTATION_GOOD["accessToken"], "expiresAt": ROTATION_GOOD["expiresAt"]})
            f["store"].acquire.assert_awaited_once_with(version, holder, 60)
            f["sealer"].open.assert_called_once_with(payload, version)
            f["sealer"].seal.assert_called_once_with(ROTATION_GOOD["refreshToken"], version + 1)
            f["store"].persist.assert_awaited_once_with({"expectedVersion": version, "holder": holder, "ciphertext": payload})
            f["store"].release_verified_failure.assert_not_awaited()
        f = rotation_fixture()
        f["store"].current.return_value = {**ROW, "version": MAX_SAFE}
        self.assertEqual(await rotate_refresh_token(**f), BLOCK)
        f["store"].acquire.assert_not_awaited()

    async def test_nonliteral_commit_never_returns_access(self):
        for acknowledgement in (1, "true", None, False):
            f = rotation_fixture()
            f["store"].persist.return_value = acknowledgement
            self.assertEqual(await rotate_refresh_token(**f), BLOCK)
            f["store"].persist.assert_awaited_once()
            f["store"].release_verified_failure.assert_not_awaited()


class IssuerMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_version_ceiling_and_exact_cas(self):
        store, cipher, _ = issuer_fixture()
        prior = {**SCOPE, "version": MAX_SAFE - 1, "state": "active", **cipher.seal(SCOPE, MAX_SAFE - 1, TOKENS)}
        store.read.side_effect = None
        store.read.return_value = prior
        store.compare_and_swap.side_effect = None
        store.compare_and_swap.return_value = True
        self.assertTrue(await save_issuer_credentials(store, cipher, SCOPE, TOKENS))
        update = store.compare_and_swap.call_args.args[0]
        self.assertEqual(update["scope"], SCOPE)
        self.assertEqual(update["expectedVersion"], MAX_SAFE - 1)
        self.assertEqual(update["next"]["version"], MAX_SAFE)
        self.assertEqual(cipher.open(update["next"], SCOPE), TOKENS)
        store.read.return_value = update["next"]
        store.compare_and_swap.reset_mock()
        with self.assertRaises(ValueError):
            await save_issuer_credentials(store, cipher, SCOPE, TOKENS)
        store.compare_and_swap.assert_not_awaited()

    def test_exact_encrypted_payload_and_independent_aad(self):
        cipher = issuer_cipher()
        scope = {**SCOPE, "tenantId": "t" * 128}
        tokens = {"accessToken": "x" * 16000, "refreshToken": "y" * 16000}
        encode = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        extra = 32768 - len(encode(tokens))
        tokens["accessToken"] = '"' * extra + "x" * (16000 - extra)
        plaintext = encode(tokens)
        self.assertEqual(len(plaintext), 32768)
        sealed = cipher.seal(scope, MAX_SAFE, tokens)
        nonce, tag, encrypted = (_decode(part) for part in sealed["encryptedTokens"].split("."))
        self.assertEqual((len(nonce), len(tag), len(encrypted)), (12, 16, 32768))
        aad = encode(["anaf:issuer-credentials:v1", scope["tenantId"], scope["issuerCui"], MAX_SAFE])
        self.assertEqual(AESGCM(KEY).decrypt(nonce, encrypted + tag, aad), plaintext)
        row = {**scope, "version": MAX_SAFE, "state": "active", **sealed}
        self.assertEqual(cipher.open(row, scope), tokens)
        with self.assertRaises(ValueError):
            cipher.seal(scope, MAX_SAFE, {**tokens, "refreshToken": '"' + tokens["refreshToken"][1:]})

    def test_exact_key_inventory_boundaries(self):
        keys = {f"k{i}": bytes([i]) * 32 for i in range(64)}
        cipher = create_issuer_credential_cipher(IssuerCredentialCipherConfig("k63", keys))
        self.assertEqual(cipher.readonly_active_key_id, "k63")
        self.assertEqual(cipher.seal(SCOPE, 1, TOKENS)["keyId"], "k63")
        for invalid in ({}, {**keys, "overflow": bytes(32)}):
            with self.assertRaises(ValueError):
                create_issuer_credential_cipher(IssuerCredentialCipherConfig("k63", invalid))


class VaultMutationBoundaries(unittest.TestCase):
    def test_exact_base64_canonical_encoding(self):
        for raw in (b"", b"\x00", b"\xff\xff", bytes(range(256))):
            canonical = base64.urlsafe_b64encode(raw).decode().rstrip("=")
            self.assertEqual(_encode(raw), canonical)
            self.assertEqual(_decode(canonical), raw)
        for invalid in ("AB", "AA=", "A", "+/", "é"):
            with self.assertRaises(ValueError):
                _decode(invalid)

    def test_independent_gcm_and_fingerprint_at_exact_bounds(self):
        vault = make_vault()
        scope = "s" * 128
        aad = ("ing-webpay:recurring-binding:" + scope).encode()
        for value in ("x", "x" * 4096, "\U0001f600" * 2048):
            encrypted = vault.encrypt(value, scope)
            nonce, tag, payload = (_decode(part) for part in encrypted["envelope"].split("."))
            self.assertEqual((len(nonce), len(tag)), (12, 16))
            self.assertEqual(AESGCM(KEY1).decrypt(nonce, payload + tag, aad), value.encode())
            self.assertEqual(vault.decrypt(encrypted, scope), value)
            expected = hmac.new(FP, aad + b"\0" + value.encode(), hashlib.sha256).hexdigest()
            self.assertEqual(vault.fingerprint(value, scope), expected)
        for value, bad_scope in (("x", scope + "s"), ("\U0001f600" * 2048 + "x", scope)):
            with self.assertRaises(ValueError):
                vault.encrypt(value, bad_scope)

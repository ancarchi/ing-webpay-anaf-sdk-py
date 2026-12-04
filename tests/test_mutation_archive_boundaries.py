"""Exact archive admission, custody and recovery boundary regressions."""
import hashlib
import io
import json
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ing_anaf_sdk.archive_evidence import (
    archive_official_fiscal_response,
    bounded_archive_bytes,
    inspect_fiscal_zip,
)
from ing_anaf_sdk.bank_evidence_archive import (
    audit_bank_evidence_recovery,
    create_bank_evidence_archive,
    normalize_bank_evidence_candidate,
)
from ing_anaf_sdk.local_fiscal_archive import (
    LocalFiscalArchiveConfig,
    create_local_fiscal_archive,
)
from test_archive_evidence import BASE, C as CENTRAL, E as END, fixture as fiscal_fixture, member, mutate, zip_of
from test_bank_evidence_archive import C, DATA, INDEX, KEY, fixture as bank_fixture, recovery


class ZipMutationBoundaries(unittest.TestCase):
    def test_exact_byte_admission(self):
        for value in (bytes(22), bytearray(22), memoryview(bytes(22)), bytes(10 * 1024 * 1024)):
            with self.subTest(size=len(value), kind=type(value)):
                result = bounded_archive_bytes(value)
                self.assertIs(type(result), bytes)
                self.assertEqual(result, bytes(value))
        for value in (bytes(21), bytes(10 * 1024 * 1024 + 1), io.BytesIO(BASE)):
            with self.assertRaises(ValueError):
                bounded_archive_bytes(value)

    def test_exact_header_version_and_supported_flags(self):
        for version in (0, 63):
            self.assertEqual(inspect_fiscal_zip(mutate((4, "B", version), (CENTRAL + 6, "B", version)))["memberNames"], ["invoice.xml"])
        for flags in (0, 2, 4, 6, 0x800, 0x806):
            raw = mutate((6, "H", flags), (CENTRAL + 8, "H", flags))
            self.assertEqual(inspect_fiscal_zip(raw)["compressedBytes"], len(raw))
        for flags in (1, 8, 0x100, 0x1000):
            with self.assertRaises(ValueError):
                inspect_fiscal_zip(mutate((6, "H", flags), (CENTRAL + 8, "H", flags)))
        with self.assertRaises(ValueError):
            inspect_fiscal_zip(mutate((4, "B", 64)))
        with self.assertRaises(ValueError):
            inspect_fiscal_zip(mutate((CENTRAL + 6, "B", 64)))

    def test_exact_extra_and_member_ranges(self):
        extra = struct.pack("<HH", 0x1234, 1) + b"x"
        raw = zip_of(member("a", b"x", extra=extra), member("b", b"yz", extra=extra))
        self.assertEqual(inspect_fiscal_zip(raw), {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "memberNames": ["a", "b"],
            "compressedBytes": len(raw),
            "declaredExpandedBytes": 3,
        })
        for name in (" ", "~", "dir/a"):
            self.assertEqual(inspect_fiscal_zip(zip_of(member(name)))["memberNames"], [name])
        with self.assertRaises(ValueError):
            inspect_fiscal_zip(zip_of(member("a", extra=struct.pack("<HH", 0x1234, 2) + b"x")))
        # An empty central-directory filename must not be accepted.
        with self.assertRaises(ValueError):
            inspect_fiscal_zip(mutate((CENTRAL + 28, "H", 0)))
        self.assertEqual(inspect_fiscal_zip(zip_of(member("a", b"x"), comment=b"z"))["memberNames"], ["a"])

    def test_exact_directory_and_empty_payload(self):
        raw = zip_of(member("a", b""), member("b", b""))
        self.assertEqual(inspect_fiscal_zip(raw)["declaredExpandedBytes"], 0)
        self.assertEqual(inspect_fiscal_zip(raw)["memberNames"], ["a", "b"])
        for offset in (END + 4, END + 6):
            with self.assertRaises(ValueError):
                inspect_fiscal_zip(mutate((offset, "H", 1)))
        self.assertEqual(inspect_fiscal_zip(BASE)["sha256"], hashlib.sha256(BASE).hexdigest())


class OfficialCustodyMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_lookup_period_and_correlation_lengths(self):
        for issuer, upload, days in (("12", "1", 1), ("1" * 12, "2" * 32, 60)):
            f = fiscal_fixture()
            f["issuer_cui"] = issuer
            f["upload_index"] = upload
            f["client"].list_messages.return_value = [{
                "id": "9", "requestId": upload, "createdAt": "",
                "messageType": "invoice", "details": "",
            }]
            result = await archive_official_fiscal_response(**f, list_days=days)
            self.assertEqual(result["kind"], "archived")
            f["client"].status.assert_awaited_once_with(upload)
            f["client"].list_messages.assert_awaited_once_with(days)
            f["client"].download.assert_awaited_once_with("9")
            digest = hashlib.sha256(BASE).hexdigest()
            scope = hashlib.sha256(issuer.encode()).hexdigest()[:24]
            self.assertEqual(result["archiveKey"], f"fiscal/{scope}/responses/{upload}/{digest}.zip")
        for overrides in ({"issuer_cui": "1"}, {"issuer_cui": "1" * 13},
                          {"upload_index": ""}, {"upload_index": "1" * 33},
                          {"list_days": 0}, {"list_days": 61}):
            f = fiscal_fixture()
            with self.assertRaises(ValueError):
                await archive_official_fiscal_response(**{**f, **overrides})
            f["client"].status.assert_not_awaited()


class LocalCustodyMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_key_and_payload_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            config = LocalFiscalArchiveConfig(str(root), "t" * 128, "k" * 128, bytes(range(32)))
            archive = await create_local_fiscal_archive(config)
            for key, data in (("a", b"x"), ("b" * 240, b"y"), ("large", bytes(10 * 1024 * 1024))):
                await archive.put(key, memoryview(data))
                self.assertEqual(await archive.get(key), data)
            for key in ("", "b" * 241):
                with self.assertRaises(ValueError):
                    await archive.put(key, b"x")
            for data in (b"", bytes(10 * 1024 * 1024 + 1)):
                with self.assertRaises(ValueError):
                    await archive.put("rejected", data)
            for changes in ({"tenant_id": "t" * 129}, {"key_id": "k" * 129}, {"key": bytes(33)}):
                with self.assertRaises(ValueError):
                    await create_local_fiscal_archive(replace(config, **changes))
            self.assertEqual(len(list(root.iterdir())), 3)

    async def test_independent_ciphertext_and_namespace_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            key = bytes(range(32))
            config = LocalFiscalArchiveConfig(str(root), "tenant-a", "key-a", key)
            archive = await create_local_fiscal_archive(config)
            payload = b"synthetic fiscal artifact"
            name = "fiscal/sample.xml"
            encode = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode()
            expected_path = root / (hashlib.sha256(encode(["fiscal-archive:v1", "tenant-a", name])).hexdigest() + ".bin")
            await archive.put(name, payload)
            raw = expected_path.read_bytes()
            self.assertEqual(len(raw), len(payload) + 28)
            self.assertEqual(expected_path.stat().st_mode & 0o777, 0o600)
            aad = encode(["fiscal-archive:v1", "tenant-a", "key-a", name])
            self.assertEqual(AESGCM(key).decrypt(raw[:12], raw[28:] + raw[12:28], aad), payload)
            other = await create_local_fiscal_archive(replace(config, tenant_id="tenant-b"))
            with self.assertRaises(FileNotFoundError):
                await other.get(name)
            await other.put(name, b"other")
            self.assertEqual(await archive.get(name), payload)
            self.assertEqual(await other.get(name), b"other")
            wrong = await create_local_fiscal_archive(replace(config, key_id="key-b"))
            with self.assertRaisesRegex(ValueError, "authentication"):
                await wrong.get(name)
            self.assertEqual(expected_path.read_bytes(), raw)


class BankCustodyMutationBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_exact_candidate_and_key_id_bounds(self):
        f = bank_fixture()
        for field in ("commandId", "accountScope", "actorSubject"):
            for value in ("a", "a" * 128):
                candidate = {**C, field: value}
                self.assertEqual(normalize_bank_evidence_candidate(candidate), candidate)
            for value in ("", "a" * 129, "a.b"):
                self.assertIsNone(normalize_bank_evidence_candidate({**C, field: value}))
        for size in (1, 2 * 1024 * 1024):
            candidate = {**C, "byteLength": size}
            self.assertEqual(normalize_bank_evidence_candidate(candidate), candidate)
        for size in (0, 2 * 1024 * 1024 + 1, True):
            self.assertIsNone(normalize_bank_evidence_candidate({**C, "byteLength": size}))
        for key_id in ("a", "a" * 32):
            archive = create_bank_evidence_archive(key_id=key_id, encryption_key=KEY, index_key=INDEX, store=f.store)
            self.assertEqual(archive.identify(C)["kind"], "identified_unverified")
        for key_id in ("", "a" * 33):
            with self.assertRaises(ValueError):
                create_bank_evidence_archive(key_id=key_id, encryption_key=KEY, index_key=INDEX, store=f.store)

    async def test_exact_encrypted_record_and_memoryview(self):
        f = bank_fixture()
        result = await f.archive.archive(C, memoryview(DATA))
        oid = result["objectId"]
        saved = f.values[oid]
        raw = saved["sealedBytes"]
        self.assertEqual(len(raw), len(DATA) + 28)
        aad = json.dumps(["bank-archive:v1", oid, "v1", C], ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(AESGCM(KEY).decrypt(raw[:12], raw[28:] + raw[12:28], aad), DATA)
        for field, value in (("objectId", oid.upper()), ("keyId", "V1"), ("sealedBytes", raw[:-1])):
            f.values[oid] = {**saved, field: value}
            self.assertEqual(await f.archive.inspect(C), {"kind": "integrity_exception"})
        f.values[oid] = {**saved, "sealedBytes": bytearray(raw)}
        self.assertEqual((await f.archive.inspect(C))["kind"], "intact_unverified")

    async def test_inventory_exact_pending_and_revision_limits(self):
        f = bank_fixture()
        for pending in (0, 1, 10000):
            p = recovery(f, manifests=[], pending=pending)
            p["ledger"].list_unverified.return_value["revision"] = "a" * 128
            p["catalog"].list_opaque_objects.return_value["revision"] = "b" * 128
            self.assertEqual(await audit_bank_evidence_recovery(**p), {
                "kind": "inventory_intact_unverified" if pending == 0 else "review_required",
                "manifestCount": 0, "encryptedObjectCount": 0, "intactUnverified": 0,
                "missingOriginal": 0, "corruptOriginal": 0, "unlinkedEncrypted": 0,
                "pendingTemporary": pending,
            })
        for pending in (-1, 10001, False):
            p = recovery(f, manifests=[], pending=pending)
            self.assertEqual(await audit_bank_evidence_recovery(**p), {"kind": "outcome_unknown"})
        for port, method in (("ledger", "list_unverified"), ("catalog", "list_opaque_objects")):
            p = recovery(f, manifests=[])
            getattr(p[port], method).return_value["revision"] = "a" * 129
            self.assertEqual(await audit_bank_evidence_recovery(**p), {"kind": "outcome_unknown"})

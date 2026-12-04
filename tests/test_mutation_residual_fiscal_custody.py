"""M07 residual campaign: independent identity, VAT, custody and audit oracles."""
import base64
import calendar
import unittest
from unittest.mock import patch

from ing_anaf_sdk.fiscal_identity import has_valid_cui_checksum, normalize_cnp
from ing_anaf_sdk.vat_ubl import (
    FiscalValidationError, calculate_fiscal_totals, create_invoice_ubl,
    create_credit_note_ubl, _is_int,
)
from ing_anaf_sdk.secret_vault import _decode, SecretVaultConfig, create_secret_vault
from ing_anaf_sdk.issuer_credentials import IssuerCredentialCipherConfig, create_issuer_credential_cipher
from ing_anaf_sdk.financial_audit_chain import (
    AUDIT_GENESIS_DIGEST, create_financial_audit_chain, _encode_canonical_json, _seq,
)
from test_vat_ubl import DOC, LINE, PARTY, REF
from test_secret_vault import KEY1, FP

MAX = 9007199254740991


class ResidualIdentityTests(unittest.TestCase):
    def test_checksum_independent_position_basis(self):
        weights = (7, 5, 3, 2, 1, 7, 5, 3, 2)
        for pos in range(9):
            digits = [0] * 9
            digits[pos] = 1
            body = "".join(map(str, digits))
            check = weights[pos] * 10 % 11
            check = 0 if check == 10 else check
            self.assertTrue(has_valid_cui_checksum(body + str(check)))
            self.assertFalse(has_valid_cui_checksum(body + str((check + 1) % 10)))

    def test_calendar_and_checksum_cross_century_matrix(self):
        # Synthetic test identifiers only; never registry lookups.
        weights = (2, 7, 9, 1, 4, 6, 3, 5, 8, 2, 7, 9)
        for sex in range(1, 10):
            centuries = {1:(1900,), 2:(1900,), 3:(1800,), 4:(1800,),
                         5:(2000,), 6:(2000,), 7:(1900,2000),
                         8:(1900,2000), 9:(1900,2000)}[sex]
            for year in (0, 1, 4, 96, 99):
                for month, day in ((1,1),(2,28),(2,29),(2,30),(12,31)):
                    body = f"{sex}{year:02d}{month:02d}{day:02d}01001"
                    check = sum(int(d)*w for d,w in zip(body,weights)) % 11
                    identifier = body + str(1 if check == 10 else check)
                    expected = any(day <= calendar.monthrange(c+year,month)[1] for c in centuries)
                    self.assertEqual(normalize_cnp(identifier), identifier if expected else None)
                    self.assertIsNone(normalize_cnp(identifier[:-1]+str((int(identifier[-1])+1)%10)))


class ResidualVatTests(unittest.TestCase):
    def test_independent_party_field_boundaries(self):
        for field, limit in (("name",200),("registrationNumber",64),("email",254)):
            self.assertIn("x"*limit, create_invoice_ubl({**DOC,"issuer":{**PARTY,field:"x"*limit}}))
            with self.assertRaises(FiscalValidationError):
                create_invoice_ubl({**DOC,"issuer":{**PARTY,field:"x"*(limit+1)}})
        for field, limit in (("street",200),("number",32),("city",120),("countrySubentity",32)):
            for length in (limit, limit+1):
                party={**PARTY,"address":{**PARTY["address"],field:"x"*length}}
                if length==limit:
                    self.assertIn("x"*length,create_invoice_ubl({**DOC,"issuer":party}))
                else:
                    with self.assertRaises(FiscalValidationError):
                        create_invoice_ubl({**DOC,"issuer":party})
        for length in (32,33):
            doc={**DOC,"customer":{**PARTY,"partyType":"individual","taxId":"x"*length}}
            if length==32:
                self.assertIn("x"*length,create_invoice_ubl(doc))
            else:
                with self.assertRaises(FiscalValidationError):
                    create_invoice_ubl(doc)

    def test_zero_unit_one_minor_and_standalone_limits(self):
        zero={**LINE,"quantity":1,"unitNetAmountMinor":0,"vatRateBasisPoints":0}
        one={**zero,"id":"2","unitNetAmountMinor":1,"vatRateBasisPoints":1}
        self.assertEqual(calculate_fiscal_totals({"lines":[zero]}),{"netAmountMinor":0,"vatAmountMinor":0,"grossAmountMinor":0})
        xml=create_invoice_ubl({**DOC,"lines":[zero,one]})
        self.assertIn('<cbc:PayableAmount currencyID="RON">0.01</cbc:PayableAmount>',xml)
        self.assertIn("<cbc:Percent>0.01</cbc:Percent>",xml)
        self.assertEqual(xml.count("<cbc:TaxExemptionReason>"),2)
        with self.assertRaises(FiscalValidationError):
            calculate_fiscal_totals({"lines":[one]*101})
        self.assertTrue(_is_int(-MAX))
        self.assertTrue(_is_int(MAX))
        self.assertFalse(_is_int(MAX+1))
        self.assertFalse(_is_int(-MAX-1))
        for quantity in (1,1.001,1.999):
            result=create_invoice_ubl({**DOC,"lines":[{**LINE,"quantity":quantity}]})
            self.assertIn(f'<cbc:InvoicedQuantity unitCode="C62">{quantity}</cbc:InvoicedQuantity>',result)

    def test_specific_rejection_contracts(self):
        with self.assertRaisesRegex(FiscalValidationError,"must contain 1 to 100 lines"):
            create_invoice_ubl({**DOC,"lines":[]})
        with self.assertRaisesRegex(FiscalValidationError,"Invalid fiscal document lines"):
            calculate_fiscal_totals({"lines":{}})
        with self.assertRaisesRegex(FiscalValidationError,"party type"):
            create_invoice_ubl({**DOC,"issuer":{**PARTY,"partyType":"unknown"}})
        for changes in ({"originalInvoiceNumber":""},{"originalInvoiceDate":None}):
            with self.assertRaisesRegex(FiscalValidationError,"requires the original"):
                create_credit_note_ubl({**DOC,**REF,**changes})


class ResidualCustodyTests(unittest.TestCase):
    def test_key_inventory_exact_and_repr(self):
        for n in (1,64):
            keys={f"k{i}": bytes([i+64])*32 for i in range(n)}
            config=SecretVaultConfig("k0",keys,FP,"test")
            vault=create_secret_vault(config)
            self.assertEqual(vault.decrypt(vault.encrypt("a","scope"),"scope"),"a")
            self.assertNotIn(repr(FP),repr(config))
            self.assertNotIn(repr(keys),repr(config))
            self.assertFalse(hasattr(config,"__dict__"))
            with self.assertRaises(AttributeError):
                config.purpose="other"
            issuer=IssuerCredentialCipherConfig("k0",keys)
            self.assertNotIn(repr(keys),repr(issuer))
            self.assertFalse(hasattr(issuer,"__dict__"))
            with self.assertRaises(AttributeError):
                issuer.active_key_id="other"
            self.assertEqual(create_issuer_credential_cipher(issuer).readonly_active_key_id,"k0")
        with self.assertRaises(ValueError):
            create_secret_vault(SecretVaultConfig("k0",{f"k{i}":bytes([i+64])*32 for i in range(65)},FP,"test"))

    def test_vault_rejects_before_crypto_dispatch(self):
        vault=create_secret_vault(SecretVaultConfig("k",{ "k":KEY1},FP,"test"))
        enc=lambda data:base64.urlsafe_b64encode(data).decode().rstrip("=")
        nonce,tag=enc(bytes(12)),enc(bytes(16))
        with patch("ing_anaf_sdk.secret_vault.AESGCM") as crypto:
            for payload in (b"",bytes(8193)):
                with self.assertRaisesRegex(ValueError,"Invalid ciphertext parameters"):
                    vault.decrypt({"keyId":"k","envelope":".".join((nonce,tag,enc(payload)))},"scope")
            crypto.assert_not_called()
        for value in (None,1,"AA+","AA="):
            with self.assertRaisesRegex(ValueError,"Invalid ciphertext encoding"):
                _decode(value)
        # 8193 UTF-8 bytes but only 2731 UTF-16 code units.
        with self.assertRaisesRegex(ValueError,"ciphertext limit"):
            vault.encrypt("€"*2731,"scope")
        with self.assertRaisesRegex(ValueError,"Invalid opaque reference"):
            vault.encrypt("\U0001f600"*2048+"x","scope")


class ResidualAuditTests(unittest.TestCase):
    def event(self, **patches):
        return {"sequence":1,"operationId":"op","actorId":"actor","kind":"test",
                "ledgerKinds":["ledger"],"details":{},**patches}

    def test_audit_cardinality_and_safe_integers(self):
        chain=create_financial_audit_chain(bytes(32))
        for sequence in (1,MAX):
            event=self.event(sequence=sequence,ledgerKinds=["ledger"]*1000,
                             details={f"d{i}":(-MAX if i%2 else MAX) for i in range(64)})
            signed=chain.sign(event,AUDIT_GENESIS_DIGEST)
            self.assertTrue(chain.verify(signed,AUDIT_GENESIS_DIGEST))
        for updates in ({"sequence":MAX+1},{"ledgerKinds":["ledger"]*1001},
                        {"details":{f"d{i}":0 for i in range(65)}},
                        {"details":{"n":MAX+1}},{"details":{"n":-MAX-1}}):
            with self.assertRaises(ValueError):
                chain.sign(self.event(**updates),AUDIT_GENESIS_DIGEST)
        self.assertTrue(_seq(MAX))
        self.assertFalse(_seq(MAX+1))

    def test_canonical_numeric_and_unicode_oracle(self):
        for value, expected in ((-MAX,str(-MAX)),(MAX,str(MAX)),(1e-6,"0.000001"),
                                (1e-7,"1e-7"),(1e21,"1e+21"),("é",'"é"')):
            self.assertEqual(_encode_canonical_json(value),expected)
        for value in (MAX+1,-MAX-1,float("inf"),float("nan")):
            with self.assertRaises(ValueError):
                _encode_canonical_json(value)

    def test_audit_rejects_extra_shape_and_wrong_previous(self):
        chain=create_financial_audit_chain(bytes(32))
        signed=chain.sign(self.event(),AUDIT_GENESIS_DIGEST)
        self.assertFalse(chain.verify({**signed,"extra":True},AUDIT_GENESIS_DIGEST))
        self.assertFalse(chain.verify({**signed,"previousDigest":"a"*64},AUDIT_GENESIS_DIGEST))
        self.assertFalse(chain.verify_chain(iter([signed])))
        self.assertFalse(chain.verify_chain([],prior="invalid"))

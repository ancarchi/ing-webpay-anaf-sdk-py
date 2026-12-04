"""M07-A5: residual payment, recurring, CIUS, buyer and refund oracles."""
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import MappingProxyType
from unittest.mock import Mock, patch

from ing_anaf_sdk.verify_provider_payment import _valid_binding, _same
from ing_anaf_sdk.recurring_charges import process_recurring_charge_batch as run
from ing_anaf_sdk.cius import (
    _fixed, _decimal_operand, _number, _line_amount, _text,
    IncompleteFiscalDataError, validate_fiscal_party,
)
from ing_anaf_sdk.fiscal_buyer import _record, validate_fiscal_buyer, create_fiscal_buyer_cipher
from ing_anaf_sdk.refund_settlement import _valid, _date
from test_verify_provider_payment import BINDING, OBS, FETCHED, dependencies, fixture as recovery_fixture, verify, recover, SCOPE
from test_recurring_charges import NOW, JOB, PENDING, MATCH, fixture as recurring_fixture
from test_fiscal_buyer import COMPANY, PERSON, KEY, TAX_ID
from test_refund_settlement import REQUEST, RECOVERED, UNKNOWN, fixture as refund_fixture, recovery, send, check, lost


class ResidualPaymentTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_binding_shape_and_numeric_types(self):
        self.assertTrue(_valid_binding(BINDING,"binding-1"))
        self.assertTrue(_valid_binding({**BINDING,"amountMinor":1},"binding-1"))
        for value in (None,[],MappingProxyType(BINDING),{**BINDING,1:"unexpected"},
                      {**BINDING,"currency":1},{**BINDING,"amountMinor":0}):
            self.assertFalse(_valid_binding(value,"binding-1"))
        for a,b,expected in ((1,1.0,True),(1,True,False),(0,False,False),
                             (True,1,False),("1",1,False),(None,None,True)):
            self.assertIs(_same(a,b),expected)

    async def test_unavailable_binding_and_matcher_fail_closed(self):
        for raw in (None,{"status":"missing","binding":BINDING},{"status":1,"binding":BINDING}):
            d=dependencies()
            d.binding.read.return_value=raw
            self.assertEqual(await verify(d),{"status":"outcome_unknown"})
            d.transport.read.assert_not_awaited()
        for raw in (None,{},{"status":1,"observation":OBS}):
            d=replace(dependencies(),matcher=Mock())
            d.matcher.match.return_value=raw
            self.assertEqual(await verify(d),{"status":"outcome_unknown"})
            d.evidence.record.assert_not_awaited()
        p=recovery_fixture()
        p.verification.binding.read.return_value={"status":"missing","binding":BINDING}
        self.assertEqual(await recover(SCOPE,p),{"status":"outcome_unknown"})
        p.verification.transport.read.assert_not_awaited()

    def test_dependency_records_are_immutable(self):
        for obj,attr in ((dependencies(),"binding"),(recovery_fixture(),"authorize")):
            self.assertFalse(hasattr(obj,"__dict__"))
            with self.assertRaises(AttributeError):
                setattr(obj,attr,None)


class ResidualRecurringTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_and_exact_batch_size_lease(self):
        for maximum in (None,1,50):
            f=recurring_fixture()
            count=20 if maximum is None else maximum
            f["store"].claim_due.return_value=[{**JOB,"chargeId":f"c{i}"} for i in range(count)]
            extra={} if maximum is None else {"max_count":maximum}
            result=await run(**f,**extra)
            self.assertEqual(result,{"claimed":count,"processed":count,"reviewRequired":0})
            f["store"].claim_due.assert_awaited_once_with({"now":NOW,"maxCount":count,
                "holder":"worker-1","leaseExpiresAt":NOW+timedelta(minutes=5)})
        for count in (0,51):
            f=recurring_fixture()
            with self.assertRaises(ValueError):
                await run(**f,max_count=count)
            f["store"].claim_due.assert_not_awaited()

    async def test_poll_deadline_and_malformed_status(self):
        for failure in (False,True):
            f=recurring_fixture(dict(PENDING))
            if failure:
                f["transport"].get_status.side_effect=ConnectionError()
            else:
                f["transport"].get_status.return_value={**MATCH,"orderStatus":1,"depositAmountMinor":0}
            self.assertEqual((await run(**f))["reviewRequired"],0)
            args=f["store"].schedule_status_check.call_args.args
            self.assertEqual(args[0],"charge-1")
            self.assertEqual(args[1],NOW+timedelta(minutes=5))
            self.assertEqual(args[-1],"worker-1")
        f=recurring_fixture(dict(PENDING))
        f["transport"].get_status.return_value=None
        self.assertEqual((await run(**f))["reviewRequired"],1)
        f["store"].require_manual_review.assert_awaited_once_with("charge-1","invalid_provider_status","worker-1")
        f["store"].schedule_status_check.assert_not_awaited()

    async def test_positive_one_minor_recurring_charge(self):
        f=recurring_fixture({**JOB,"amountMinor":1})
        self.assertEqual((await run(**f))["reviewRequired"],0)
        self.assertEqual(f["transport"].create_charge.call_args.args[0]["amountMinor"],1)
        f=recurring_fixture({**JOB,"amountMinor":0})
        self.assertEqual((await run(**f))["reviewRequired"],1)
        f["transport"].create_charge.assert_not_awaited()


class ResidualCiusTests(unittest.TestCase):
    def test_exact_monetary_domain_and_zero_representation(self):
        for value in (None,True,"1",float("inf"),1e21,-1e21):
            with self.assertRaisesRegex(IncompleteFiscalDataError,"Invalid monetary value"):
                _fixed(value)
            with self.assertRaisesRegex(IncompleteFiscalDataError,"Invalid fiscal quantity or price"):
                _decimal_operand(value)
        self.assertEqual(_number(-0.0),"0")
        self.assertEqual(_number(0),"0")
        self.assertEqual(_fixed(1.125),"1.13")
        self.assertEqual(_fixed(-1.125),"-1.13")
        self.assertEqual(_line_amount(3,0.335),Decimal("1.01"))
        for quantity,price in ((1e10,1e11),(1e10,1e12)):
            with self.assertRaisesRegex(IncompleteFiscalDataError,"Invalid monetary value"):
                _line_amount(quantity,price)

    def test_text_default_and_county_diagnostic(self):
        for text in (""," ","\t"):
            with self.assertRaises(IncompleteFiscalDataError):
                _text(text,10)
        _text("",10,empty=True)
        party={"name":"Company","taxId":"12345674","street":"Street 1","city":"Cluj",
               "county":"unknown","country":"RO"}
        self.assertEqual(validate_fiscal_party(party,"Seller"),"Seller: unrecognized county.")


class ResidualBuyerTests(unittest.TestCase):
    def test_exact_record_policy_and_type(self):
        self.assertEqual(_record(MappingProxyType(COMPANY)),COMPANY)
        for raw in (None,[],{**COMPANY,1:"extra"}):
            self.assertIsNone(_record(raw))
            self.assertEqual(validate_fiscal_buyer(raw),{"kind":"invalid","fields":["profile"]})
        for policy in ([],{"requireIndividualTaxId":1},{"requireIndividualTaxId":"true"},{1:False}):
            self.assertEqual(validate_fiscal_buyer(PERSON,policy),{"kind":"invalid","fields":["policy"]})
        self.assertEqual(validate_fiscal_buyer(PERSON,{"requireIndividualTaxId":False})["kind"],"valid")
        self.assertEqual(validate_fiscal_buyer({**PERSON,"type":1}),{"kind":"invalid","fields":["type"]})

    def test_malformed_envelopes_rejected_before_decode_or_crypto(self):
        cipher=create_fiscal_buyer_cipher(KEY,"tenant","record")
        valid=cipher.seal(TAX_ID)
        for raw in (None,valid+".extra",valid.replace("v2.","v1.",1),"v2...","v2."+ "x"*254):
            with patch("ing_anaf_sdk.fiscal_buyer._decode") as decoder:
                with self.assertRaisesRegex(ValueError,"authentication failed"):
                    cipher.open(raw)
                decoder.assert_not_called()
        for parts in ((b"x"*11,b"x"*16,b"x"*13),(b"x"*12,b"x"*15,b"x"*13),
                      (b"x"*12,b"x"*16,b"x"*12)):
            with patch("ing_anaf_sdk.fiscal_buyer._decode",side_effect=parts),patch(
                    "ing_anaf_sdk.fiscal_buyer.AESGCM") as crypto:
                with self.assertRaisesRegex(ValueError,"authentication failed"):
                    cipher.open(valid)
                crypto.assert_not_called()
        self.assertEqual(cipher.open(valid),TAX_ID)


class ResidualRefundTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_reason_limits_and_date_format(self):
        for reason in ("x"*256,"\U0001f600"*128):
            self.assertTrue(_valid({**REQUEST,"reason":reason}))
            self.assertFalse(_valid({**REQUEST,"reason":reason+"x"}))
        self.assertTrue(_valid({**REQUEST,"amountMinor":1}))
        for raw in (None,[],{**REQUEST,1:"extra"},{**REQUEST,"amountMinor":0}):
            self.assertFalse(_valid(raw))
        self.assertTrue(_date("2026-11-24T10:00:00.000Z"))
        for value in (None,1,"2026-11-24T10:00:00Z","2026-11-24T10:00:00.000+00:00"):
            self.assertFalse(_date(value))

    async def test_refund_one_minor_and_malformed_evidence(self):
        f=refund_fixture()
        self.assertEqual(await send(f,{**REQUEST,"amountMinor":1,"reason":"x"*256}),"accepted")
        f.transport.submit.assert_awaited_once()
        f=refund_fixture()
        self.assertEqual(await send(f),"accepted")
        for raw in (None,[],{"status":1},{"status":"pending",1:"extra"}):
            f.source.lookup.return_value=raw
            self.assertEqual(await check(f),"manual_review")
        f.store.record_settlement.assert_not_awaited()

    async def test_recover_revision_one_and_exact_evidence(self):
        f=recovery()
        f.store.read_unknown_dispatch.return_value={**UNKNOWN,"revision":1}
        self.assertEqual(await lost(f),"settled")
        f.store.record_unknown_settlement.assert_awaited_once()
        f=recovery()
        f.store.read_unknown_dispatch.return_value={**UNKNOWN,"revision":0}
        self.assertEqual(await lost(f),"manual_review")
        f.source.lookup.assert_not_awaited()
        f=recovery()
        f.source.lookup.return_value={**RECOVERED,"extra":True}
        self.assertEqual(await lost(f),"manual_review")
        f.store.record_unknown_settlement.assert_not_awaited()

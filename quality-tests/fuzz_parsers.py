"""Explicit local-only deterministic fuzz campaign; no network or provider credentials.

Run with python quality-tests/fuzz_parsers.py --cases 20000 --seed 20261125
Inputs are synthetic. Each failure is reproducible using the same seed and index.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import io
import json
import random
import sys
import zipfile
from ing_anaf_sdk.strict_json import parse_strict_provider_json
from ing_anaf_sdk.anaf_header import parse_anaf_header
from ing_anaf_sdk.archive_evidence import inspect_fiscal_zip
from ing_anaf_sdk.ing_webpay_status_matcher import create_ing_webpay_status_matcher
from ing_anaf_sdk.fiscal_source_preflight import prepare_fiscal_source_candidate

MAX_INPUT=4096
EXPECTED={"externalOrderId":"fixture-order","amountMinor":1000,"currency":"RON"}
MATCHER=create_ing_webpay_status_matcher()

def seed_zip():
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_STORED) as z:
        info=zipfile.ZipInfo("invoice.xml",(2026,1,1,0,0,0))
        info.compress_type=zipfile.ZIP_STORED
        z.writestr(info,b"<Invoice/>")
    return stream.getvalue()

def json_bytes(obj):
    return json.dumps(obj,separators=(",",":")).encode()

CORPUS={
    "json":[b'{}',b'[]',b'{"a":1,"a":2}',b'{"x":1e309}',b'["x",true,null,-1.2e3]',b'{"a":1,"\\u0061":2}',b'['*64+b'0'+b']'*64],
    "header":[b'<header ExecutionStatus="0" index_incarcare="123"/>',b'<header stare="ok" id_descarcare="456"/>',b'<wrapper><header stare="ok"/></wrapper>',b'<header a="1" a="2"/>'],
    "zip":[seed_zip(),base64.b64decode("AlBLAwQUAAAAAAAAACFcVzTfcAoAAAAKAAAACwAAAGludm9pY2UueG1sPEludm9pY2UvPlBLAQIUAxQAAAAAAAAAIVxXNN9wCgAAAAoAAAALAAAAAAAAAABQSwYHAQAAAABpbnZvaWNlLnhtbFBLBQYAAAAAAQABADkAAAAzAAAAAAA=")[1:],b'PK\x03\x04',b'PK\x05\x06'+bytes(18)],
    "payment":[json_bytes({"ErrorCode":0,"OrderStatus":2,"OrderNumber":"fixture","Amount":1000,"depositAmount":1000,"currency":946}),b'{}',b'[]',b'null'],
    "preflight":[b'{}',b'{"order":null}',b'{"issuerCui":"12345674","order":[]}',json_bytes({
        "order":{"orderId":"order-1","accountScope":"merchant","buyerAccountId":"buyer","version":1,"status":"confirmed","lines":[{"lineId":"1","skuId":"sku","quantity":1,"kind":"paid"}]},
        "pricing":{"orderId":"order-1","accountScope":"merchant","orderVersion":1,"currency":"RON","grossTotalMinor":1210,"lines":[{"lineId":"1","skuId":"sku","quantity":1,"kind":"paid","unitPriceMinor":1000,"lineGrossMinor":1210}]},
        "issuerCui":"12345674","buyer":{"type":"individual","name":"Synthetic Buyer","street":"Example Street","city":"Cluj","county":"CJ"},
        "buyerBinding":{"orderId":"order-1","accountScope":"merchant","buyerAccountId":"buyer","orderVersion":1},
        "taxProfiles":[{"skuId":"sku","version":1,"approved":True,"vatRateBasisPoints":2100,"priceIncludesVat":False}]
    })]
}

def mutate(rng,seed):
    data=bytearray(seed)
    for _ in range(rng.randint(1,8)):
        mode=rng.randrange(6)
        at=rng.randrange(len(data)+1)
        if mode==0 and data:
            data[rng.randrange(len(data))]^=1<<rng.randrange(8)
        elif mode==1:
            data[at:at]=rng.randbytes(rng.randint(1,16))
        elif mode==2:
            del data[at:at+rng.randint(1,16)]
        elif mode==3:
            data[at:at+rng.randint(1,8)]=rng.choice([b'\0',b'\xff',b'1e999',b'../',b'{}',b'""',b'\\u0061'])
        elif mode==4:
            data=data[:at]
        else:
            data[at:at]=data[max(0,at-16):at]
        if len(data)>MAX_INPUT:
            del data[MAX_INPUT:]
    return bytes(data)

def decode(raw):
    try:
        return parse_strict_provider_json(raw.decode("utf-8"))
    except (ValueError,UnicodeError):
        return None

def check(target,raw):
    if target=="json":
        try:
            text=raw.decode("utf-8")
            value=parse_strict_provider_json(text)
        except (ValueError,UnicodeError):
            return
        encoded=json.dumps(value,ensure_ascii=True,allow_nan=False,separators=(",",":"))
        assert parse_strict_provider_json(encoded)==value
    elif target=="header":
        try: text=raw.decode("utf-8")
        except UnicodeError: return
        result=parse_anaf_header(text)
        if result is not None:
            assert type(result) is dict and len(result)<=64
            assert all(type(k) is str and type(v) is str for k,v in result.items())
            assert parse_anaf_header(text+" trailing")==None
    elif target=="zip":
        try: result=inspect_fiscal_zip(raw)
        except ValueError: return
        assert result["sha256"]==hashlib.sha256(raw).hexdigest()
        assert result["compressedBytes"]==len(raw)
        assert 1<=len(result["memberNames"])<=64
        assert len(set(result["memberNames"]))==len(result["memberNames"])
        assert 0<=result["declaredExpandedBytes"]<=32*1024*1024
        # Independent ZIP library reads accepted entries only, never extracts paths.
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            assert z.namelist()==result["memberNames"]
            assert sum(len(z.read(name)) for name in z.namelist())==result["declaredExpandedBytes"]
    elif target=="payment":
        result=MATCHER.match({"expected":EXPECTED,"response":decode(raw)})
        if result["status"]=="matched_success":
            evidence=result["observation"]
            assert evidence["amountMinor"]==evidence["depositedAmountMinor"]==EXPECTED["amountMinor"]
            assert evidence["currency"]==EXPECTED["currency"] and evidence["providerStatus"]==2
            assert evidence["requestedExternalOrderId"]==EXPECTED["externalOrderId"]
    elif target=="preflight":
        result=prepare_fiscal_source_candidate(decode(raw))
        assert result["status"] in ("blocked","candidate_only")
        if result["status"]=="candidate_only":
            c=result["candidate"]
            assert c["netAmountMinor"]+c["vatAmountMinor"]==c["grossAmountMinor"]
            assert 0<c["grossAmountMinor"]<=9007199254740991
            assert len(result["fingerprint"])==64
            assert prepare_fiscal_source_candidate(decode(raw))==result

def positive_controls():
    """Require valid seeds to reach the actual acceptance branches."""
    assert parse_strict_provider_json(CORPUS["json"][0].decode())=={}
    assert parse_anaf_header(CORPUS["header"][0].decode())=={"ExecutionStatus":"0","index_incarcare":"123"}
    assert inspect_fiscal_zip(CORPUS["zip"][0])["memberNames"]==["invoice.xml"]
    matched=MATCHER.match({"expected":EXPECTED,"response":decode(CORPUS["payment"][0])})
    assert matched["status"]=="matched_success" and matched["observation"]["depositedAmountMinor"]==1000
    result=prepare_fiscal_source_candidate(decode(CORPUS["preflight"][-1]))
    assert result["status"]=="candidate_only"
    c=result["candidate"]
    assert (c["netAmountMinor"],c["vatAmountMinor"],c["grossAmountMinor"])==(1000,210,1210)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--cases",type=int,default=20000)
    parser.add_argument("--seed",type=int,default=20261125)
    parser.add_argument("--target",choices=["all",*CORPUS],default="all")
    parser.add_argument("--replay-index",type=int)
    args=parser.parse_args()
    if not __debug__: parser.error("Assertions must remain enabled")
    if not 1<=args.cases<=1_000_000: parser.error("cases out of bounds")
    if args.replay_index is not None and not 0<=args.replay_index<args.cases: parser.error("replay index out of bounds")
    positive_controls()
    rng=random.Random(args.seed)
    targets=list(CORPUS) if args.target=="all" else [args.target]
    counts={t:0 for t in targets}
    # Test every seed as-is so corrupted-only fuzzing cannot miss baseline regressions.
    for t in targets:
        for raw in CORPUS[t]:
            check(t,raw)
    for index in range(args.cases):
        target=targets[index%len(targets)]
        seed=rng.choice(CORPUS[target])
        raw=rng.randbytes(rng.randrange(257)) if index%7==0 else mutate(rng,seed)
        if args.replay_index is not None and index!=args.replay_index: continue
        try:
            check(target,raw)
        except Exception:
            print(f"FAIL target={target} seed={args.seed} index={index} input_sha256={hashlib.sha256(raw).hexdigest()}",file=sys.stderr,flush=True)
            raise
        counts[target]+=1
    print(json.dumps({"seed":args.seed,"counts":counts,"mode":"deterministic-mutation-fuzz"},sort_keys=True))

if __name__=="__main__":
    main()

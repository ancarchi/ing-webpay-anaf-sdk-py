"""Inspect two independent wheel/sdist builds without extracting or executing them."""
from __future__ import annotations
import argparse
import base64
import csv
from email.parser import BytesParser
import hashlib
import io
import json
from pathlib import Path,PurePosixPath
import re
import stat
import sys
import tarfile
import tomllib
import zipfile
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.specifiers import SpecifierSet

ROOT=Path(__file__).resolve().parents[1]
MAX_FILE=8*1024*1024
MAX_TOTAL=32*1024*1024
MAX_MEMBERS=512
PROJECT=tomllib.loads((ROOT/"pyproject.toml").read_text())["project"]
DIST=PROJECT["name"].replace("-","_")
VERSION=PROJECT["version"]
DI=f"{DIST}-{VERSION}.dist-info"
SD=f"{DIST}-{VERSION}"
EI=f"src/{DIST}.egg-info"

def digest(data):return hashlib.sha256(data).hexdigest()
def safe_name(name):
    if not isinstance(name,str) or len(name)>512 or "\\" in name or ":" in name or any(ord(c)<32 or ord(c)>126 for c in name):
        raise ValueError("Unsafe archive member name")
    if any(x in ("",".","..") for x in name.split("/")):
        raise ValueError("Unsafe archive path")
    return name

def read_wheel(path):
    out={};total=0
    if path.stat().st_size>MAX_TOTAL:raise ValueError("Wheel exceeds limit")
    with zipfile.ZipFile(path) as z:
        members=z.infolist()
        if len(members)>MAX_MEMBERS:raise ValueError("Too many wheel members")
        seen=set()
        for entry in members:
            name=safe_name(entry.filename.rstrip("/") if entry.is_dir() else entry.filename)
            if name in seen:raise ValueError("Duplicate wheel member")
            seen.add(name)
            mode=entry.external_attr>>16
            if stat.S_IFMT(mode) not in (0,stat.S_IFREG,stat.S_IFDIR) or mode&0o7000 or entry.flag_bits&1:
                raise ValueError("Unsupported wheel member")
            if entry.is_dir():continue
            if mode&0o111:raise ValueError("Unexpected executable wheel member")
            total+=entry.file_size
            if entry.file_size>MAX_FILE or total>MAX_TOTAL:raise ValueError("Wheel expanded limit")
            data=z.read(entry)
            if len(data)!=entry.file_size:raise ValueError("Wheel size mismatch")
            out[name]=data
    return out

def read_sdist(path):
    out={};seen=set();total=0
    if path.stat().st_size>MAX_TOTAL:raise ValueError("Sdist exceeds limit")
    with tarfile.open(path,mode="r|gz") as tar:
        for entry in tar:
            if len(seen)>=MAX_MEMBERS:raise ValueError("Too many sdist members")
            name=safe_name(entry.name.rstrip("/") if entry.isdir() else entry.name)
            if name in seen or not (name==SD or name.startswith(SD+"/")):
                raise ValueError("Invalid sdist layout")
            seen.add(name)
            if entry.isdir():continue
            if not entry.isfile() or entry.mode&0o7111 or entry.size>MAX_FILE:
                raise ValueError("Unsupported sdist member")
            total+=entry.size
            if total>MAX_TOTAL:raise ValueError("Sdist expanded limit")
            stream=tar.extractfile(entry)
            if stream is None:raise ValueError("Missing sdist data")
            data=stream.read(MAX_FILE+1)
            if len(data)!=entry.size:raise ValueError("Sdist size mismatch")
            out[name.removeprefix(SD+"/")]=data
    return out

def metadata(data):
    msg=BytesParser().parsebytes(data)
    if msg["Name"]!=PROJECT["name"] or msg["Version"]!=VERSION:
        raise ValueError("Unexpected package metadata")
    if msg["Requires-Python"]!=PROJECT["requires-python"]:
        raise ValueError("Unexpected Python compatibility")
    if msg["License-Expression"]!=PROJECT["license"]:
        raise ValueError("Unexpected license expression")
    extras=PROJECT.get("optional-dependencies",{})
    declared=list(msg.get_all("Provides-Extra") or [])
    if len(declared)!=len(set(declared)) or set(declared)!=set(extras):
        raise ValueError("Unexpected package extras")
    expected=[Requirement(x) for x in PROJECT["dependencies"]]
    for extra,reqs in extras.items():
        for req in reqs:
            if ";" in req:raise ValueError("Review conditional project dependency before extending gate")
            expected.append(Requirement(req+'; extra == "'+extra+'"'))
    actual=[Requirement(x) for x in msg.get_all("Requires-Dist") or []]
    if len(actual)!=len(expected) or set(actual)!=set(expected):
        raise ValueError("Unexpected dependency name, version constraint, extra or marker")
    if set(msg.get_all("License-File") or [])!={"LICENSE","NOTICE"}:
        raise ValueError("Unexpected license file metadata")
    return {"name":msg["Name"],"version":msg["Version"],"requiresPython":msg["Requires-Python"],
            "requiresDist":sorted(str(x) for x in actual),"providesExtra":sorted(declared),"licenseExpression":msg["License-Expression"]}

def verify_record(files):
    name=DI+"/RECORD"
    rows=list(csv.reader(io.StringIO(files[name].decode("utf-8"),newline="")))
    seen=set()
    for row in rows:
        if len(row)!=3:raise ValueError("Invalid wheel RECORD row")
        path,hashvalue,size=row
        if path in seen or path not in files:raise ValueError("Unlisted or duplicated RECORD path")
        seen.add(path)
        if path==name:
            if hashvalue or size:raise ValueError("RECORD self-entry must be empty")
            continue
        data=files[path]
        expected="sha256="+base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        if hashvalue!=expected or size!=str(len(data)):raise ValueError("Wheel RECORD integrity mismatch")
    if seen!=set(files):raise ValueError("Incomplete RECORD")

def source_inventory():
    inv=json.loads((ROOT/"scripts/distribution-inventory.json").read_text())
    sources=inv["packageSources"];roots=inv["rootFiles"]
    if len(sources)!=len(set(sources)) or len(roots)!=len(set(roots)):raise ValueError("Duplicate reviewed inventory")
    current=sorted(str(p.relative_to(ROOT).as_posix()) for p in (ROOT/"src"/"ing_anaf_sdk").glob("*.py"))
    if sorted(sources)!=current:raise ValueError("Source inventory changed; explicitly review")
    result={}
    for path in sources+roots:
        safe_name(path);file=ROOT/path
        if file.is_symlink() or not file.is_file():raise ValueError("Missing or unsafe source path")
        result[path]=file.read_bytes()
    return sources,roots,result

def verify_pair(wheel,sdist):
    sources,roots,original=source_inventory()
    wf=read_wheel(wheel);sf=read_sdist(sdist)
    expected_wheel={p.removeprefix("src/"):original[p] for p in sources}
    generated={DI+"/"+n for n in ("METADATA","WHEEL","top_level.txt","RECORD")}
    license_paths={DI+"/licenses/"+n for n in ("LICENSE","NOTICE")}
    if set(wf)!=set(expected_wheel)|generated|license_paths:
        raise ValueError("Wheel member inventory differs from reviewed allowlist")
    for path,data in expected_wheel.items():
        if wf[path]!=data:raise ValueError("Wheel source differs from checkout")
    for name in ("LICENSE","NOTICE"):
        if wf[DI+"/licenses/"+name]!=original[name]:raise ValueError("Wheel notice differs")
    verify_record(wf)
    wheel_meta=metadata(wf[DI+"/METADATA"])
    wheel_info=BytesParser().parsebytes(wf[DI+"/WHEEL"])
    if wheel_info["Root-Is-Purelib"]!="true" or set(wheel_info.get_all("Tag") or [])!={"py3-none-any"}:
        raise ValueError("Unexpected wheel compatibility")
    if wf[DI+"/top_level.txt"].decode().strip()!="ing_anaf_sdk":
        raise ValueError("Unexpected wheel package root")
    generated_sdist={"PKG-INFO","setup.cfg"}|{EI+"/"+n for n in ("PKG-INFO","SOURCES.txt","dependency_links.txt","requires.txt","top_level.txt")}
    if set(sf)!=set(sources+roots)|generated_sdist:
        raise ValueError("Sdist member inventory differs from reviewed allowlist")
    for path,data in original.items():
        if sf[path]!=data:raise ValueError("Sdist source differs from checkout")
    if metadata(sf["PKG-INFO"])!=wheel_meta or metadata(sf[EI+"/PKG-INFO"])!=wheel_meta:
        raise ValueError("Wheel/sdist metadata differs")
    return {"wheelSha256":digest(wheel.read_bytes()),"sdistSha256":digest(sdist.read_bytes()),
            "wheelMembers":{k:digest(v) for k,v in sorted(wf.items())},
            "sdistMembers":{k:digest(v) for k,v in sorted(sf.items())},"metadata":wheel_meta}

def main():
    p=argparse.ArgumentParser()
    for flag in ("wheel-a","sdist-a","wheel-b","sdist-b","output"):
        p.add_argument("--"+flag,type=Path,required=True)
    a=p.parse_args()
    inputs=[a.wheel_a,a.sdist_a,a.wheel_b,a.sdist_b]
    if len({x.resolve() for x in inputs})!=4:p.error("Provide four distinct build artifacts")
    if a.output.exists():p.error("Use a fresh report path")
    first=verify_pair(a.wheel_a,a.sdist_a);second=verify_pair(a.wheel_b,a.sdist_b)
    raw_equal=first["wheelSha256"]==second["wheelSha256"] and first["sdistSha256"]==second["sdistSha256"]
    normalized_equal=all(first[k]==second[k] for k in ("wheelMembers","sdistMembers","metadata"))
    report={"passed":raw_equal and normalized_equal,"rawReproducible":raw_equal,"memberReproducible":normalized_equal,
            "first":first,"second":second,"scope":"archive/source/member integrity only; independent build provenance and consumer tests required"}
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with a.output.open("x",encoding="utf-8") as handle:json.dump(report,handle,indent=2,sort_keys=True)
    print(json.dumps({"passed":report["passed"],"rawReproducible":raw_equal,"memberReproducible":normalized_equal}))
    return 0 if report["passed"] else 1

if __name__=="__main__":
    sys.exit(main())

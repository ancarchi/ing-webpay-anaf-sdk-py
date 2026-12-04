"""Convert a reviewed pip resolution report into a platform-specific hash lock.

This script does not resolve, download, install or contact a package index.
Run pip's resolver separately in the intended clean target environment.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tomllib
from urllib.parse import urlsplit,unquote

ROOT=Path(__file__).resolve().parents[1]
NAME=re.compile(r"[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*")
VERSION=re.compile(r"[A-Za-z0-9][A-Za-z0-9.!+_-]{0,127}")
SHA=re.compile(r"[a-f0-9]{64}")
PROFILES={"runtime":(),"postgres":("postgres-test",),"quality":("quality-test",),"fuzz":("fuzz-test",),"full":("postgres-test","quality-test","fuzz-test"),"build":()}
ENV_KEYS=("implementation_name","implementation_version","os_name","platform_machine","platform_python_implementation","platform_release","platform_system","platform_version","python_full_version","python_version","sys_platform")

def canonical(name):
    if type(name) is not str or not NAME.fullmatch(name):
        raise ValueError("Invalid distribution name")
    return re.sub(r"[-_.]+","-",name).lower()

def roots(profile):
    project=tomllib.loads((ROOT/"pyproject.toml").read_text(encoding="utf-8"))
    requirements=list(project["build-system"]["requires"] if profile=="build" else project["project"]["dependencies"])
    if profile=="build":
        requirements.extend(["build>=1.2,<2","wheel>=0.45,<1","packaging>=24.2"])
    for extra in PROFILES[profile]:
        requirements.extend(project["project"]["optional-dependencies"][extra])
    # The reviewed pyproject uses simple unconditional named roots.
    result={}
    for req in requirements:
        match=re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[[A-Za-z0-9_,.-]+\])?(?:[<>=!~].*)?$",req)
        if not match or ";" in req or "@" in req:
            raise ValueError("Unsupported root requirement; review manifest")
        result[canonical(match[1])]=req
    return result

def resolve_report(report,profile):
    if type(report) is not dict or report.get("version")!="1" or type(report.get("install")) is not list:
        raise ValueError("Unsupported pip resolution report")
    env=report.get("environment")
    if type(env) is not dict or any(type(env.get(k)) is not str or not env[k] for k in ENV_KEYS):
        raise ValueError("Missing target environment")
    records={}
    requested=set()
    for item in report["install"]:
        if type(item) is not dict or item.get("is_direct") is not False or item.get("is_yanked") is not False:
            raise ValueError("Direct, yanked or malformed dependency")
        metadata=item["metadata"];name=canonical(metadata["name"]);version=metadata["version"]
        if type(version) is not str or not VERSION.fullmatch(version) or name in records:
            raise ValueError("Invalid or duplicated distribution")
        download=item["download_info"]
        url=urlsplit(download["url"])
        filename=unquote(url.path.rsplit("/",1)[-1])
        if url.scheme!="https" or url.hostname!="files.pythonhosted.org" or url.username is not None or url.password is not None or url.port not in (None,443) or url.query or url.fragment or not re.fullmatch(r"[A-Za-z0-9_.+-]+\.whl",filename):
            raise ValueError("Only reviewed official PyPI wheels are allowed")
        digest=download.get("archive_info",{}).get("hashes",{}).get("sha256")
        if type(digest) is not str or not SHA.fullmatch(digest):
            raise ValueError("Missing SHA-256 artifact hash")
        if type(item.get("requested")) is not bool:
            raise ValueError("Missing requested flag")
        if item["requested"]:requested.add(name)
        records[name]={"name":name,"version":version,"filename":filename,"sha256":digest,"url":download["url"]}
    expected=roots(profile)
    if requested!=set(expected) or not set(expected)<=set(records):
        raise ValueError("Resolved direct roots do not match the selected profile")
    return {"format":1,"profile":profile,"environment":{k:env[k] for k in ENV_KEYS},
            "roots":expected,"distributions":[records[k] for k in sorted(records)]}

def requirements(manifest):
    return "# Target-specific wheel lock; do not reuse on another platform.\n"+"\n".join(
        f"{row['name']}=={row['version']} --hash=sha256:{row['sha256']}" for row in manifest["distributions"])+"\n"

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--profile",choices=PROFILES,required=True)
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument("--print-roots",action="store_true")
    group.add_argument("--report",type=Path)
    p.add_argument("--output",type=Path)
    args=p.parse_args()
    if args.print_roots:
        print("\n".join(roots(args.profile).values()))
        return
    if args.output is None or args.output.exists():p.error("Use a fresh output directory")
    raw=args.report.read_bytes()
    if len(raw)>32*1024*1024:p.error("Resolution report exceeds bound")
    manifest=resolve_report(json.loads(raw),args.profile)
    manifest["reportSha256"]=hashlib.sha256(raw).hexdigest()
    manifest["pyprojectSha256"]=hashlib.sha256((ROOT/"pyproject.toml").read_bytes()).hexdigest()
    lock=requirements(manifest)
    manifest["requirementsSha256"]=hashlib.sha256(lock.encode()).hexdigest()
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/"requirements.txt").write_bytes(lock.encode())
    (args.output/"manifest.json").write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps({"profile":args.profile,"distributions":len(manifest["distributions"])}))

if __name__=="__main__":
    main()

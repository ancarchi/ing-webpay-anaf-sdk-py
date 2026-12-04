"""Inspect an exact installed dependency environment; consume external audit evidence.

No package installation, network lookup, dependency resolution or publication.
The input audit JSON must have been collected by an authorized local operator.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata as md
import json
from pathlib import Path
import platform
import re
import sys
from lock_dependencies import canonical,requirements,ROOT

def installed():
    result={}
    for d in md.distributions():
        name=canonical(d.metadata["Name"])
        if name in result:raise ValueError("Duplicate installed distribution")
        result[name]=d
    return result

def sha(data):return hashlib.sha256(data).hexdigest()

def license_inventory(d):
    files=[]
    for path in d.files or ():
        parts=path.parts
        base=path.name.lower()
        if not any(p.endswith(".dist-info") for p in parts):continue
        if not (base.startswith(("license","licence","copying","notice")) or "licenses" in parts):continue
        actual=d.locate_file(path)
        if not actual.is_file() or actual.is_symlink():continue
        if actual.stat().st_size>4*1024*1024:raise ValueError("License text exceeds bound")
        files.append({"path":str(path),"sha256":sha(actual.read_bytes())})
    return {"expression":d.metadata.get("License-Expression"),"metadataLicense":d.metadata.get("License"),
            "classifiers":list(d.metadata.get_all("Classifier") or []),"texts":sorted(files,key=lambda x:x["path"]),
            "missingTexts":not files}

def validate_audit(audit,expected):
    # pip-audit JSON, with no skipped packages or missing results accepted.
    if type(audit) is not dict or type(audit.get("dependencies")) is not list:
        raise ValueError("Missing pip-audit dependency results")
    seen={}
    for item in audit["dependencies"]:
        name=canonical(item["name"])
        if name in seen or type(item.get("version")) is not str or type(item.get("vulns")) is not list or "skip_reason" in item:
            raise ValueError("Incomplete advisory evidence")
        if name not in expected or item["version"]!=expected[name]:
            raise ValueError("Audit version or distribution differs from lock")
        seen[name]=item["vulns"]
    if set(seen)!=set(expected):raise ValueError("Audit inventory does not match lock")
    return seen

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--lock",type=Path,required=True)
    p.add_argument("--audit-json",type=Path,required=True)
    p.add_argument("--audit-exit",type=int,required=True)
    p.add_argument("--output",type=Path,required=True)
    # Bootstrap tools are not allowed to masquerade as audited dependencies.
    p.add_argument("--bootstrap",action="append",default=[],help="Explicit name==version excluded from this profile; audit separately")
    args=p.parse_args()
    if args.output.exists():p.error("Use a fresh output directory")
    m=json.loads((args.lock/"manifest.json").read_text())
    raw=(args.lock/"requirements.txt").read_bytes()
    if sha(raw)!=m["requirementsSha256"] or raw!=requirements(m).encode() or m["pyprojectSha256"]!=sha((ROOT/"pyproject.toml").read_bytes()):
        raise ValueError("Lock or project manifest changed")
    env=m["environment"]
    if (env["python_full_version"]!=platform.python_version() or env["implementation_name"]!=sys.implementation.name
        or env["sys_platform"]!=sys.platform or env["platform_machine"]!=platform.machine()):
        raise ValueError("Lock target does not match the installed environment")
    expected={row["name"]:row["version"] for row in m["distributions"]}
    if len(expected)!=len(m["distributions"]):raise ValueError("Duplicate lock entries")
    bootstrap={}
    for value in args.bootstrap:
        name,sep,version=value.partition("==")
        name=canonical(name)
        if not sep or not version or name in expected or name in bootstrap:raise ValueError("Invalid bootstrap exclusion")
        bootstrap[name]=version
    actual=installed()
    observed={name:d.version for name,d in actual.items()}
    if observed!={**expected,**bootstrap}:raise ValueError("Installed distribution set does not match lock plus explicit bootstrap")
    audit_raw=args.audit_json.read_bytes()
    audit=validate_audit(json.loads(audit_raw),expected)
    findings=sum(len(v) for v in audit.values())
    if args.audit_exit!=(1 if findings else 0):raise ValueError("Audit exit/result contradiction")
    rows=[]
    for item in m["distributions"]:
        name=item["name"];d=actual[name]
        rows.append({**item,"license":license_inventory(d),"requiresDist":list(d.requires or []),"advisories":audit[name]})
    output={"profile":m["profile"],"lockSha256":sha(raw),"auditSha256":sha(audit_raw),
            "advisoryCount":findings,"bootstrapExcluded":bootstrap,
            "missingLicenseTexts":[row["name"] for row in rows if row["license"]["missingTexts"]],
            "distributions":rows,"scope":"installed Python distributions; native/OS dependencies and excluded bootstrap not covered",
            "artifactHashScope":"hash from reviewed resolver report, not a fresh verification of installed wheel bytes"}
    # A complete dependency graph requires marker/extras-aware resolution.
    # This is an inventory SBOM; do not fabricate dependency relationships.
    components=[]
    for row in rows:
        name=row["name"];version=row["version"]
        component={"type":"library","name":name,"version":version,"bom-ref":f"pkg:pypi/{name}@{version}",
                   "purl":f"pkg:pypi/{name}@{version}","hashes":[{"alg":"SHA-256","content":row["sha256"]}]}
        expression=row["license"]["expression"]
        if expression:component["licenses"]=[{"expression":expression}]
        components.append(component)
    sbom={"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"components":components}
    args.output.mkdir(parents=True,exist_ok=False)
    for file,data in (("dependency-evidence.json",output),("sbom-inventory.cdx.json",sbom)):
        (args.output/file).write_text(json.dumps(data,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps({"advisoryCount":findings,"missingLicenseTexts":output["missingLicenseTexts"],"bootstrapExcluded":bootstrap}))
    return 1 if findings or output["missingLicenseTexts"] else 0

if __name__=="__main__":
    sys.exit(main())

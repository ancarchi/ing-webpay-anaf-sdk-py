"""Explicit local release acceptance: two clean offline builds and installed consumers.

Requires a reviewed wheelhouse, exact target locks, Git and a network-isolated
Linux verifier. Never publish artifacts or execute real provider requests.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv
from lock_dependencies import requirements,ROOT

def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda:file.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()

def run(command,*,cwd,env,timeout=600):
    return subprocess.run([str(x) for x in command],cwd=cwd,env=env,timeout=timeout,check=True,capture_output=True)

def git(*args):
    return subprocess.check_output(["git","-C",str(ROOT),*args],timeout=30)

def checked_lock(directory,profile,wheelhouse):
    manifest=json.loads((directory/"manifest.json").read_text())
    req=directory/"requirements.txt"
    if manifest["profile"]!=profile or sha(req)!=manifest["requirementsSha256"] or req.read_bytes()!=requirements(manifest).encode() or manifest["pyprojectSha256"]!=sha(ROOT/"pyproject.toml"):
        raise ValueError("Lock/profile mismatch")
    target=manifest["environment"]
    if (target["python_full_version"]!=platform.python_version() or target["implementation_name"]!=sys.implementation.name
        or target["sys_platform"]!=sys.platform or target["platform_machine"]!=platform.machine()):
        raise ValueError("Lock interpreter or platform mismatch")
    expected={}
    for row in manifest["distributions"]:
        filename=row["filename"]
        if filename!=Path(filename).name or not filename.endswith(".whl") or filename in expected:
            raise ValueError("Unsafe wheel manifest")
        path=wheelhouse/filename
        if not path.is_file() or path.is_symlink() or sha(path)!=row["sha256"]:raise ValueError("Wheelhouse artifact mismatch")
        expected[filename]=row["sha256"]
    return req,expected

def export(commit,destination):
    inv=json.loads((ROOT/"scripts/distribution-inventory.json").read_text())
    paths=inv["packageSources"]+inv["rootFiles"]
    listing=git("ls-tree","-r","-z",commit).split(b"\0")
    index={}
    for entry in listing:
        if not entry:continue
        meta,path=entry.split(b"\t",1)
        mode,kind,object_id=meta.decode().split()
        index[path.decode()]=(mode,kind,object_id)
    actual=sorted(p for p in index if p.startswith("src/ing_anaf_sdk/") and p.endswith(".py"))
    if sorted(inv["packageSources"])!=actual:raise ValueError("Pinned source inventory mismatch")
    for path in paths:
        mode,kind,object_id=index[path]
        if mode!="100644" or kind!="blob":raise ValueError("Unexpected source mode")
        data=git("cat-file","blob",object_id)
        if data!=(ROOT/path).read_bytes():raise ValueError("Checkout differs from pinned source")
        target=destination/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)

def environment(home,epoch):
    home.mkdir(parents=True,exist_ok=True)
    env={k:os.environ[k] for k in ("PATH","LANG","LC_ALL","SYSTEMROOT","WINDIR") if k in os.environ}
    env.update(HOME=str(home),PIP_CONFIG_FILE=os.devnull,PIP_NO_INDEX="1",PIP_DISABLE_PIP_VERSION_CHECK="1",
               PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1",PYTHONHASHSEED="0",SOURCE_DATE_EPOCH=epoch,TZ="UTC")
    return env

def python_in(path):
    venv.EnvBuilder(with_pip=True,clear=False).create(path)
    return path/"bin"/"python"

def install_lock(py,req,wheelhouse,env,cwd):
    run([py,"-m","pip","install","--no-index","--find-links",wheelhouse,"--require-hashes","--no-deps","--only-binary=:all:","-r",req],cwd=cwd,env=env)
    run([py,"-m","pip","check"],cwd=cwd,env=env)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--commit",required=True)
    for flag in ("build-lock","runtime-lock","wheelhouse","output"):
        p.add_argument("--"+flag,type=Path,required=True)
    a=p.parse_args()
    if not __debug__ or sys.platform!="linux":p.error("Linux and assertions required")
    commit=git("rev-parse","--verify",a.commit+"^{commit}").decode().strip()
    if a.commit!=commit or git("rev-parse","HEAD").decode().strip()!=commit or git("status","--porcelain","--untracked-files=all"):
        p.error("Use the full pinned commit in a clean checkout")
    output=a.output.resolve();wheelhouse=a.wheelhouse.resolve()
    if output.exists() or output.is_relative_to(ROOT):p.error("Use a new output directory outside checkout")
    build_req,bw=checked_lock(a.build_lock.resolve(),"build",wheelhouse)
    runtime_req,rw=checked_lock(a.runtime_lock.resolve(),"runtime",wheelhouse)
    bm=json.loads((a.build_lock.resolve()/"manifest.json").read_text())
    rm=json.loads((a.runtime_lock.resolve()/"manifest.json").read_text())
    by_name={row["name"]:row for row in bm["distributions"]}
    for row in rm["distributions"]:
        other=by_name.get(row["name"])
        if other is not None and other!=row:
            raise ValueError("Build and runtime locks disagree on a shared distribution")
    combined={**bw,**rw}
    if any(name in rw and rw[name]!=h for name,h in bw.items()):raise ValueError("Conflicting wheel hashes")
    actual={x.name for x in wheelhouse.iterdir()}
    if actual!=set(combined):raise ValueError("Wheelhouse must contain exactly the reviewed wheels")
    epoch=git("show","-s","--format=%ct",commit).decode().strip()
    output.mkdir(parents=True)
    report={"commit":commit,"python":sys.version,"epoch":epoch,"wheelHashes":combined,
            "buildLockSha256":sha(build_req),"runtimeLockSha256":sha(runtime_req),"passed":False,"builds":[]}
    def checkpoint():
        (output/"run.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    checkpoint()
    env=environment(output/"operator-home",epoch)
    try:
        run([sys.executable,"-I",ROOT/"scripts/check_public_content.py"],cwd=ROOT,env=env)
        for name in ("a","b"):
            with tempfile.TemporaryDirectory(prefix="sdk-build-") as tmp:
                work=Path(tmp);src=work/"source";src.mkdir()
                export(commit,src)
                benv=environment(work/"build-home",epoch)
                py=python_in(work/"build-env")
                install_lock(py,build_req,wheelhouse,benv,work)
                artifacts=output/name;artifacts.mkdir()
                run([py,"-m","build","--no-isolation","--outdir",artifacts,src],cwd=work,env=benv)
                wheels=list(artifacts.glob("*.whl"));sdists=list(artifacts.glob("*.tar.gz"))
                if len(wheels)!=1 or len(sdists)!=1:raise ValueError("Unexpected output artifacts")
                report["builds"].append({"name":name,"wheel":str(wheels[0]),"sdist":str(sdists[0]),"wheelSha256":sha(wheels[0]),"sdistSha256":sha(sdists[0])})
                checkpoint()
        one,two=report["builds"]
        with tempfile.TemporaryDirectory(prefix="sdk-inspector-") as tmp:
            work=Path(tmp);ienv=environment(work/"home",epoch)
            py=python_in(work/"env")
            install_lock(py,build_req,wheelhouse,ienv,work)
            run([py,ROOT/"scripts/verify_distribution.py","--wheel-a",one["wheel"],"--sdist-a",one["sdist"],"--wheel-b",two["wheel"],"--sdist-b",two["sdist"],"--output",output/"distribution.json"],cwd=ROOT,env=ienv)
        for build in report["builds"]:
            with tempfile.TemporaryDirectory(prefix="sdk-consumer-") as tmp:
                work=Path(tmp);cenv=environment(work/"consumer-home",epoch)
                py=python_in(work/"consumer-env")
                install_lock(py,runtime_req,wheelhouse,cenv,work)
                wheel=Path(build["wheel"])
                if sha(wheel)!=build["wheelSha256"]:raise ValueError("Wheel changed after verification")
                run([py,"-m","pip","install","--no-index","--no-deps",wheel],cwd=work,env=cenv)
                run([py,"-m","pip","check"],cwd=work,env=cenv)
                probe=work/"consumer_probe.py";shutil.copyfile(ROOT/"scripts/consumer_probe.py",probe)
                result=run([py,"-I",probe],cwd=work,env=cenv)
                build["wheelConsumer"]=json.loads(result.stdout)
                checkpoint()
            # Direct sdist install invokes the reviewed PEP 517 backend using
            # preinstalled locked build tools. No pip-managed build isolation.
            with tempfile.TemporaryDirectory(prefix="sdk-sdist-consumer-") as tmp:
                work=Path(tmp);cenv=environment(work/"home",epoch)
                py=python_in(work/"env")
                install_lock(py,build_req,wheelhouse,cenv,work)
                install_lock(py,runtime_req,wheelhouse,cenv,work)
                sdist=Path(build["sdist"])
                if sha(sdist)!=build["sdistSha256"]:raise ValueError("Sdist changed after verification")
                run([py,"-m","pip","install","--no-index","--no-deps","--no-build-isolation","--no-cache-dir",sdist],cwd=work,env=cenv)
                run([py,"-m","pip","check"],cwd=work,env=cenv)
                probe=work/"consumer_probe.py";shutil.copyfile(ROOT/"scripts/consumer_probe.py",probe)
                result=run([py,"-I",probe],cwd=work,env=cenv)
                build["sdistConsumer"]=json.loads(result.stdout)
                checkpoint()
        report["passed"]=True
        checkpoint()
        return 0
    except (Exception,KeyboardInterrupt) as exc:
        report["failureType"]=type(exc).__name__;checkpoint()
        raise

if __name__=="__main__":
    sys.exit(main())

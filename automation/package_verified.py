"""Prepare a clean reviewable TaskFlow distribution and verify untouched inputs."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import zipfile
from taskflow_gateway import ROOT

EXCLUDED={".git","bin","obj",".vs",".idea",".runtime",".local",".gh-cache",".gh-config",".local-nuget",".nuget-packages","__pycache__","artifacts","testresults",".venv","node_modules",".pytest_cache",".mypy_cache",".ruff_cache"}
def digest(path):
    value=hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            value.update(chunk)
    return value.hexdigest()

def permitted(path):
    parts=tuple(part.casefold() for part in path.parts)
    if parts and parts[0]=="screenshots": return False  # Unverified historical terminal images from the original gateway.
    if parts and parts[0]=="verification" and path.suffix.lower() in {".py",".ps1"}: return False  # Session orchestration, not a public entry point.
    if any(x in EXCLUDED for x in parts): return False
    if path.name.casefold().startswith(".env") and not path.name.casefold().endswith(".example"): return False
    if path.suffix.lower() in {".zip",".pfx",".p12",".key",".pem",".coverage",".pyc",".user",".suo",".bak",".orig",".tmp"}: return False
    if "/".join(parts)=="kubernetes/secrets.yaml": return False
    return True

def distribution_files(root):
    """Prune generated trees and reject links before reading any source bytes."""
    files=[]
    for base,dirs,names in os.walk(root,followlinks=False):
        allowed=[]
        for name in sorted(dirs):
            path=Path(base)/name
            if not permitted(path.relative_to(root)):continue
            if path.is_symlink() or path.is_junction():
                raise RuntimeError("Linked directory in distribution: "+str(path))
            allowed.append(name)
        dirs[:]=allowed
        for name in sorted(names):
            path=Path(base)/name
            if not permitted(path.relative_to(root)):continue
            if path.is_symlink():raise RuntimeError("Linked file in distribution: "+str(path))
            files.append(path)
    return sorted(files)

def create_archive(staged,target):
    """Publish once and check every payload against the in-archive SHA-256 manifest."""
    files=[p for p in distribution_files(staged) if p!=staged/"verification/package-manifest.json"]
    manifest=[dict(path=p.relative_to(staged).as_posix(),bytes=p.stat().st_size,sha256=digest(p)) for p in files]
    manifest_path=staged/"verification/package-manifest.json"
    manifest_path.parent.mkdir(parents=True,exist_ok=True)
    manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    files.append(manifest_path)
    with zipfile.ZipFile(target,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for path in sorted(files):archive.write(path,path.relative_to(staged.parent))
    with zipfile.ZipFile(target) as archive:
        names=archive.namelist()
        if archive.testzip() is not None or len(names)!=len(files) or len({n.casefold() for n in names})!=len(names):
            raise RuntimeError("ZIP checksum or member inventory verification failed")
        for item in manifest:
            payload=archive.read(staged.name+"/"+item["path"])
            if len(payload)!=item["bytes"] or hashlib.sha256(payload).hexdigest()!=item["sha256"]:
                raise RuntimeError("ZIP manifest mismatch: "+item["path"])
    return len(files)

def main():
    parser=argparse.ArgumentParser(description="Create a clean TaskFlow source distribution")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    target=args.output.resolve()
    if target.exists():raise RuntimeError("Output already exists")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="taskflow-package-") as temp:
        staged=Path(temp)/"TaskFlow"
        staged.mkdir()
        for source in distribution_files(ROOT):
            if source==target:continue
            dest=staged/source.relative_to(ROOT)
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(source,dest)
        target.parent.mkdir(parents=True,exist_ok=True)
        count=create_archive(staged,target)
    print(json.dumps(dict(path=str(target),files=count,sha256=digest(target))))

if __name__=="__main__":main()

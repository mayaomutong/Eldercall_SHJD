"""Preserve the installed runtime distributions' license files in the desktop bundle."""
import importlib.metadata
import argparse
from pathlib import Path
import re
import shutil

root=Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("--bundle", type=Path, default=root/"dist/CommunityButler")
destination=parser.parse_args().bundle/"ThirdPartyLicenses"
destination.mkdir(parents=True,exist_ok=True)
for name in ("使用与更新指南.md", "第三方组件与模型.md", "v0.1.1修复说明.md", "v0.1.2修复说明.md", "v0.1.3更新说明.md"):
    shutil.copyfile(root/"docs"/name, destination.parent/name)
manifest=[]
for line in (root/"requirements.lock").read_text(encoding="utf-8").splitlines():
    match=re.match(r"^([A-Za-z0-9_.-]+)==([^\s]+)",line)
    if not match:continue
    name,version=match.groups()
    distribution=importlib.metadata.distribution(name)
    target=destination/name
    target.mkdir(exist_ok=True)
    copied=0
    for file in distribution.files or []:
        filename=str(file)
        if "license" in file.name.lower() or "copying" in file.name.lower() or "/licenses/" in filename.replace("\\","/"):
            source=Path(distribution.locate_file(file))
            if source.is_file():
                # Keep names unique without preserving paths outside the bundle.
                output=target/filename.replace("/","_").replace("\\","_").replace("..","_")
                shutil.copyfile(source,output)
                copied+=1
    info=distribution.metadata
    note=f"{name} {version}\nProject: {info.get('Home-page','')}\nLicense: {info.get('License-Expression') or info.get('License','See distribution license files')}\n"
    (target/"NOTICE.txt").write_text(note,encoding="utf-8")
    manifest.append(f"{name}=={version}: {copied} license files")
(destination/"INDEX.txt").write_text("\n".join(manifest),encoding="utf-8")
print(f"Preserved license files for {len(manifest)} runtime distributions.")

"""Install a pinned CPU inference runtime and an official Qwen GGUF model."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path
from download_models import download

ASSETS = [
    ("https://github.com/ggml-org/llama.cpp/releases/download/b12064/llama-b12064-bin-win-cpu-x64.zip", "c1ced7358438e19c2af6debefe188280ba39ac0242352719cd30d931ca8eec73"),
    ("https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf", "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"),
]


def install(destination):
    destination.mkdir(parents=True, exist_ok=True)
    for url, wanted in ASSETS:
        target = destination / url.rsplit("/", 1)[-1]
        print(f"Preparing {target.name}", flush=True)
        if not target.exists():
            download(url, target)
        with target.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != wanted:
            raise ValueError(f"Checksum mismatch: {target}")
        if target.suffix == ".zip":
            root = (destination / "bin").resolve()
            with zipfile.ZipFile(target) as archive:
                for member in archive.infolist():
                    if not (root / member.filename).resolve().is_relative_to(root):
                        raise ValueError("Invalid archive path")
                archive.extractall(root)
    (destination / "manifest.json").write_text(json.dumps(ASSETS, indent=2), encoding="utf-8")
    print(f"Local language model ready: {destination}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", type=Path, required=True)
    install(parser.parse_args().destination)

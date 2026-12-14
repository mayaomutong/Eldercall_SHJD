"""Download published sherpa-onnx models. No microphone or personal data is used."""
import argparse
import hashlib
import json
import re
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
SHANGHAI = ("asr-models", "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2", None)
FRONTEND_MODELS = [
    ("asr-models", "silero_vad.onnx", None),
    ("speech-enhancement-models", "gtcrn_simple.onnx", None),
]
MODELS = [
    ("asr-models", "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2", "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e"),
    ("speaker-recongition-models", "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx", None),
    ("speaker-segmentation-models", "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2", None),
    ("tts-models", "vits-melo-tts-zh_en.tar.bz2", None),
    *FRONTEND_MODELS,
]

CHUNK_SIZE = 1024 * 1024


def response_bounds(response, part, offset):
    """Return the response end and archive size. Validate before appending anything."""
    length = int(response.headers["Content-Length"]) if "Content-Length" in response.headers else None
    if response.status == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if not match:
            raise OSError("Missing or invalid Content-Range; partial file kept")
        start, end, total = map(int, match.groups())
        if start != offset or not start <= end < total or (length is not None and length != end - start + 1):
            raise OSError("The server returned a different byte range; partial file kept")
        return end + 1, total

    if response.status != 200 or (length is not None and length < offset):
        raise OSError("The server returned an unexpected response; partial file kept")
    if offset:
        # Some intermediaries return the full file in response to a Range request.
        print("Server returned the full file. Checking the saved prefix before appending.", flush=True)
        with part.open("rb") as prior:
            remaining = offset
            while remaining:
                chunk = response.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    raise OSError("Download ended while checking the saved prefix; partial file kept")
                if chunk != prior.read(len(chunk)):
                    raise OSError("The server file differs from the saved prefix; partial file kept")
                remaining -= len(chunk)
    return length, length


def download(url, target):
    part = target.with_suffix(target.suffix + ".part")
    for attempt in range(3):
        offset = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": "CommunityButler/0.1", "Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
            print(f"Resuming at {offset/1048576:.1f} MiB", flush=True)
        try:
            request = urllib.request.Request(url, headers=headers)
            try:
                response = urllib.request.urlopen(request, timeout=90)
            except urllib.error.HTTPError as error:
                with error:
                    if error.code == 416 and offset and error.headers.get("Content-Range") == f"bytes */{offset}":
                        part.replace(target)
                        return
                raise
            with response:
                end, total = response_bounds(response, part, offset)
                size, last = offset, time.monotonic()
                with part.open("ab") as output:
                    if output.tell() != offset:
                        raise OSError("Partial file changed during download; rerun with one installer")
                    while chunk := response.read(CHUNK_SIZE):
                        if end is not None and size + len(chunk) > end:
                            raise OSError("Response exceeded the declared size; partial file kept")
                        output.write(chunk)
                        size += len(chunk)
                        if time.monotonic() - last > 5:
                            goal = f" / {total/1048576:.0f}" if total is not None else ""
                            print(f"  {size/1048576:.0f}{goal} MiB", flush=True)
                            last = time.monotonic()
            if total is not None and size != total:
                raise OSError(f"Incomplete download: saved {size} of {total} bytes; partial file kept")
            part.replace(target)
            return
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2)


def install(destination, tts_only=False, shanghai_only=False, frontend_only=False):
    destination.mkdir(parents=True, exist_ok=True)
    manifest_file = destination / "download-manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.exists() else {}
    selected = [SHANGHAI] if shanghai_only else FRONTEND_MODELS if frontend_only else MODELS
    for tag, name, wanted in selected:
        if tts_only and tag != "tts-models":
            continue
        archive = destination / name
        print(f"Preparing {name}", flush=True)
        if not archive.exists():
            download(BASE + tag + "/" + name, archive)
        digest = hashlib.file_digest(archive.open("rb"), "sha256").hexdigest()
        if wanted and digest != wanted:
            raise ValueError(f"Checksum mismatch: {name}; remove only this downloaded file and retry")
        if name.endswith(".tar.bz2"):
            with tarfile.open(archive) as bundle:
                bundle.extractall(destination, filter="data")
        manifest[name] = {"url": BASE + tag + "/" + name, "sha256": digest}
    (destination / "download-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Models ready: {destination.resolve()}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", type=Path, required=True)
    variant = parser.add_mutually_exclusive_group()
    variant.add_argument("--tts-only", action="store_true")
    variant.add_argument("--shanghai-asr", action="store_true", help="Download the optional Wu ASR model only")
    variant.add_argument("--frontend-only", action="store_true", help="Download Silero VAD + GTCRN denoiser only (~2.3 MB)")
    args = parser.parse_args()
    install(args.destination, args.tts_only, args.shanghai_asr, args.frontend_only)

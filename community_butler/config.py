from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from platformdirs import user_data_dir


def home(*, create=True) -> Path:
    # Keep the same directory when launched inside or outside a packaged desktop host.
    default = Path.home() / "CommunityButlerData" if os.name == "nt" else Path(user_data_dir("CommunityButler", appauthor=False))
    path = Path(os.environ.get("BUTLER_HOME", str(default)))
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def settings() -> dict:
    base = {
        "host": "127.0.0.1", "port": 8765,
        "models_dir": str(home() / "models"),
        "speaker_threshold": 0.62, "speaker_margin": 0.12,
        "greeting_seconds": 1800, "reminder_seconds": 1800,
        "threads": 4, "tts_speaker": 0, "tts_speed": 0.92,
        "vad_threshold": 0.48, "noise_suppression": True, "barge_in": True,
        "guardian_pin": "1234",
        "voice_clone_url": "", "voice_clone_api_key": "",
        "llm_url": "", "llm_model": "local", "llm_api_key": "",
        "llm_executable": "", "llm_file": "",
        "tls_cert": "", "tls_key": "",
    }
    # Local machine overrides only for the shared synthetic workspace.
    override = Path(__file__).resolve().parents[1] / ".runtime" / "life-local.json"
    if (home() / "local-test-identities").is_file() and override.is_file():
        try:
            local = json.loads(override.read_text(encoding="utf-8"))
            if isinstance(local, dict):
                base.update({key: value for key, value in local.items() if key.startswith("life_")})
        except (OSError, ValueError):
            pass
    file = home() / "server.json"
    if file.exists():
        base.update(json.loads(file.read_text(encoding="utf-8")))
    return base


def resolve_models_dir(explicit: str | Path | None = None) -> Path:
    """Locate the speech models directory across standalone and shared-test workspaces."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    try:
        configured = settings().get("models_dir")
        if configured:
            candidates.append(Path(configured))
    except Exception:
        pass
    base = home(create=False)
    candidates.extend([
        base / "models",
        base.parent / "models",
        (Path.home() / "CommunityButlerData" / "models") if os.name == "nt" else Path(user_data_dir("CommunityButler", appauthor=False)) / "models",
    ])
    for path in candidates:
        if path.is_dir() and any(path.glob("*.onnx")):
            return path
    for path in candidates:
        if path.is_dir():
            return path
    return candidates[0]


def save_settings(values: dict) -> None:
    file = home() / "server.json"
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(file)


def local_connection(config):
    host = config["host"]
    if host in ("0.0.0.0", "::"):
        host = "localhost"
    elif ":" in host:
        host = f"[{host}]"
    tls = config["tls_cert"] if config["tls_cert"] and config["tls_key"] else ""
    return f"{'https' if tls else 'http'}://{host}:{config['port']}", tls


def chat_endpoint(url: str, api_key: str = "") -> tuple[str, bool]:
    url = url.strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("AI API 地址需要包含 http:// 或 https:// 和主机名。")
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise ValueError("请在独立字段填写 AI API Key。API 地址不能包含凭据、查询参数或片段。")
    local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if api_key and parsed.scheme != "https" and not local:
        raise ValueError("携带 API Key 的远程 AI API 地址必须使用 HTTPS。")
    return (url if url.endswith("/chat/completions") else url + "/chat/completions"), local


def validate_server_url(url: str) -> str:
    from urllib.parse import urlparse
    parsed = urlparse(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("服务器地址不能包含凭据、查询参数或片段")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("请输入完整的 http:// 或 https:// 服务器地址")
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("远程终端必须使用 HTTPS；HTTP 只用于本机测试")
    return url.rstrip("/")

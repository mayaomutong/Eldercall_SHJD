"""Local structured conversation & voice diagnostics logger for iterative improvement.

Stores logs strictly inside the user's local runtime data directory
(``<BUTLER_HOME>/conversation_logs/``), never inside the source repository.
Each day produces:
- ``YYYY-MM-DD.jsonl``: machine-readable per-turn records (transcript, speaker, intent, reply, timings)
- ``YYYY-MM-DD.md``:    human-readable conversation transcript for quick review & prompt/rule iteration
- ``terminal-YYYY-MM-DD.jsonl``: terminal audio / barge-in diagnostic events
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from .config import home

log = logging.getLogger(__name__)


class ConversationLogger:
    """Thread-safe local conversation log writer (JSONL + readable Markdown)."""

    def __init__(self, directory: str | Path | None = None):
        self._explicit = Path(directory) if directory else None
        self._lock = threading.Lock()

    @property
    def directory(self) -> Path:
        root = self._explicit or (home() / "conversation_logs")
        root.mkdir(parents=True, exist_ok=True)
        return root

    def log_turn(
        self,
        *,
        device: str,
        session_id: str,
        transcript: str,
        reply: str,
        speaker: dict | None = None,
        action: dict | None = None,
        timings: dict | None = None,
        alone: bool = True,
        denoised: bool = False,
        daily_chat: bool = False,
    ) -> None:
        if not transcript and not reply:
            return
        now = time.time()
        dt = datetime.fromtimestamp(now)
        day = dt.strftime("%Y-%m-%d")
        stamp = dt.strftime("%H:%M:%S")
        record = {
            "ts": round(now, 3),
            "time": dt.isoformat(timespec="seconds"),
            "device": device,
            "session_id": session_id,
            "transcript": transcript,
            "reply": reply,
            "speaker": speaker or {},
            "action": action or {},
            "timings": timings or {},
            "alone": alone,
            "denoised": denoised,
            "daily_chat": daily_chat,
        }
        spk_name = (speaker or {}).get("name") or (speaker or {}).get("status") or "未知"
        act_kind = (action or {}).get("kind") or ("chat" if reply else "listen")
        act_src = (action or {}).get("source") or ""
        total_ms = int(round((timings or {}).get("total_ms", 0)))
        tag = f"{act_kind}/{act_src}" if act_src else act_kind

        md_lines = [
            f"### [{stamp}] {device} · 说话人：{spk_name} · 意图：`{tag}` · 耗时 `{total_ms}ms`",
            f"- **用户**：{transcript or '（未识别出文字）'}",
        ]
        if reply:
            md_lines.append(f"- **小刘**：{reply}")
        md_lines.append("")

        try:
            with self._lock:
                folder = self.directory
                with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as jf:
                    jf.write(json.dumps(record, ensure_ascii=False) + "\n")
                md_path = folder / f"{day}.md"
                is_new = not md_path.exists()
                with md_path.open("a", encoding="utf-8") as mf:
                    if is_new:
                        mf.write(f"# 本地对话记录 · {day}\n\n")
                    mf.write("\n".join(md_lines) + "\n")
        except OSError:
            log.debug("Could not write local conversation log", exc_info=True)

    def log_terminal_event(self, event_type: str, detail: dict | None = None) -> None:
        now = time.time()
        dt = datetime.fromtimestamp(now)
        day = dt.strftime("%Y-%m-%d")
        record = {
            "ts": round(now, 3),
            "time": dt.isoformat(timespec="seconds"),
            "event": event_type,
            "detail": detail or {},
        }
        try:
            with self._lock:
                folder = self.directory
                with (folder / f"terminal-{day}.jsonl").open("a", encoding="utf-8") as jf:
                    jf.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            log.debug("Could not write terminal diagnostic log", exc_info=True)

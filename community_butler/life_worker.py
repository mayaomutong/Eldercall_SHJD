"""Keep optional graph ingestion outside the speech process."""
from pathlib import Path
import os
import subprocess
import sys
import threading
import sqlite3
from contextlib import closing
from datetime import datetime
from .life import ZONE


class LifeWorker(threading.Thread):
    def __init__(self, directory):
        super().__init__(name="life-index", daemon=True)
        self.directory = Path(directory).resolve()
        self.stopping = threading.Event()

    def pending(self):
        today = datetime.now(ZONE).date().isoformat()
        for file in [self.directory / "community.sqlite3", *(self.directory / "communities").glob("*.sqlite3")]:
            if not file.is_file():
                continue
            with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                if db.execute("SELECT 1 FROM life_dirty LIMIT 1").fetchone():
                    return True
                if not db.execute("SELECT 1 FROM meta WHERE key='life_index_day' AND value=?", (today,)).fetchone():
                    return True
        return False

    def run(self):
        while not self.stopping.is_set():
            try:
                if not self.pending():
                    self.stopping.wait(10)
                    continue
                with subprocess.Popen(
                    [sys.executable, "-m", "community_butler.life_sync"],
                    cwd=Path(__file__).resolve().parents[1],
                    env={**os.environ, "BUTLER_HOME": str(self.directory), "PYTHONUTF8": "1"},
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ) as child:
                    while child.poll() is None and not self.stopping.wait(1):
                        pass
                    if self.stopping.is_set():
                        # Unfinished projections keep their dirty markers.
                        try:
                            child.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            child.terminate()
                        return
                    if child.returncode == 0:
                        self.stopping.wait(10)
                        continue
            except (OSError, sqlite3.Error) as exc:
                import logging
                logging.getLogger(__name__).warning("图谱进程未启动 %s", type(exc).__name__)
            self.stopping.wait(60)

    def close(self):
        self.stopping.set()
        self.join(timeout=5)

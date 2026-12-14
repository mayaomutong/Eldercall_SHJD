from __future__ import annotations

import os
import subprocess
import sys
import time

import httpx

from .client import API
from .config import home, local_connection, settings
from .credentials import local_device_key


def backend_ready():
    endpoint, certificate = local_connection(settings())
    try:
        api = API(endpoint, token=local_device_key("operations"), ca_file=certificate)
        return api.call("GET", "/auth/session", timeout=1)["role"] == "operations"
    except (OSError, ValueError, RuntimeError, httpx.RequestError):
        return False


def run_demo():
    command = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "community_butler"]
    launch_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    processes = []
    try:
        if not backend_ready():
            log = home() / "server.log"
            with log.open("a", encoding="utf-8") as stream:
                service = subprocess.Popen([*command, "server"], creationflags=launch_flags,
                                           stdout=stream, stderr=subprocess.STDOUT)
            processes.append(service)
            deadline = time.monotonic() + 30
            while service.poll() is None and time.monotonic() < deadline:
                if backend_ready():
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError(f"共享后台未能启动。请查看日志：{log}")
        clients = []
        for mode in ("operations", "desktop", "care", "terminal"):
            process = subprocess.Popen([*command, mode], creationflags=launch_flags)
            clients.append(process)
            processes.append(process)
        for client in clients:
            client.wait()
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=4)
    return 0

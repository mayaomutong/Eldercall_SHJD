from __future__ import annotations

import json
import os
import re
import ssl
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from .config import home, validate_server_url


class API:
    def __init__(self, url, token="", ca_file="", *, ca_pem=""):
        self.url = validate_server_url(url)
        self.token = token
        self.ca_file, self.ca_pem = ca_file, ca_pem
        self.verify = ssl.create_default_context(
            cafile=str(ca_file) if ca_file else None, cadata=ca_pem or None
        ) if ca_file or ca_pem else True
        self._client = None
        self._client_lock = threading.Lock()

    def _session(self):
        with self._client_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.Client(
                    verify=self.verify,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=30),
                )
            return self._client

    def close(self):
        with self._client_lock:
            if self._client is not None and not self._client.is_closed:
                self._client.close()
            self._client = None

    def public_certificate(self):
        if self.ca_pem or not self.ca_file:
            return self.ca_pem
        blocks = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
                            Path(self.ca_file).read_text(encoding="ascii"), re.S)
        if not blocks:
            raise ValueError("没有找到可用的公开证书。")
        return "\n".join(blocks)

    def call(self, method, path, data=None, timeout=12):
        headers = {"Authorization": "Bearer " + self.token} if self.token else {}
        client = self._session()
        try:
            response = client.request(method, self.url + path, json=data, headers=headers, timeout=timeout)
        except httpx.RemoteProtocolError:
            # Server closed an idle keep-alive socket; retry once on a fresh connection.
            self.close()
            response = self._session().request(method, self.url + path, json=data, headers=headers, timeout=timeout)
        if not response.is_success:
            try:
                detail = response.json().get("detail", "请求失败")
            except ValueError:
                detail = "服务器返回无效响应"
            raise RuntimeError(f"{response.status_code} · {detail}")
        return response.json()


def load_device(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("家庭端配置格式不正确")
    for key in ("server_url", "device_id", "token", "location"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise ValueError(f"设备配置缺少 {key}")
    validate_server_url(config["server_url"])
    if config.get("ca_file"):
        ca = Path(config["ca_file"])
        config["ca_file"] = str(ca if ca.is_absolute() else Path(path).resolve().parent / ca)
    return config


def saved_devices():
    devices = []
    for path in sorted((home(create=False) / "devices").glob("*.device.json")):
        try:
            devices.append(load_device(path))
        except (OSError, ValueError, TypeError):
            continue
    return sorted(devices, key=lambda device: (device.get("name") or device["location"], device["location"]))


def save_device(device, server_url, ca_pem=""):
    device_id = device["device_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", device_id):
        raise ValueError("家庭端登记无效")
    config = {**device, "server_url": validate_server_url(server_url), "protocol": 1}
    if ca_pem:
        config["ca_pem"] = ca_pem
    directory = home() / "devices"
    directory.mkdir(exist_ok=True)
    path = directory / f"{device_id}.device.json"
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(config, output, ensure_ascii=False)
            output.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

"""
Data transfers into the users' folders:
- resumable chunked uploads from the browser (files of any size, resume after an interruption);
- import from a public http(s)/ftp URL, downloaded by the server in the background.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

PART = ".onair-part"          # suffix of incomplete files (hidden in the file browser)


class Uploads:
    def __init__(self, state: Path):
        self.dir = state / "uploads"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def _meta(self, uid: str) -> Path:
        return self.dir / f"{uid}.json"

    def init(self, owner: str, target: Path, size: int) -> dict:
        uid = hashlib.sha256(f"{owner}|{target}|{size}".encode()).hexdigest()[:24]
        part = target.with_name(target.name + PART)
        if target.exists() and target.stat().st_size == size and not part.exists():
            return {"id": uid, "offset": size, "done": True}
        target.parent.mkdir(parents=True, exist_ok=True)
        meta = {"id": uid, "owner": owner, "target": str(target), "size": size, "created": time.time()}
        self._meta(uid).write_text(json.dumps(meta))
        offset = part.stat().st_size if part.exists() else 0
        return {"id": uid, "offset": offset, "done": False}

    def get(self, uid: str, owner: str) -> dict | None:
        f = self._meta(uid)
        if not f.exists():
            return None
        m = json.loads(f.read_text())
        return m if m["owner"] == owner else None

    def offset(self, m: dict) -> int:
        part = Path(m["target"] + PART)
        return part.stat().st_size if part.exists() else 0

    async def append(self, m: dict, offset: int, stream) -> dict:
        part = Path(m["target"] + PART)
        current = part.stat().st_size if part.exists() else 0
        if offset != current:
            return {"offset": current, "conflict": True}
        written = 0
        with open(part, "ab") as fh:
            async for chunk in stream:
                written += len(chunk)
                if current + written > m["size"]:
                    raise ValueError("more data than the declared size")
                fh.write(chunk)
        new = current + written
        if new == m["size"]:
            part.replace(m["target"])
            self._meta(m["id"]).unlink(missing_ok=True)
            return {"offset": new, "done": True}
        return {"offset": new, "done": False}


# ── import from URL ──────────────────────────────────────────────────────────
def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def check_url(url: str) -> str:
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https", "ftp") or not u.hostname:
        raise ValueError("only http, https and ftp links are accepted")
    if not _public_host(u.hostname):
        raise ValueError("this address is not reachable from the server (private or local network)")
    return u.geturl()


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)                      # a redirect cannot lead to the internal network
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Imports:
    def __init__(self, state: Path):
        self.file = state / "imports.json"
        self.items: list[dict] = json.loads(self.file.read_text()) if self.file.exists() else []
        for it in self.items:
            if it["status"] == "downloading":
                it["status"] = "interrupted"
        self.lock = threading.Lock()

    def _save(self):
        with self.lock:
            self.file.write_text(json.dumps(self.items[-500:], indent=1))

    def list(self, owner: str | None) -> list[dict]:
        return [i for i in reversed(self.items) if owner is None or i["owner"] == owner]

    def start(self, owner: str, url: str, dest: Path, max_bytes: int) -> dict:
        url = check_url(url)
        name = Path(urllib.parse.urlparse(url).path).name or "download"
        it = {"id": hashlib.sha1(f"{owner}{url}{time.time()}".encode()).hexdigest()[:12], "owner": owner, "url": url,
              "target": str(dest / name), "status": "downloading", "bytes": 0, "created": time.time()}
        self.items.append(it)
        self._save()
        threading.Thread(target=self._run, args=(it, max_bytes), daemon=True).start()
        return it

    def _run(self, it: dict, max_bytes: int):
        target = Path(it["target"])
        part = Path(it["target"] + PART)
        try:
            opener = urllib.request.build_opener(_SafeRedirect)
            with opener.open(it["url"], timeout=60) as r, open(part, "wb") as fh:
                while True:
                    chunk = r.read(8 << 20)
                    if not chunk:
                        break
                    it["bytes"] += len(chunk)
                    if it["bytes"] > max_bytes:
                        raise ValueError("the file is larger than your free quota")
                    fh.write(chunk)
            part.replace(target)
            it["status"] = "done"
        except Exception as exc:  # noqa: BLE001 - shown to the user in the imports list
            part.unlink(missing_ok=True)
            it["status"], it["error"] = "error", str(exc)
        it["ended"] = time.time()
        self._save()

import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from messenger.auth import Auth, clean_name, clean_text
from messenger.icon import png
from messenger.store import Store, sniff_image

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_TEXT = 4000
MAX_UPLOAD = 32 * 1024 * 1024
PEER_IDLE = 45
LEAVE_GRACE = 12
TEXT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class State:
    def __init__(self) -> None:
        self.store: Store | None = None
        self.auth: Auth | None = None
        self.peers: dict[str, dict] = {}
        self.peers_lock = threading.Lock()
        self.port = 0
        self.firewall = "unknown"
        self.icons: dict[int, bytes] = {}
        self.downloads: dict[str, tuple[str, float]] = {}
        self.download_lock = threading.Lock()
        self.sweeper_started = False
        self.public_url = ""
        self.held_url = ""
        self.hold_external = False
        self.tunnel_status = "off"
        self.internet_up = False

    def configure(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(data_dir)
        self.auth = Auth(data_dir / "host.json")
        self.peers = {}
        self.icons = {}
        self.downloads = {}


STATE = State()


def cookie_header(token: str, clear: bool = False) -> str:
    if clear:
        return "lmse_token=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    return f"lmse_token={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"


def touch_peer(device_id: str, device_name: str, local: bool | None = None) -> None:
    joined = False
    with STATE.peers_lock:
        previous = STATE.peers.get(device_id)
        joined = previous is None
        if local is None:
            is_local = bool(previous.get("local")) if previous else False
        else:
            is_local = bool(local)
            if previous and previous.get("local") is False:
                is_local = False
        STATE.peers[device_id] = {
            "deviceId": device_id,
            "deviceName": device_name,
            "local": is_local,
            "seen": time.time(),
        }
    if joined and STATE.store is not None:
        name = device_name or "裝置"
        STATE.store.add_notice(device_id, name, f"{name} 已加入")
        print(f"[{name}] 已加入", flush=True)


def mark_leaving(device_id: str) -> None:
    with STATE.peers_lock:
        peer = STATE.peers.get(device_id)
        if peer is not None and peer.get("bye") is None:
            peer["bye"] = time.time()


def depart_now(device_id: str) -> None:
    with STATE.peers_lock:
        peer = STATE.peers.pop(device_id, None)
    if STATE.auth is not None:
        STATE.auth.release_host(device_id)
    if peer is None or STATE.store is None:
        return
    name = peer.get("deviceName") or "裝置"
    STATE.store.add_notice(device_id, name, f"{name} 已離開")
    print(f"[{name}] 已離開", flush=True)


def sweep_departures() -> None:
    while True:
        time.sleep(2)
        store = STATE.store
        if store is None:
            continue
        now = time.time()
        gone: list[dict] = []
        with STATE.peers_lock:
            for device_id, peer in list(STATE.peers.items()):
                bye = peer.get("bye")
                idle = now - peer["seen"]
                if (bye is not None and now - bye >= LEAVE_GRACE) or idle >= PEER_IDLE:
                    gone.append(dict(peer))
                    del STATE.peers[device_id]
        for peer in gone:
            if STATE.auth is not None:
                STATE.auth.release_host(peer["deviceId"])
            name = peer.get("deviceName") or "裝置"
            store.add_notice(peer["deviceId"], name, f"{name} 已離開")
            print(f"[{name}] 已離開", flush=True)


def online_peers() -> list[dict]:
    now = time.time()
    with STATE.peers_lock:
        fresh = [dict(item) for item in STATE.peers.values() if now - item["seen"] < 30]
    fresh.sort(key=lambda item: item["deviceName"])
    for item in fresh:
        item.pop("seen", None)
    return fresh


def share_targets(port: int) -> list[str]:
    from messenger.netinfo import page_urls

    lan = page_urls(port)
    if not STATE.internet_up:
        return lan
    public = (STATE.public_url or "").rstrip("/")
    if public and STATE.tunnel_status == "ready":
        urls = [public + "/"]
    elif STATE.hold_external and (STATE.held_url or "").strip():
        urls = [(STATE.held_url or "").rstrip("/") + "/"]
    else:
        return []
    for item in lan:
        if item not in urls:
            urls.append(item)
    return urls


def icon_bytes(size: int) -> bytes:
    cached = STATE.icons.get(size)
    if cached is not None:
        return cached
    blob = png(size)
    STATE.icons[size] = blob
    return blob


class Handler(BaseHTTPRequestHandler):
    server_version = "LMSE/0.1"
    protocol_version = "HTTP/1.1"

    def handle(self) -> None:
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            return

    def log_message(self, fmt: str, *args) -> None:
        path = urlsplit(self.path).path
        if path in ("/api/messages", "/api/heartbeat", "/api/peers") and self.command == "GET":
            return
        if path == "/api/heartbeat":
            return
        super().log_message(fmt, *args)

    def do_GET(self) -> None:
        try:
            self.route_get()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, TimeoutError):
            return

    def do_POST(self) -> None:
        try:
            self._preload_body()
            self.route_post()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, TimeoutError):
            return

    def route_get(self) -> None:
        path, query = self._target()
        if path == "/api/session":
            self._session()
            return
        if path == "/api/messages":
            self._poll(query)
            return
        if path == "/api/peers":
            self._peers()
            return
        if path == "/api/request":
            self._claim_request(query.get("id", ""))
            return
        if path == "/api/host-info":
            self._host_info()
            return
        if path == "/api/qr.svg":
            self._qr()
            return
        if path.startswith("/api/media/"):
            self._media(path.removeprefix("/api/media/"), query.get("ticket", ""))
            return
        if path == "/icon-192.png":
            self._bytes(200, icon_bytes(192), "image/png")
            return
        if path == "/icon-512.png":
            self._bytes(200, icon_bytes(512), "image/png")
            return
        if path in ("/", "/index.html"):
            self._static("index.html")
            return
        if path == "/host":
            self._redirect("/")
            return
        if path.startswith("/j/"):
            token = path.removeprefix("/j/")
            if re.fullmatch(r"[A-Za-z0-9_-]{8,32}", token):
                self._static("index.html")
                return
            self._json(404, {"error": "找不到"})
            return
        name = path.lstrip("/")
        if name and "/" not in name and "\\" not in name:
            self._static(name)
            return
        self._json(404, {"error": "找不到"})

    def route_post(self) -> None:
        path, _query = self._target()
        if path == "/api/pair":
            self._pair()
            return
        if path == "/api/join":
            self._join()
            return
        if path == "/api/local-session":
            self._local_session()
            return
        if path == "/api/become-host":
            self._become_host()
            return
        if path == "/api/messages":
            self._post_text()
            return
        if path == "/api/photos":
            self._post_photo()
            return
        if path == "/api/files":
            self._post_file()
            return
        if path.startswith("/api/media/") and path.endswith("/ticket"):
            self._media_ticket(path.removeprefix("/api/media/").removesuffix("/ticket").strip("/"))
            return
        if path == "/api/heartbeat":
            self._heartbeat()
            return
        if path == "/api/profile":
            self._profile()
            return
        if path == "/api/logout":
            self._logout()
            return
        if path == "/api/goodbye":
            self._goodbye()
            return
        if path == "/api/rotate-code":
            self._rotate()
            return
        if path == "/api/admit":
            self._admit()
            return
        self._json(404, {"error": "找不到"})

    def _target(self) -> tuple[str, dict[str, str]]:
        parsed = urlsplit(self.path)
        query: dict[str, str] = {}
        if parsed.query:
            for part in parsed.query.split("&"):
                if not part:
                    continue
                key, _, value = part.partition("=")
                query[unquote(key)] = unquote(value)
        return parsed.path, query

    def _cookies(self) -> dict[str, str]:
        found: dict[str, str] = {}
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            if "=" not in part:
                continue
            key, value = part.strip().split("=", 1)
            found[key] = value
        return found

    def _token(self) -> str:
        return self._cookies().get("lmse_token", "")

    def _client_ip(self) -> str:
        return self.client_address[0]

    def _localhost(self) -> bool:
        return self._client_ip() in ("127.0.0.1", "::1")

    def _require_session(self) -> dict | None:
        item = STATE.auth.session(self._token())
        if not item:
            self._json(401, {"error": "請重新配對"})
            return None
        touch_peer(item["deviceId"], item["deviceName"])
        return item

    def _read_json(self, limit: int = 64 * 1024) -> dict | None:
        try:
            raw = self._read_body(limit)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return None
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"error": "內容格式不對"})
            return None
        if not isinstance(data, dict):
            self._json(400, {"error": "內容格式不對"})
            return None
        return data

    def _preload_body(self) -> None:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._raw_body = b""
            self._body_error = None
            return
        try:
            length = int(raw_length)
        except ValueError:
            self._raw_body = b""
            self._body_error = "內容長度不對"
            self.close_connection = True
            return
        if length < 0 or length > MAX_UPLOAD:
            self._raw_body = b""
            self._body_error = "內容太大"
            self.close_connection = True
            return
        self._raw_body = self.rfile.read(length) if length else b""
        self._body_error = None

    def _read_body(self, limit: int) -> bytes:
        if getattr(self, "_body_error", None):
            raise ValueError(self._body_error)
        if hasattr(self, "_raw_body"):
            if len(self._raw_body) > limit:
                raise ValueError("內容太大")
            return self._raw_body
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ValueError("缺少內容長度")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("內容長度不對") from exc
        if length < 0 or length > limit:
            raise ValueError("內容太大")
        return self.rfile.read(length) if length else b""

    def _device(self, data: dict) -> tuple[str, str] | None:
        device_id = str(data.get("deviceId") or "")
        if not DEVICE_RE.fullmatch(device_id):
            self._json(400, {"error": "裝置識別不對"})
            return None
        return device_id, clean_name(str(data.get("deviceName") or ""))

    def _session(self) -> None:
        item = STATE.auth.session(self._token())
        if not item:
            self._json(401, {"error": "尚未配對"})
            return
        touch_peer(item["deviceId"], item["deviceName"])
        self._json(
            200,
            {
                "deviceId": item["deviceId"],
                "deviceName": item["deviceName"],
                "local": False,
                "host": STATE.auth.is_host(item),
            },
        )

    def _pair(self) -> None:
        data = self._read_json()
        if data is None:
            return
        device = self._device(data)
        if device is None:
            return
        verdict = STATE.auth.assess_code(self._client_ip(), str(data.get("code") or ""))
        if verdict != "ok":
            found = None
            remote = {"url": None, "done": self.headers.get("X-Lmse-Discover") == "1"}
            code = str(data.get("code") or "").strip()
            if not remote["done"]:
                from messenger.netinfo import find_pair_host, local_ipv4
                from messenger.pairdir import lookup

                def remember() -> None:
                    try:
                        remote["url"] = lookup(code)
                    finally:
                        remote["done"] = True

                threading.Thread(target=remember, daemon=True).start()
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                found = find_pair_host(STATE.port, body, set(local_ipv4()) | {"127.0.0.1"})
            if found:
                self._json(200, {"status": "switch-host", "url": found})
                return
            deadline = time.time() + 4
            while not remote["done"] and time.time() < deadline:
                time.sleep(0.1)
            if remote["url"]:
                self._json(200, {"status": "switch-host", "url": remote["url"]})
                return
            if verdict == "locked":
                self._json(429, {"error": "嘗試太多次，請約一分鐘後再試"})
                return
            self._json(401, {"error": "配對碼不對"})
            return
        device_id, device_name = device
        request_id = STATE.auth.ask_to_join(device_id, device_name)
        self._json(202, {"status": "pending", "requestId": request_id, "deviceName": device_name})

    def _join(self) -> None:
        data = self._read_json()
        if data is None:
            return
        device = self._device(data)
        if device is None:
            return
        if not STATE.auth.accept_join(str(data.get("token") or "")):
            self._json(401, {"error": "這個 QR code 已失效，請掃描電腦上的新碼"})
            return
        device_id, device_name = device
        request_id = STATE.auth.ask_to_join(device_id, device_name)
        self._json(202, {"status": "pending", "requestId": request_id, "deviceName": device_name})

    def _claim_request(self, request_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", request_id):
            self._json(404, {"error": "找不到這次加入"})
            return
        status, session, token = STATE.auth.claim(request_id)
        if status == "pending":
            self._json(200, {"status": "pending"})
            return
        if status == "rejected":
            self._json(403, {"status": "rejected", "error": "這台電腦沒有允許加入"})
            return
        if status != "accepted" or session is None or not token:
            self._json(410, {"error": "這次加入已逾時，請再試一次"})
            return
        touch_peer(session["deviceId"], session["deviceName"], local=False)
        self._json(
            200,
            {
                "status": "accepted",
                "deviceId": session["deviceId"],
                "deviceName": session["deviceName"],
                "local": False,
                "host": False,
            },
            cookie=cookie_header(token),
        )

    def _admit(self) -> None:
        if self._require_host() is None:
            return
        data = self._read_json()
        if data is None:
            return
        request_id = str(data.get("id") or "")
        status = STATE.auth.decide(request_id, bool(data.get("allow")))
        if status is None:
            self._json(404, {"error": "這次加入已經結束"})
            return
        self._json(200, {"ok": True, "status": status})

    def _become_host(self) -> None:
        data = self._read_json()
        if data is None:
            return
        existing = STATE.auth.session(self._token())
        if existing:
            device_id = existing["deviceId"]
            device_name = existing["deviceName"]
            if str(data.get("deviceName") or "").strip():
                renamed = STATE.auth.rename(self._token(), clean_name(str(data.get("deviceName"))))
                if renamed:
                    device_name = renamed["deviceName"]
            token = ""
        else:
            device = self._device(data)
            if device is None:
                return
            device_id, device_name = device
            token = STATE.auth.issue(device_id, device_name)
        taken = STATE.auth.claim_host(device_id)
        if taken:
            self._json(409, {"error": taken + " 已經是主機"})
            return
        touch_peer(device_id, device_name, local=False)
        self._json(
            200,
            {"deviceId": device_id, "deviceName": device_name, "local": False, "host": True},
            cookie=cookie_header(token) if token else None,
        )

    def _require_host(self) -> dict | None:
        session = self._require_session()
        if session is None:
            return None
        if not STATE.auth.is_host(session):
            self._json(403, {"error": "只有主機可以做這件事"})
            return None
        return session

    def _local_session(self) -> None:
        if not self._localhost():
            self._json(403, {"error": "這只能在電腦本機使用"})
            return
        data = self._read_json()
        if data is None:
            return
        device = self._device(data)
        if device is None:
            return
        device_id, device_name = device
        token = STATE.auth.issue(device_id, device_name)
        touch_peer(device_id, device_name, local=True)
        self._json(
            200,
            {"deviceId": device_id, "deviceName": device_name, "local": True},
            cookie=cookie_header(token),
        )

    def _post_text(self) -> None:
        session = self._require_session()
        if session is None:
            return
        data = self._read_json()
        if data is None:
            return
        text = clean_text(str(data.get("text") or ""))
        if not text.strip():
            self._json(400, {"error": "請輸入文字"})
            return
        if len(text) > MAX_TEXT:
            self._json(400, {"error": "文字太長"})
            return
        message, total = STATE.store.add_text(session["deviceId"], session["deviceName"], text)
        print(f"[{session['deviceName']}] {text}", flush=True)
        self._json(200, {"message": message, "next": total, "peers": online_peers()})

    def _post_photo(self) -> None:
        session = self._require_session()
        if session is None:
            return
        try:
            data = self._read_body(MAX_UPLOAD)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        mime = sniff_image(data)
        if mime is None:
            self._json(400, {"error": "請改傳 JPG、PNG 或 WebP"})
            return
        message, total = STATE.store.add_image(session["deviceId"], session["deviceName"], data, mime)
        print(f"[{session['deviceName']}] 照片 {len(data)} bytes", flush=True)
        self._json(200, {"message": message, "next": total, "peers": online_peers()})

    def _post_file(self) -> None:
        from urllib.parse import unquote

        session = self._require_session()
        if session is None:
            return
        try:
            data = self._read_body(MAX_UPLOAD)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        if not data:
            self._json(400, {"error": "檔案是空的"})
            return
        filename = unquote(self.headers.get("X-File-Name", "")).strip() or "file"
        sniffed = sniff_image(data)
        if sniffed:
            mime = sniffed
            kind = "image"
        else:
            mime = (self.headers.get("Content-Type") or "application/octet-stream").split(";", 1)[0].strip()
            if not mime or len(mime) > 120:
                mime = "application/octet-stream"
            kind = "file"
        message, total = STATE.store.add_blob(
            session["deviceId"],
            session["deviceName"],
            data,
            mime,
            filename,
            kind,
        )
        print(f"[{session['deviceName']}] 檔案 {message['fileName']} {len(data)} bytes", flush=True)
        self._json(200, {"message": message, "next": total, "peers": online_peers()})

    def _poll(self, query: dict[str, str]) -> None:
        session = self._require_session()
        if session is None:
            return
        try:
            after = max(0, int(query.get("after", "0")))
        except ValueError:
            after = 0
        timeout = 25.0 if query.get("wait") == "1" else 0.0
        messages, total = STATE.store.wait_from(after, timeout)
        self._json(200, {"messages": messages, "next": total, "peers": online_peers()})

    def _peers(self) -> None:
        if self._require_session() is None:
            return
        self._json(200, {"peers": online_peers()})

    def _heartbeat(self) -> None:
        if self._require_session() is None:
            return
        self._json(200, {"ok": True, "peers": online_peers()})

    def _profile(self) -> None:
        token = self._token()
        if STATE.auth.session(token) is None:
            self._json(401, {"error": "請重新配對"})
            return
        data = self._read_json()
        if data is None:
            return
        updated = STATE.auth.rename(token, clean_name(str(data.get("deviceName") or "")))
        if updated is None:
            self._json(401, {"error": "請重新配對"})
            return
        touch_peer(updated["deviceId"], updated["deviceName"])
        self._json(200, {"deviceId": updated["deviceId"], "deviceName": updated["deviceName"]})

    def _logout(self) -> None:
        item = STATE.auth.session(self._token())
        if item:
            depart_now(item["deviceId"])
        STATE.auth.revoke(self._token())
        self._json(200, {"ok": True}, cookie=cookie_header("", clear=True))

    def _goodbye(self) -> None:
        item = STATE.auth.session(self._token())
        if not item:
            self._json(200, {"ok": True})
            return
        mark_leaving(item["deviceId"])
        self._json(200, {"ok": True})

    def _rotate(self) -> None:
        if self._require_host() is None:
            return
        code = STATE.auth.rotate()
        self._json(200, {"code": code})

    def _host_info(self) -> None:
        if self._require_host() is None:
            return
        urls = share_targets(STATE.port)
        primary = urls[0] if urls else ""
        join_token, remaining = STATE.auth.current_join()
        self._json(
            200,
            {
                "code": STATE.auth.snapshot_code(),
                "port": STATE.port,
                "primary": primary,
                "others": urls[1:],
                "qrUrl": f"{primary}j/{join_token}" if primary else "",
                "qrToken": join_token if primary else "",
                "qrRemaining": remaining if primary else 0,
                "firewall": STATE.firewall,
                "tunnelStatus": STATE.tunnel_status,
                "internetUp": STATE.internet_up,
                "peers": online_peers(),
                "requests": STATE.auth.pending_requests(),
            },
        )

    def _qr(self) -> None:
        if self._require_host() is None:
            return
        urls = share_targets(STATE.port)
        if not urls:
            self._json(404, {"error": "目前沒有可分享的網址"})
            return
        import segno

        token, _remaining = STATE.auth.current_join()
        url = f"{urls[0]}j/{token}"
        svg = segno.make(url, error="h").svg_inline(scale=8, border=4, dark="#000000", light="#ffffff")
        svg = svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
        self._bytes(200, svg.encode("utf-8"), "image/svg+xml", no_store=True)

    def _media_ticket(self, media_id: str) -> None:
        if self._require_session() is None:
            return
        found = STATE.store.media_file(media_id)
        if found is None:
            self._json(404, {"error": "找不到照片"})
            return
        _data, _mime, name = found
        token = secrets.token_urlsafe(18)
        with STATE.download_lock:
            now = time.time()
            STATE.downloads = {key: item for key, item in STATE.downloads.items() if item[1] > now}
            STATE.downloads[token] = (media_id, now + 180)
        self._json(200, {"url": f"/api/media/{media_id}?ticket={token}", "name": name})

    def _ticket_ok(self, token: str, media_id: str) -> bool:
        if not token:
            return False
        with STATE.download_lock:
            item = STATE.downloads.get(token)
            if not item:
                return False
            saved_id, expires = item
            return saved_id == media_id and time.time() <= expires

    def _media(self, media_id: str, ticket: str) -> None:
        download = self._ticket_ok(ticket, media_id)
        if not download and self._require_session() is None:
            return
        found = STATE.store.media_file(media_id)
        if found is None:
            self._json(404, {"error": "找不到照片"})
            return
        data, mime, name = found
        self._bytes(200, data, mime, cache=not download, no_store=download, download_name=name if download else None)

    def _static(self, name: str) -> None:
        path = (WEB / name).resolve()
        if path.parent != WEB.resolve() or not path.is_file():
            self._json(404, {"error": "找不到"})
            return
        mime = TEXT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        self._bytes(200, path.read_bytes(), mime, no_store=True)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, status: int, payload: dict, cookie: str | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _bytes(
        self,
        status: int,
        body: bytes,
        mime: str,
        cache: bool = False,
        no_store: bool = False,
        download_name: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        if download_name:
            from urllib.parse import quote

            ascii_name = "".join(char if 32 <= ord(char) < 127 and char not in '"\\' else "_" for char in download_name) or "file"
            encoded_name = quote(download_name, safe="")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_name}",
            )
            self.send_header("Connection", "close")
            self.close_connection = True
        if no_store:
            self.send_header("Cache-Control", "no-store")
        elif cache:
            self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        self.wfile.write(body)


def make_server(host: str, port: int, data_dir: Path) -> tuple[ThreadingHTTPServer, int]:
    STATE.configure(data_dir)
    ThreadingHTTPServer.allow_reuse_address = True
    last_error: OSError | None = None
    attempts = [port] if port == 0 else list(range(port, port + 10))
    for candidate in attempts:
        try:
            httpd = ThreadingHTTPServer((host, candidate), Handler)
        except OSError as exc:
            last_error = exc
            continue
        bound = httpd.server_address[1]
        STATE.port = bound
        if not STATE.sweeper_started:
            STATE.sweeper_started = True
            threading.Thread(target=sweep_departures, name="lmse-departures", daemon=True).start()
        return httpd, bound
    raise SystemExit(f"無法監聽連接埠 {port}: {last_error}")

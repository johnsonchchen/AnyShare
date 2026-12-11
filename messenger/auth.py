import json
import secrets
import threading
import time
from pathlib import Path


def clean_name(name: str, default: str = "裝置") -> str:
    kept = []
    for char in (name or "").strip():
        if char >= " " and char != "\x7f":
            kept.append(char)
    text = "".join(kept)[:24].strip()
    return text or default


def clean_text(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


JOIN_TTL = 60
REQUEST_TTL = 120
DECISION_TTL = 90


class Auth:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.fails: dict[str, tuple[int, float]] = {}
        self.code = ""
        self.tokens: dict[str, dict] = {}
        self._join_token = ""
        self._join_expires = 0.0
        self.requests: dict[str, dict] = {}
        self.host_id = ""
        self._load()

    def _load(self) -> None:
        data: dict = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        code = str(data.get("code") or "")
        self.code = code if len(code) == 6 and code.isdigit() else f"{secrets.randbelow(1_000_000):06d}"
        tokens = data.get("tokens")
        self.tokens = tokens if isinstance(tokens, dict) else {}
        self.host_id = str(data.get("hostId") or "")
        if data.get("code") != self.code or not isinstance(tokens, dict):
            self._save()

    def _save(self) -> None:
        payload = {"code": self.code, "tokens": self.tokens, "hostId": self.host_id}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def snapshot_code(self) -> str:
        with self.lock:
            return self.code

    def rotate(self) -> str:
        with self.lock:
            self.fails.clear()
            self._roll_join_locked(time.time())
            return self.code

    def claim_host(self, device_id: str) -> str:
        with self.lock:
            if self.host_id and self.host_id != device_id:
                return self._host_name_locked() or "另一台裝置"
            self.host_id = device_id
            self._save()
            return ""

    def release_host(self, device_id: str) -> None:
        with self.lock:
            if self.host_id != device_id:
                return
            self.host_id = ""
            self._save()

    def is_host(self, session: dict | None) -> bool:
        if not session:
            return False
        with self.lock:
            return bool(self.host_id) and session.get("deviceId") == self.host_id

    def _host_name_locked(self) -> str:
        for item in self.tokens.values():
            if item.get("deviceId") == self.host_id:
                return str(item.get("deviceName") or "")
        return ""

    def _issue_locked(self, device_id: str, device_name: str) -> str:
        token = secrets.token_urlsafe(24)
        self.tokens[token] = {
            "deviceId": device_id,
            "deviceName": device_name,
            "created": int(time.time()),
        }
        self._save()
        return token

    def issue(self, device_id: str, device_name: str) -> str:
        with self.lock:
            return self._issue_locked(device_id, device_name)

    def session(self, token: str) -> dict | None:
        if not token:
            return None
        with self.lock:
            item = self.tokens.get(token)
            return dict(item) if item else None

    def rename(self, token: str, device_name: str) -> dict | None:
        with self.lock:
            item = self.tokens.get(token)
            if not item:
                return None
            item["deviceName"] = device_name
            self._save()
            return dict(item)

    def revoke(self, token: str) -> None:
        with self.lock:
            if token in self.tokens:
                del self.tokens[token]
                self._save()

    def _roll_join_locked(self, now: float) -> None:
        self._join_token = secrets.token_urlsafe(9)
        self._join_expires = now + JOIN_TTL
        self.code = f"{secrets.randbelow(1_000_000):06d}"
        self._save()

    def current_join(self) -> tuple[str, int]:
        now = time.time()
        with self.lock:
            if not self._join_token or now >= self._join_expires:
                self._roll_join_locked(now)
            remaining = max(0, int(self._join_expires - now))
            return self._join_token, remaining

    def pair_code(self) -> str:
        now = time.time()
        with self.lock:
            if not self._join_token or now >= self._join_expires:
                self._roll_join_locked(now)
            return self.code

    def matches_code(self, given: str) -> bool:
        given = (given or "").strip()
        with self.lock:
            return len(given) == len(self.code) and secrets.compare_digest(given, self.code)

    def accept_join(self, token: str) -> bool:
        now = time.time()
        given = token or ""
        with self.lock:
            if not self._join_token or now >= self._join_expires:
                return False
            if len(given) != len(self._join_token):
                return False
            return secrets.compare_digest(given, self._join_token)

    def _purge_requests(self, now: float) -> None:
        stale = [key for key, item in self.requests.items() if now >= item["expires"]]
        for key in stale:
            del self.requests[key]

    def ask_to_join(self, device_id: str, device_name: str) -> str:
        now = time.time()
        with self.lock:
            self._purge_requests(now)
            name_key = device_name.strip().casefold()
            matches = [
                item
                for item in self.requests.values()
                if item["status"] == "pending"
                and (item["deviceId"] == device_id or item["deviceName"].strip().casefold() == name_key)
            ]
            if matches:
                keep = matches[0]
                for extra in matches[1:]:
                    self.requests.pop(extra["id"], None)
                keep["deviceId"] = device_id
                keep["deviceName"] = device_name
                keep["expires"] = now + REQUEST_TTL
                return keep["id"]
            request_id = secrets.token_urlsafe(12)
            self.requests[request_id] = {
                "id": request_id,
                "deviceId": device_id,
                "deviceName": device_name,
                "status": "pending",
                "expires": now + REQUEST_TTL,
                "token": "",
            }
            return request_id

    def pending_requests(self) -> list[dict]:
        now = time.time()
        with self.lock:
            self._purge_requests(now)
            found = []
            seen_names = set()
            pending = [item for item in self.requests.values() if item["status"] == "pending"]
            pending.sort(key=lambda item: item["expires"], reverse=True)
            for item in pending:
                name_key = item["deviceName"].strip().casefold()
                if name_key in seen_names:
                    continue
                seen_names.add(name_key)
                found.append({"id": item["id"], "deviceId": item["deviceId"], "deviceName": item["deviceName"]})
        found.sort(key=lambda item: item["deviceName"])
        return found

    def decide(self, request_id: str, allow: bool) -> str | None:
        now = time.time()
        with self.lock:
            self._purge_requests(now)
            item = self.requests.get(request_id)
            if item is None or item["status"] != "pending":
                return None
            item["status"] = "accepted" if allow else "rejected"
            item["expires"] = now + DECISION_TTL
            return item["status"]

    def claim(self, request_id: str) -> tuple[str, dict | None, str]:
        now = time.time()
        with self.lock:
            self._purge_requests(now)
            item = self.requests.get(request_id)
            if item is None:
                return "missing", None, ""
            if item["status"] == "pending":
                return "pending", None, ""
            if item["status"] == "rejected":
                return "rejected", None, ""
            if not item["token"]:
                item["token"] = self._issue_locked(item["deviceId"], item["deviceName"])
            session = {"deviceId": item["deviceId"], "deviceName": item["deviceName"]}
            return "accepted", session, item["token"]

    def assess_code(self, ip: str, given: str) -> str:
        given = (given or "").strip()
        now = time.time()
        with self.lock:
            count, until = self.fails.get(ip, (0, 0.0))
            if count >= 5 and now < until:
                return "locked"
            if now >= until:
                count = 0
            matched = len(given) == len(self.code) and secrets.compare_digest(given, self.code)
            if matched:
                self.fails.pop(ip, None)
                return "ok"
            count += 1
            self.fails[ip] = (count, now + (60 if count >= 5 else 300))
            return "locked" if count >= 5 else "bad"

import json
import threading
import time
import uuid
from pathlib import Path


def clean_filename(name: str) -> str:
    base = Path(name or "").name.replace("\\", "/").split("/")[-1]
    kept = []
    for char in base.strip():
        if char < " " or char in '\\/:*?"<>|':
            continue
        kept.append(char)
    text = "".join(kept).strip().rstrip(".")[:120]
    return text or "file"


def sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.media = root / "media"
        self.media.mkdir(parents=True, exist_ok=True)
        self.path = root / "messages.jsonl"
        self.cv = threading.Condition()
        self.messages: list[dict] = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    self.messages.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    def wait_from(self, index: int, timeout: float) -> tuple[list[dict], int]:
        if index < 0:
            index = 0
        with self.cv:
            deadline = time.monotonic() + timeout
            while len(self.messages) <= index:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cv.wait(remaining)
            return list(self.messages[index:]), len(self.messages)

    def add_text(self, device_id: str, device_name: str, text: str) -> tuple[dict, int]:
        message = {
            "id": uuid.uuid4().hex,
            "at": int(time.time() * 1000),
            "deviceId": device_id,
            "deviceName": device_name,
            "kind": "text",
            "text": text,
        }
        return self._append(message)

    def add_notice(self, device_id: str, device_name: str, text: str) -> tuple[dict, int]:
        message = {
            "id": uuid.uuid4().hex,
            "at": int(time.time() * 1000),
            "deviceId": device_id,
            "deviceName": device_name,
            "kind": "notice",
            "text": text,
        }
        return self._append(message)

    def add_image(self, device_id: str, device_name: str, data: bytes, mime: str) -> tuple[dict, int]:
        return self.add_blob(device_id, device_name, data, mime, "photo.jpg", "image")

    def add_blob(
        self,
        device_id: str,
        device_name: str,
        data: bytes,
        mime: str,
        filename: str,
        kind: str,
    ) -> tuple[dict, int]:
        media_id = uuid.uuid4().hex
        safe_name = clean_filename(filename)
        (self.media / f"{media_id}.bin").write_bytes(data)
        (self.media / f"{media_id}.json").write_text(
            json.dumps({"mime": mime, "name": safe_name}, ensure_ascii=False),
            encoding="utf-8",
        )
        message = {
            "id": uuid.uuid4().hex,
            "at": int(time.time() * 1000),
            "deviceId": device_id,
            "deviceName": device_name,
            "kind": kind,
            "text": "",
            "mediaId": media_id,
            "mime": mime,
            "fileName": safe_name,
            "bytes": len(data),
        }
        return self._append(message)

    def media_file(self, media_id: str) -> tuple[bytes, str, str] | None:
        if len(media_id) != 32 or any(char not in "0123456789abcdef" for char in media_id):
            return None
        blob = self.media / f"{media_id}.bin"
        meta = self.media / f"{media_id}.json"
        if not blob.is_file() or not meta.is_file():
            return None
        try:
            saved = json.loads(meta.read_text(encoding="utf-8"))
            mime = saved.get("mime") or "application/octet-stream"
            name = clean_filename(saved.get("name") or "")
        except (OSError, json.JSONDecodeError):
            mime = "application/octet-stream"
            name = "file"
        return blob.read_bytes(), mime, name

    def _append(self, message: dict) -> tuple[dict, int]:
        line = json.dumps(message, ensure_ascii=False)
        with self.cv:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
            self.messages.append(message)
            total = len(self.messages)
            self.cv.notify_all()
        return message, total

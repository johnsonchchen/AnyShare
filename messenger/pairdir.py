import hashlib
import json
import re
import time
import urllib.request

_ORIGIN = re.compile(r"https://[a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com")


def topic(code: str) -> str:
    digest = hashlib.sha256(f"lmse-pair-v1:{code}".encode()).hexdigest()[:32]
    return "lmse" + digest


def clean_origin(url: str) -> str | None:
    origin = (url or "").strip().rstrip("/")
    if _ORIGIN.fullmatch(origin):
        return origin
    return None


def publish(code: str, url: str) -> None:
    if not re.fullmatch(r"\d{6}", code or ""):
        return
    origin = clean_origin(url)
    if origin is None:
        return
    request = urllib.request.Request(
        f"https://ntfy.sh/{topic(code)}",
        data=origin.encode("utf-8"),
        method="POST",
        headers={"User-Agent": "lmse"},
    )
    with urllib.request.urlopen(request, timeout=4) as response:
        response.read()


def lookup(code: str) -> str | None:
    if not re.fullmatch(r"\d{6}", code or ""):
        return None
    request = urllib.request.Request(
        f"https://ntfy.sh/{topic(code)}/json?poll=1&since=2m",
        headers={"User-Agent": "lmse"},
    )
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            text = response.read().decode("utf-8", "replace")
    except OSError:
        return None
    found = None
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        origin = clean_origin(str(item.get("message") or ""))
        if origin:
            found = origin + "/"
    return found


def publish_loop(current) -> None:
    last = ""
    last_at = 0.0
    while True:
        try:
            code, url = current()
            key = f"{code}|{url}"
            now = time.time()
            if url and (key != last or now - last_at >= 40):
                publish(code, url)
                last = key
                last_at = now
        except Exception:
            pass
        time.sleep(3)

import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from messenger.server import ROOT, STATE

CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
URL_RE = re.compile(r"https://[a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com")


def cloudflared_path() -> Path:
    return ROOT / "bin" / "cloudflared.exe"


def ensure_cloudflared() -> Path | None:
    path = cloudflared_path()
    if path.is_file() and path.stat().st_size > 1_000_000:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".download")
    print("正在下載外網通道程式…", flush=True)
    if _download(CLOUDFLARED_URL, temporary) and temporary.stat().st_size > 1_000_000:
        temporary.replace(path)
        return path
    temporary.unlink(missing_ok=True)
    return None


def _download(url: str, destination: Path) -> bool:
    try:
        result = subprocess.run(
            ["curl.exe", "-fsSL", "--retry", "3", "-o", str(destination), url],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode == 0 and destination.is_file():
            return True
        print(f"外網通道下載失敗：{(result.stderr or '').strip()}", flush=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"外網通道下載失敗：{exc}", flush=True)
    try:
        urllib.request.urlretrieve(url, destination)
        return destination.is_file()
    except (OSError, urllib.error.URLError) as exc:
        print(f"外網通道沒有下載成功：{exc}", flush=True)
        return False


def stop_old_tunnels(port: int) -> None:
    needle = f"127.0.0.1:{port}"
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name = 'cloudflared.exe'\" | Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    raw = (result.stdout or "").strip()
    if not raw:
        return
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return
    rows = payload if isinstance(payload, list) else [payload]
    for row in rows:
        command = str(row.get("CommandLine") or "")
        if needle not in command:
            continue
        pid = int(row.get("ProcessId") or 0)
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)


def internet_reachable() -> bool:
    for target in (("1.1.1.1", 443), ("8.8.8.8", 443)):
        try:
            with socket.create_connection(target, timeout=2):
                return True
        except OSError:
            continue
    return False


PRIVATE_HOLD_SECONDS = 30


def watch_internet() -> None:
    offline_since = None
    while True:
        online = internet_reachable()
        now = time.time()
        if online:
            offline_since = None
            STATE.hold_external = False
            if not STATE.internet_up:
                STATE.internet_up = True
                print("QR code 改用外網網址", flush=True)
        elif STATE.internet_up:
            if offline_since is None:
                offline_since = now
                if STATE.public_url:
                    STATE.held_url = STATE.public_url
                STATE.hold_external = bool((STATE.held_url or "").strip())
            elif now - offline_since >= PRIVATE_HOLD_SECONDS:
                STATE.internet_up = False
                STATE.hold_external = False
                STATE.held_url = ""
                if STATE.auth is not None:
                    STATE.auth.rotate()
                print("QR code 改用內網網址", flush=True)
                offline_since = None
        time.sleep(5)


def start_tunnel(port: int) -> None:
    def run() -> None:
        STATE.tunnel_status = "starting"
        stop_old_tunnels(port)
        exe = ensure_cloudflared()
        if exe is None:
            STATE.tunnel_status = "failed"
            STATE.public_url = ""
            return
        delay = 3
        while True:
            STATE.tunnel_status = "starting"
            process = subprocess.Popen(
                [
                    str(exe),
                    "tunnel",
                    "--protocol",
                    "http2",
                    "--edge-ip-version",
                    "4",
                    "--url",
                    f"http://127.0.0.1:{port}",
                    "--no-autoupdate",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert process.stdout is not None
            for line in process.stdout:
                text = line.strip()
                match = URL_RE.search(line)
                if match:
                    STATE.public_url = match.group(0)
                    STATE.held_url = STATE.public_url
                    STATE.tunnel_status = "ready"
                    delay = 3
                    print(f"外網開啟    {STATE.public_url}/", flush=True)
                    print("手機用行動網路，或連另一個有外網的 Wi-Fi，都掃這個 https QR code。", flush=True)
                elif "Tunnel not found" in text:
                    print(text, flush=True)
                    STATE.public_url = ""
                    if not STATE.hold_external:
                        STATE.held_url = ""
                    STATE.tunnel_status = "starting"
                    print("外網網址已失效，正在重新建立", flush=True)
                    process.kill()
                    break
                elif "429" in text:
                    print(text, flush=True)
                    delay = 90
                elif "failed" in text.lower() or "ERR" in text:
                    print(text, flush=True)
            code = process.wait()
            STATE.public_url = ""
            STATE.tunnel_status = "starting"
            print(f"外網通道中斷（{code}），{delay} 秒後再試", flush=True)
            time.sleep(delay)

    threading.Thread(target=run, name="lmse-tunnel", daemon=True).start()
    threading.Thread(target=watch_internet, name="lmse-internet", daemon=True).start()

import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from messenger.icon import png
from messenger.server import STATE, make_server


def request(method, url, body=None, headers=None, timeout=10):
    data = body
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if isinstance(body, dict):
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = response.read()
            return response.status, dict(response.headers), payload
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def cookie_from(headers):
    raw = headers.get("Set-Cookie") or headers.get("set-cookie") or ""
    return raw.split(";", 1)[0]


def admit_and_claim(base, body, cookie):
    pending = json.loads(body)
    assert pending["status"] == "pending" and pending["requestId"]
    status, _headers, payload = request(
        "POST",
        base + "/api/admit",
        {"id": pending["requestId"], "allow": True},
        {"Cookie": cookie},
    )
    assert status == 200, payload
    status, headers, payload = request("GET", base + "/api/request?id=" + pending["requestId"])
    assert status == 200, payload
    assert json.loads(payload)["status"] == "accepted"
    return cookie_from(headers)


def main() -> None:
    data_dir = Path(tempfile.mkdtemp(prefix="lmse-"))
    httpd, port = make_server("127.0.0.1", 0, data_dir)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        status, headers, _body = request(
            "POST",
            base + "/api/become-host",
            {"deviceId": "windows-device-01", "deviceName": "Windows"},
        )
        assert status == 200, status
        windows = cookie_from(headers)

        status, _headers, body = request(
            "POST",
            base + "/api/messages",
            {"text": "從電腦送出"},
            {"Cookie": windows},
        )
        assert status == 200, body
        assert json.loads(body)["message"]["text"] == "從電腦送出"

        photo = png(32)
        status, _headers, body = request(
            "POST",
            base + "/api/photos",
            photo,
            {"Cookie": windows, "Content-Type": "image/png"},
        )
        assert status == 200, body
        media_id = json.loads(body)["message"]["mediaId"]
        status, _headers, body = request("GET", f"{base}/api/media/{media_id}", headers={"Cookie": windows})
        assert status == 200 and body.startswith(b"\x89PNG"), status

        status, host_headers, host_body = request("GET", base + "/api/host-info", headers={"Cookie": windows})
        assert status == 200, host_body
        info = json.loads(host_body)
        code = info["code"]
        assert 0 <= info["qrRemaining"] <= 60
        if info["qrUrl"]:
            assert info["qrToken"] in info["qrUrl"]
            status, _headers, body = request("GET", base + "/api/qr.svg", headers={"Cookie": windows})
            assert status == 200 and b"<svg" in body, status
            status, _headers, body = request(
                "POST",
                base + "/api/join",
                {"token": info["qrToken"], "deviceId": "android-qr-device01", "deviceName": "掃碼手機"},
            )
            assert status == 202, body
            listed = json.loads(request("GET", base + "/api/host-info", headers={"Cookie": windows})[2])["requests"]
            assert any(item["deviceName"] == "掃碼手機" for item in listed), listed
            admit_and_claim(base, body, windows)
            STATE.auth._join_expires = 0
            status, _headers, body = request(
                "POST",
                base + "/api/join",
                {"token": info["qrToken"], "deviceId": "android-qr-device02", "deviceName": "過期手機"},
            )
            assert status == 401, body
            status, _headers, body = request("GET", base + "/api/host-info", headers={"Cookie": windows})
            renewed_info = json.loads(body)
            renewed = renewed_info["qrToken"]
            assert renewed and renewed != info["qrToken"]
            assert renewed_info["code"] != code and len(renewed_info["code"]) == 6
            code = renewed_info["code"]

        status, headers, body = request(
            "POST",
            base + "/api/pair",
            {"code": code, "deviceId": "android-device-01", "deviceName": "我的手機"},
        )
        assert status == 202, body
        phone = admit_and_claim(base, body, windows)
        status, _headers, body = request("GET", base + "/api/messages?after=0&wait=0", headers={"Cookie": windows})
        opened = json.loads(body)
        assert any(item.get("text") == "Windows 已加入" for item in opened["messages"])
        assert any(item.get("text") == "我的手機 已加入" for item in opened["messages"])
        after = opened["next"]
        box = {}

        def wait_for_phone():
            status_code, _h, payload = request(
                "GET",
                f"{base}/api/messages?after={after}&wait=1",
                headers={"Cookie": windows},
                timeout=8,
            )
            box["status"] = status_code
            box["body"] = payload

        waiter = threading.Thread(target=wait_for_phone)
        waiter.start()
        status, _headers, body = request(
            "POST",
            base + "/api/messages",
            {"text": "從手機回覆"},
            {"Cookie": phone},
        )
        assert status == 200, body
        status, _headers, body = request("GET", base + "/api/host-info", headers={"Cookie": windows})
        peers = {item["deviceId"]: item for item in json.loads(body)["peers"]}
        assert peers["android-device-01"]["local"] is False
        assert peers["windows-device-01"]["local"] is False
        waiter.join(8)
        assert box.get("status") == 200, box
        replied = json.loads(box["body"])["messages"]
        assert any(item["text"] == "從手機回覆" for item in replied), replied

        status, _headers, _body = request("POST", base + "/api/photos", b"not-an-image", {"Cookie": phone, "Content-Type": "image/jpeg"})
        assert status == 400

        status, _headers, body = request(
            "POST",
            base + "/api/pair",
            {"code": code, "deviceId": "android-device-02", "deviceName": "另一支"},
        )
        assert status == 202, body
        request_id = json.loads(body)["requestId"]
        status, _headers, body = request(
            "POST",
            base + "/api/admit",
            {"id": request_id, "allow": False},
            {"Cookie": windows},
        )
        assert status == 200, body
        status, _headers, body = request("GET", base + "/api/request?id=" + request_id)
        assert status == 403, (status, body)

        for _ in range(4):
            status, _headers, _body = request(
                "POST",
                base + "/api/pair",
                {"code": "000000", "deviceId": "android-device-01", "deviceName": "我的手機"},
            )
            assert status == 401, status
        status, _headers, body = request(
            "POST",
            base + "/api/pair",
            {"code": "000000", "deviceId": "android-device-01", "deviceName": "我的手機"},
        )
        assert status == 429, (status, body)
        print("smoke ok", os.path.basename(data_dir))
    finally:
        httpd.shutdown()
        STATE.port = 0


if __name__ == "__main__":
    main()

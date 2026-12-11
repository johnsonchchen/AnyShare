import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

from messenger.netinfo import allow_private_firewall, page_urls, serve_pair_replies
from messenger.pairdir import publish_loop
from messenger.server import ROOT, STATE, make_server
from messenger.tunnel import start_tunnel


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="本機訊息：Windows 與 Android 互傳文字和照片")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-firewall", action="store_true")
    return parser


def announce(port: int) -> None:
    urls = page_urls(port)
    print("本機訊息已啟動", flush=True)
    if urls:
        print(f"內網開啟    {urls[0]}", flush=True)
        for extra in urls[1:]:
            print(f"其他網卡    {extra}", flush=True)
    else:
        print(f"內網開啟    http://127.0.0.1:{port}/", flush=True)
        print("目前沒有區域網路位址。請先連上 Wi-Fi，或讓手機開熱點後再重開這個程式。", flush=True)
    if STATE.firewall != "ok":
        print("若熱點或區網打不開這個網址，請允許程式通過私人網路和公用網路的防火牆。", flush=True)
    print("外網通道準備中。手機走行動網路時，等畫面上的 QR code 換成 https 網址再掃。", flush=True)
    print("關閉這個視窗就會停止服務。", flush=True)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    httpd, port = make_server(args.host, args.port, args.data)
    STATE.firewall = "skipped" if args.no_firewall else allow_private_firewall(port)
    start_tunnel(port)
    threading.Thread(target=lambda: serve_pair_replies(STATE.auth.matches_code), daemon=True).start()
    threading.Thread(
        target=lambda: publish_loop(lambda: (STATE.auth.pair_code(), STATE.public_url or "")),
        daemon=True,
    ).start()
    announce(port)
    if not args.no_browser:
        def open_page() -> None:
            time.sleep(0.4)
            urls = page_urls(port)
            webbrowser.open(urls[0] if urls else f"http://127.0.0.1:{port}/")

        threading.Thread(target=open_page, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)
        httpd.shutdown()


if __name__ == "__main__":
    main()

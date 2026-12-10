import re
import socket
import subprocess

ROUTE_ROW = re.compile(
    r"^\s*(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\S+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s*$"
)


def usable_ipv4(ip: str) -> bool:
    if not ip or ip.startswith("127.") or ip.startswith("169.254."):
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return False
    if any(number < 0 or number > 255 for number in numbers):
        return False
    if numbers[0] >= 224:
        return False
    return True


def parse_ipv4_routes(text: str) -> list[str]:
    defaults: list[tuple[int, str]] = []
    interfaces: list[str] = []
    for line in text.splitlines():
        match = ROUTE_ROW.match(line)
        if not match:
            continue
        dest, mask, _gateway, iface, metric = match.groups()
        if not usable_ipv4(iface):
            continue
        if iface not in interfaces:
            interfaces.append(iface)
        if dest == "0.0.0.0" and mask == "0.0.0.0":
            defaults.append((int(metric), iface))

    ordered: list[str] = []

    def add(ip: str) -> None:
        if usable_ipv4(ip) and ip not in ordered:
            ordered.append(ip)

    # No internet: a Windows hotspot is 192.168.137.1, and a phone hotspot
    # shows up as the default-route interface even when the web is unreachable.
    if not defaults and "192.168.137.1" in interfaces:
        add("192.168.137.1")
    for _metric, ip in sorted(defaults):
        add(ip)
    if "192.168.137.1" in interfaces:
        add("192.168.137.1")
    for ip in interfaces:
        add(ip)
    return ordered


def _console_text(raw: bytes) -> str:
    if not raw:
        return ""
    try:
        import ctypes

        codepage = int(ctypes.windll.kernel32.GetOEMCP())
        return raw.decode(f"cp{codepage}", errors="replace")
    except (OSError, ValueError, LookupError):
        return raw.decode("utf-8", errors="replace")


def local_ipv4() -> list[str]:
    ordered: list[str] = []
    try:
        result = subprocess.run(
            ["route", "print", "-4"],
            capture_output=True,
            timeout=8,
        )
        ordered = parse_ipv4_routes(_console_text(result.stdout))
    except (OSError, subprocess.TimeoutExpired):
        ordered = []

    def add(ip: str) -> None:
        if usable_ipv4(ip) and ip not in ordered:
            ordered.append(ip)

    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        add(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    try:
        _hostname, _aliases, addresses = socket.gethostbyname_ex(socket.gethostname())
        for ip in addresses:
            add(ip)
    except OSError:
        pass
    return ordered


def page_urls(port: int) -> list[str]:
    return [f"http://{ip}:{port}/" for ip in local_ipv4()]


def allow_private_firewall(port: int) -> str:
    name = f"Local Message Sent Easily {port}"
    show = subprocess.run(
        ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if show.returncode == 0 and "Local Message Sent Easily" in (show.stdout or ""):
        updated = subprocess.run(
            [
                "netsh",
                "advfirewall",
                "firewall",
                "set",
                "rule",
                f"name={name}",
                "new",
                "profile=any",
                "enable=yes",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return "ok" if updated.returncode == 0 else "need-admin"
    added = subprocess.run(
        [
            "netsh",
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={name}",
            "dir=in",
            "action=allow",
            "protocol=TCP",
            f"localport={port}",
            "profile=any",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if added.returncode == 0:
        return "ok"
    return "need-admin"

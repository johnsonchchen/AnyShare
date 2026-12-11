import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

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


def _private_ipv4(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return False
    if any(number < 0 or number > 255 for number in numbers):
        return False
    first, second = numbers[0], numbers[1]
    return first == 10 or (first == 192 and second == 168) or (first == 172 and 16 <= second <= 31)


def arp_ipv4() -> list[str]:
    try:
        result = subprocess.run(["arp", "-a"], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    found: list[str] = []
    for match in re.finditer(r"\b(\d+\.\d+\.\d+\.\d+)\b", _console_text(result.stdout)):
        ip = match.group(1)
        if _private_ipv4(ip) and ip not in found:
            found.append(ip)
    return found


def _probe_pair(ip: str, port: int, body: bytes) -> str | None:
    request = Request(
        f"http://{ip}:{port}/api/pair",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Lmse-Discover": "1"},
    )
    try:
        with urlopen(request, timeout=0.6) as response:
            if response.status == 202:
                return f"http://{ip}:{port}/"
    except HTTPError:
        return None
    except (URLError, TimeoutError, OSError):
        return None
    return None


def _first_pair_host(addresses: list[str], port: int, body: bytes) -> str | None:
    if not addresses:
        return None
    workers = min(48, len(addresses))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_probe_pair, ip, port, body) for ip in addresses]
        for future in as_completed(futures):
            found = future.result()
            if found:
                return found
    return None


def _broadcast_targets() -> list[str]:
    targets = ["255.255.255.255"]
    try:
        result = subprocess.run(["ipconfig"], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return targets
    current = ""
    for line in _console_text(result.stdout).splitlines():
        match = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
        if not match:
            continue
        address = match.group(1)
        if "mask" in line.lower() or "遮罩" in line:
            if _private_ipv4(current):
                broadcast = _broadcast(current, address)
                if broadcast and broadcast not in targets:
                    targets.append(broadcast)
            current = ""
        elif _private_ipv4(address):
            current = address
    return targets


def _broadcast(ip: str, mask: str) -> str | None:
    try:
        numbers = [int(part) for part in ip.split(".")]
        masks = [int(part) for part in mask.split(".")]
    except ValueError:
        return None
    if len(numbers) != 4 or len(masks) != 4:
        return None
    return ".".join(str(numbers[index] | (255 - masks[index])) for index in range(4))


def udp_pair_ips(code: str) -> list[str]:
    if not re.fullmatch(r"\d{6}", code):
        return []
    payload = f"LMSE1 {code}\n".encode("utf-8")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    found: list[str] = []
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.4)
        sock.bind(("0.0.0.0", 0))
        for target in _broadcast_targets():
            try:
                sock.sendto(payload, (target, 8766))
            except OSError:
                continue
        deadline = time.time() + 1.2
        while time.time() < deadline:
            sock.settimeout(max(0.1, deadline - time.time()))
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                break
            except OSError:
                break
            if not data.decode("utf-8", "replace").startswith("LMSE1"):
                continue
            ip = addr[0]
            if usable_ipv4(ip) and not ip.startswith("127.") and ip not in found:
                found.append(ip)
    finally:
        sock.close()
    return found


def serve_pair_replies(matches) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", 8766))
    except OSError:
        sock.close()
        return
    while True:
        try:
            data, addr = sock.recvfrom(512)
        except OSError:
            continue
        text = data.decode("utf-8", "replace").strip()
        given = text.removeprefix("LMSE1").strip()
        if text.startswith("LMSE1") and matches(given):
            try:
                sock.sendto(b"LMSE1\n", addr)
            except OSError:
                continue


def find_pair_host(port: int, body: bytes, skip: set[str]) -> str | None:
    code_match = re.search(r'"code"\s*:\s*"(\d{6})"', body.decode("utf-8", "replace"))
    if code_match:
        heard = [ip for ip in udp_pair_ips(code_match.group(1)) if ip not in skip]
        found = _first_pair_host(heard, port, body)
        if found:
            return found
    neighbors = [ip for ip in arp_ipv4() if ip not in skip]
    found = _first_pair_host(neighbors, port, body)
    if found:
        return found
    seen = set(neighbors)
    hosts: list[str] = []
    for ip in local_ipv4():
        if not _private_ipv4(ip):
            continue
        prefix = ".".join(ip.split(".")[:3])
        for last in range(1, 255):
            candidate = f"{prefix}.{last}"
            if candidate in skip or candidate in seen:
                continue
            seen.add(candidate)
            hosts.append(candidate)
    return _first_pair_host(hosts, port, body)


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

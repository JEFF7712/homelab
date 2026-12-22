"""Mail join requests and outside-in outages of goops server to the owner."""

import hashlib
import json
import re
import socket
import time
from pathlib import Path
from threading import Thread
from typing import BinaryIO
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

QUEUE = "http://join.minecraft:8082"
INBOX = "https://mc-requests.rupan.dev/"
SITE = "https://mc.rupan.dev/status"
SRV = "_minecraft._tcp.mc.rupan.dev"
# Deploy restarts take one or two minutes; only sustained failures are outages.
DOWN_AFTER = 5


def send(items: list[list[str]], key: str) -> None:
    if (
        not items
        or len(items) > 25
        or not all(
            re.fullmatch("[0-9]{1,22}", stamp)
            and re.fullmatch(r"\.?[A-Za-z0-9_]{3,16}", name)
            for stamp, name in items
        )
    ):
        raise ValueError("Invalid request batch")
    names = ", ".join(name for _, name in items)
    subject = (
        f"{names} wants to join goops server"
        if len(items) == 1
        else f"{len(items)} new goops server requests"
    )
    message = {
        "from": "goops server <alerts@rupan.dev>",
        "to": ["rupanpandyan@gmail.com"],
        "subject": subject,
        "text": f"New Minecraft join requests\n\n{names}\n\nA leading dot means Bedrock Edition. Confirm the names with your friends, then approve or reject them in your private inbox.\n\n{INBOX}",
    }
    deliver(message, json.dumps(items), key)


def deliver(message: dict, identity: str, key: str) -> None:
    digest = hashlib.sha256(identity.encode()).hexdigest()
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps(message).encode(),
        headers={
            "Authorization": "Bearer " + key,
            "Idempotency-Key": "goops-" + digest,
            "Content-Type": "application/json",
            "User-Agent": "goops-notifier/1.0",
        },
    )
    with urlopen(request, timeout=15) as response:
        if not json.load(response).get("id"):
            raise ValueError("Missing delivery receipt")


def number(stream: BinaryIO) -> int:
    result = 0
    for shift in range(0, 35, 7):
        chunk = stream.read(1)
        if not chunk:
            raise EOFError
        result |= (chunk[0] & 127) << shift
        if chunk[0] < 128:
            return result
    raise ValueError("Invalid status length")


def game_address() -> tuple[str, int]:
    """Resolve the public SRV record the way a Minecraft client does."""
    query = urlencode({"name": SRV, "type": "SRV"})
    request = Request(
        "https://cloudflare-dns.com/dns-query?" + query,
        headers={"Accept": "application/dns-json"},
    )
    with urlopen(request, timeout=10) as response:
        answers = json.load(response).get("Answer") or []
    for answer in answers:
        fields = str(answer.get("data", "")).split()
        if answer.get("type") == 33 and len(fields) == 4:
            return fields[3].rstrip("."), int(fields[2])
    raise ValueError("No SRV record for " + SRV)


def game_status(host: str, port: int) -> dict:
    """Java status ping through Playit, proving the tunnel and the game answer."""
    # Playit routes on the handshake host and resets anything but its own
    # hostname, which clients send after following the SRV record.
    name = host.encode()
    handshake = (
        b"\x00\x8b\x06" + bytes([len(name)]) + name + port.to_bytes(2, "big") + b"\x01"
    )
    with socket.create_connection((host, port), timeout=10) as conn:
        conn.settimeout(10)
        conn.sendall(bytes([len(handshake)]) + handshake + b"\x01\x00")
        with conn.makefile("rb") as stream:
            if number(stream) > 2097152 or number(stream) != 0:
                raise ValueError("Bad status frame")
            size = number(stream)
            if size > 2097152:
                raise ValueError("Bad status length")
            status = json.loads(stream.read(size))
    if not isinstance(status.get("players"), dict):
        raise ValueError("Status without players")
    return status


def problems() -> list[str]:
    found = []
    try:
        game_status(*game_address())
    except (OSError, EOFError, ValueError, KeyError, TypeError) as exc:
        found.append(f"Game at mc.rupan.dev did not answer a status ping ({exc!r})")
    try:
        with urlopen(SITE, timeout=10) as response:
            json.load(response)
    except (OSError, ValueError) as exc:
        found.append(f"Website {SITE} failed ({exc!r})")
    return found


def transition(
    failures: int, alerted: bool, found: list[str]
) -> tuple[int, bool, str | None]:
    """Return the new failure count, alert state and any email subject to send."""
    if found:
        failures += 1
        if failures >= DOWN_AFTER and not alerted:
            return failures, True, "goops server is down"
        return failures, alerted, None
    if alerted:
        return 0, False, "goops server is back up"
    return 0, False, None


def outage_mail(subject: str, found: list[str], since: float) -> dict:
    started = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(since))
    detail = "\n".join(found) if found else "Both checks pass again."
    return {
        "from": "goops server <alerts@rupan.dev>",
        "to": ["rupanpandyan@gmail.com"],
        "subject": subject,
        "text": f"{subject}.\n\nFirst failed check: {started}\n\n{detail}\n\n"
        "Checked every minute from the cluster through the public Playit address "
        "and mc.rupan.dev.",
    }


def watch() -> None:
    failures, alerted, since = 0, False, 0.0
    while True:
        found = problems()
        if found and not failures:
            since = time.time()
        if found:
            print("Outage check failed:", "; ".join(found))
        failures, alerted, subject = transition(failures, alerted, found)
        while subject:
            try:
                deliver(
                    outage_mail(subject, found, since),
                    subject + str(since),
                    Path("/credentials/key").read_text().strip(),
                )
                print("Email accepted:", subject)
                subject = None
            except (OSError, ValueError, TypeError):
                print("Outage email failed, retrying")
                time.sleep(60)
        time.sleep(60)


def poll() -> bool:
    with urlopen(QUEUE + "/pending", timeout=5) as response:
        items = json.load(response)
    if not items:
        return False
    send(items, Path("/credentials/key").read_text().strip())
    for stamp, name in items:
        with urlopen(Request(f"{QUEUE}/sent/{stamp}/{name}", data=b""), timeout=5):
            pass
    print("Email accepted for", len(items), "request(s)")
    return True


if __name__ == "__main__":
    Thread(target=watch, daemon=True).start()
    while True:
        try:
            # Batch bursts and limit sustained delivery to one email per five minutes.
            time.sleep(300 if poll() else 30)
        except HTTPError as exc:
            print("Notification endpoint returned", exc.code)
            time.sleep(60)
        except (OSError, ValueError, TypeError):
            print("Notification unavailable, retrying")
            time.sleep(60)

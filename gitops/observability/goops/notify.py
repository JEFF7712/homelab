"""Deliver a bounded batch of pending requests, with retries after outages."""

import hashlib
import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

QUEUE = "http://join.minecraft:8082"
INBOX = "https://mc-requests.rupan.dev/"


def send(items: list[list[str]], key: str) -> None:
    if (
        not items
        or len(items) > 25
        or not all(
            re.fullmatch("[0-9]{1,22}", stamp)
            and re.fullmatch("[A-Za-z0-9_]{3,16}", name)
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
        "text": f"New Minecraft Java join requests\n\n{names}\n\nConfirm the names with your friends, then approve or reject them in your private inbox.\n\n{INBOX}",
    }
    digest = hashlib.sha256(json.dumps(items).encode()).hexdigest()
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

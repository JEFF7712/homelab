"""Post a failing CI report to ntfy.

Labels: `registry-drift` (a registry verify report) and `vip-dataplane` (an
`opnsense_reconciler.dataplane --report` result), `switch-drift` (the
read-only managed-switch check), `wled-drift` (`scripts.wled check
--report`) and `home-assistant-drift` (`scripts.home_assistant verify --json`).
The report is the artifact of
record; this only summarises it, using the same ntfy transport as
`scripts.deploy_fleet` so failures reach one channel.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
from collections.abc import Sequence
from urllib.error import URLError
from urllib.request import Request, urlopen

MAX_LISTED = 10
# ntfy rejects a message over a few KiB with a 400, and skopeo's own text is
# long and repetitive, so reasons are condensed before they are sent.
MAX_REASON = 220
MAX_MESSAGE = 3500


def reason_for(item: dict) -> str:
    """One failure reason, stripped of the tool's own noise and bounded."""
    reasons = item.get("errors") or []
    text = "; ".join(str(value) for value in reasons) or "unknown"
    # `time="..." level=fatal msg="..."` prefixes are repeated per image and
    # carry nothing the reason does not already say.
    text = re.sub(r'time="[^"]*"\s*', "", text)
    text = re.sub(r"level=\w+\s*", "", text)
    text = re.sub(r'\bmsg="?', "", text)
    text = text.replace('\\"', "").rstrip('"')
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_REASON:
        # Keep both ends: skopeo puts the cause last ("... authentication
        # required"), so a plain head truncation would cut off the only part
        # worth reading.
        head = int(MAX_REASON * 0.45)
        tail = MAX_REASON - head - len(" ... ")
        text = f"{text[:head].rstrip()} ... {text[-tail:].lstrip()}"
    return text


def summarise(report: dict) -> tuple[str, str]:
    images = report.get("images", [])
    failed = [
        item
        for item in images
        if item.get("status") not in {"verified", "indeterminate"}
    ]
    # A record the check could not reach is not evidence of drift, so it is
    # called out separately rather than folded into a phantom failure count.
    indeterminate = [item for item in images if item.get("status") == "indeterminate"]
    lines = [
        f"{len(failed)} of {len(images)} locked images failed verification.",
        "",
    ]
    for item in failed[:MAX_LISTED]:
        lines.append(f"{item['id']}: {reason_for(item)}")
    if len(failed) > MAX_LISTED:
        lines.append(f"... and {len(failed) - MAX_LISTED} more")
    if indeterminate:
        lines.append("")
        lines.append(
            f"{len(indeterminate)} image(s) were inconclusive because the registry "
            "was unreachable or intercepted, not because they drifted:"
        )
        for item in indeterminate[:MAX_LISTED]:
            lines.append(f"{item['id']}: {reason_for(item)}")
        if len(indeterminate) > MAX_LISTED:
            lines.append(f"... and {len(indeterminate) - MAX_LISTED} more")
    if failed:
        lines.append("")
        lines.append(
            "Untagged manifests are collectable by default on this registry, so a "
            "missing digest is a pull-time outage, not just a stale lock."
        )
    title = (
        f"Registry drift: {len(failed)} image(s) unverified"
        if failed
        else f"Registry check inconclusive: {len(indeterminate)} unreachable"
        if indeterminate
        else "Registry drift: no failures"
    )
    message = "\n".join(lines)
    if len(message) > MAX_MESSAGE:
        message = message[: MAX_MESSAGE - 4].rstrip() + "\n…"
    return title, message


def summarise_dataplane(report: dict) -> tuple[str, str]:
    """A load-balancer VIP probe that crossed OPNsense and got no answer."""
    unreachable = [str(url) for url in report.get("unreachable", [])]
    checked = report.get("checked", len(unreachable))
    lines = [f"{len(unreachable)} of {checked} LoadBalancer VIPs did not answer:", ""]
    lines.extend(unreachable[:MAX_LISTED])
    lines += [
        "",
        "If the Cilium BGP peers are established, FRR on OPNsense is holding the "
        "routes without installing them: restart FRR (Services, FRR), then rerun "
        "opnsense-plan. docs/runbooks/opnsense-bgp-proof.md",
    ]
    return f"VIP data plane down: {len(unreachable)} unreachable", "\n".join(lines)


def summarise_switches(report: dict) -> tuple[str, str]:
    switches = report.get("switches", {})
    lines = []
    for name in ("downstairs", "upstairs"):
        result = switches.get(
            name, {"status": "error", "errors": ["Missing switch result"]}
        )
        status = result.get("status", "error")
        if status == "drift":
            review = result.get("review", {})
            lines.append(
                f"{name}: drift ({len(review.get('changes', []))} setting change(s), {review.get('imports', 0)} outstanding import(s))"
            )
        elif status != "unchanged":
            lines.append(f"{name}: check failed: {reason_for(result)}")
    if not lines:
        return "Switch drift: no changes", "Both switches match the declared inventory."
    lines += [
        "",
        "Read-only check; no switch settings were applied. Inspect the protected CI report and docs/runbooks/switches.md.",
    ]
    return "Switch drift or check failure", "\n".join(lines)[:MAX_MESSAGE]


def summarise_wled(report: dict) -> tuple[str, str]:
    failing = [c for c in report.get("controllers", []) if c.get("status") != "ok"]
    if not failing:
        return (
            "WLED drift: no changes",
            "Every controller matches config/wled/controllers.json.",
        )
    lines = []
    for item in failing:
        lines.append(
            f"{item.get('name')} ({item.get('address')}): {item.get('status')}"
        )
        lines.extend(
            f"  {problem}" for problem in item.get("problems", [])[:MAX_LISTED]
        )
    lines += [
        "",
        "Read-only check; nothing was changed. Fix with `python -m scripts.wled "
        "apply <name>` (skills/wled-controller/SKILL.md).",
    ]
    return f"WLED drift: {len(failing)} controller(s)", "\n".join(lines)[:MAX_MESSAGE]


def summarise_home_assistant(report: dict) -> tuple[str, str]:
    if report.get("status") == "verified":
        return "Home Assistant drift: none", "Every managed resource matches Git."
    mismatches = [str(key) for key in report.get("mismatches", [])]
    if not mismatches:
        return (
            "Home Assistant check failed",
            f"Could not compare with Git: {report.get('error') or report.get('status')}",
        )
    lines = ["Live Home Assistant differs from Git:", ""]
    lines.extend(mismatches[:MAX_LISTED])
    if len(mismatches) > MAX_LISTED:
        lines.append(f"... and {len(mismatches) - MAX_LISTED} more")
    lines += [
        "",
        "Read-only check; nothing was changed. Deploys fail verification until Git "
        "and live agree. docs/runbooks/home-assistant-configuration.md",
    ]
    return (
        f"Home Assistant drift: {len(mismatches)} resource(s)",
        "\n".join(lines)[:MAX_MESSAGE],
    )


SUMMARISERS = {
    "registry-drift": summarise,
    "vip-dataplane": summarise_dataplane,
    "switch-drift": summarise_switches,
    "wled-drift": summarise_wled,
    "home-assistant-drift": summarise_home_assistant,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.ci.notify")
    parser.add_argument("label", choices=sorted(SUMMARISERS))
    parser.add_argument("report", type=pathlib.Path)
    args = parser.parse_args(argv)

    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        print("NTFY_TOPIC is unset, skipping notification", file=sys.stderr)
        return 0

    report = json.loads(args.report.read_text(encoding="utf-8"))
    title, message = SUMMARISERS[args.label](report)
    base = os.getenv("NTFY_URL", "https://ntfy.rupan.dev").rstrip("/")
    headers = {"Title": title, "Priority": "high", "Tags": "skull,warning"}
    token = os.getenv("NTFY_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(
            Request(
                f"{base}/{topic.lstrip('/')}",
                data=message.encode(),
                headers=headers,
                method="POST",
            ),
            timeout=5.0,
        ) as response:
            print(f"notified ntfy: {response.status}", file=sys.stderr)
    except (URLError, TimeoutError, OSError) as error:
        print(f"ntfy notification failed: {error}", file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

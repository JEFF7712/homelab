"""Check and apply WLED controller settings from config/wled/controllers.json.

Every controller gets the shared baseline plus its own settings, written as
dotted /json/cfg paths (a number selects a list element). Addresses come from
the OPNsense DHCP reservations in tofu/opnsense/main.tf.json. The OTA passcode
and fallback AP password live in a SOPS Secret per controller
(home-assistant/<secret>, keys ota-passcode and ap-password); WLED reports
only their lengths, so those are what the check compares. A controller's
`presets` must be contained in its presets.json (keys not listed are free),
so a boot preset survives a factory reset. The shared `library` adds the
same named looks (Evening, Movie, ...) to every controller under the same IDs,
so Home Assistant can pick them by name; each library preset's `seg` is
written once and applied to every segment the controller lists in
`segments` (default [0]).

The agent VM has no route to the IoT VLAN, so every request runs inside the
Home Assistant pod (host networking) through kubectl exec. Secrets travel on
stdin and are never printed. CI runs `check --direct` from the infrastructure
VLAN, which reaches the controllers itself but cannot read the Secrets, so it
skips the password lengths.

  python -m scripts.wled check [name ...] [--direct] [--report PATH]
  python -m scripts.wled apply <name> [--reboot]
  python -m scripts.wled flash <name>
  python -m scripts.wled secret <name>
"""

from __future__ import annotations

import argparse
import base64
import copy
import json
import secrets
import string
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path("config/wled/controllers.json")
RESERVATIONS = Path("tofu/opnsense/main.tf.json")
SECRETS_DIR = Path("gitops/secrets")
SECRETS_KUSTOMIZATION = SECRETS_DIR / "kustomization.yaml"
NAMESPACE = "home-assistant"
POD = [
    "-n",
    NAMESPACE,
    "exec",
    "-i",
    "deploy/home-assistant",
    "-c",
    "home-assistant",
    "--",
]

# Settings that WLED reads only at boot (network identity, LED buses, NTP).
REBOOT_PREFIXES = ("id.", "hw.", "nw.", "ap.", "wifi.", "if.ntp.")
# Lengths of the passwords WLED stores; the values themselves are write-only.
SECRET_LENGTHS = {"ota.pskl": "ota-passcode", "ap.pskl": "ap-password"}
SECRET_FIELDS = {"ota.pskl": "ota.psk", "ap.pskl": "ap.psk"}
STATE_SEGMENT_KEYS = (
    "id", "start", "stop", "on", "bri", "col", "fx", "sx", "ix", "pal",
    "c1", "c2", "c3", "o1", "o2", "o3", "rev", "mi", "grp", "spc", "of",
)  # fmt: skip


@dataclass(frozen=True)
class Controller:
    name: str
    device: str
    secret: str
    settings: dict[str, Any]
    presets: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Drift:
    path: str
    current: Any
    want: Any


def load_config(root: Path = ROOT) -> dict[str, Any]:
    config = json.loads((root / CONFIG).read_text())
    for key in ("firmware", "baseline", "controllers"):
        if not isinstance(config.get(key), dict):
            raise TypeError(f"{CONFIG}: missing object {key!r}")
    for name, entry in config["controllers"].items():
        for key in ("device", "secret", "settings"):
            if key not in entry:
                raise ValueError(f"{CONFIG}: controller {name!r} lacks {key!r}")
        overlap = set(entry["settings"]) & set(config["baseline"])
        if overlap:
            raise ValueError(
                f"{CONFIG}: {name!r} repeats baseline paths {sorted(overlap)}"
            )
        shared = set(entry.get("presets", {})) & set(config.get("library", {}))
        if shared:
            raise ValueError(
                f"{CONFIG}: {name!r} presets reuse library IDs {sorted(shared)}"
            )
    for pid, body in config.get("library", {}).items():
        if not isinstance(body.get("n"), str) or not isinstance(body.get("seg"), dict):
            raise ValueError(f"{CONFIG}: library preset {pid} needs n and a seg object")
    return config


def library_presets(
    library: dict[str, dict[str, Any]], segments: list[int]
) -> dict[str, dict[str, Any]]:
    """The library for one controller: each preset's seg on every segment."""
    expanded = {}
    for pid, body in library.items():
        preset = {key: value for key, value in body.items() if key != "seg"}
        preset["seg"] = [{"id": segment, **body["seg"]} for segment in segments]
        expanded[pid] = preset
    return expanded


def controller(config: dict[str, Any], name: str) -> Controller:
    try:
        entry = config["controllers"][name]
    except KeyError:
        known = ", ".join(sorted(config["controllers"]))
        raise SystemExit(f"unknown controller {name!r} (known: {known})") from None
    return Controller(
        name=name,
        device=entry["device"],
        secret=entry["secret"],
        settings={**config["baseline"], **entry["settings"]},
        presets={
            **library_presets(config.get("library", {}), entry.get("segments", [0])),
            **entry.get("presets", {}),
        },
    )


def address(device: str, root: Path = ROOT) -> str:
    reservations = json.loads((root / RESERVATIONS).read_text())["locals"][
        "dhcpv4_reservations"
    ]
    try:
        return reservations[device]["ip_address"]
    except KeyError:
        raise SystemExit(
            f"{device!r} has no DHCP reservation in {RESERVATIONS}"
        ) from None


_MISSING = object()


def get_path(doc: Any, path: str) -> Any:
    node = doc
    for part in path.split("."):
        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return _MISSING
    return node


def desired(ctrl: Controller, secret: dict[str, str] | None) -> dict[str, Any]:
    want = dict(ctrl.settings)
    if secret is not None:
        for path, key in SECRET_LENGTHS.items():
            want[path] = len(secret[key])
    return want


def drift(cfg: dict[str, Any], want: dict[str, Any]) -> list[Drift]:
    found = []
    for path, value in sorted(want.items()):
        current = get_path(cfg, path)
        if current != value:
            found.append(Drift(path, None if current is _MISSING else current, value))
    return found


def contains(actual: Any, want: Any) -> bool:
    """Whether actual holds every key and list element that want lists."""
    if isinstance(want, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains(actual[key], value)
            for key, value in want.items()
        )
    if isinstance(want, list):
        return (
            isinstance(actual, list)
            and len(actual) >= len(want)
            and all(contains(a, w) for a, w in zip(actual, want, strict=False))
        )
    return actual == want


def preset_drift(presets: dict[str, Any], want: dict[str, dict[str, Any]]) -> list[str]:
    drifting = [
        pid for pid, body in want.items() if not contains(presets.get(pid), body)
    ]
    return sorted(drifting, key=int)


def preset_save_body(pid: str, body: dict[str, Any]) -> dict[str, Any]:
    # "o" makes WLED store this object as the preset instead of the live state.
    return {"psave": int(pid), "o": True, **body}


def _set(target: dict[str, Any], cfg: dict[str, Any], path: str, value: Any) -> None:
    """Set path in the patch, copying whole lists from cfg so WLED sees each element."""
    parts = path.split(".")
    node: Any = target
    source: Any = cfg
    for i, part in enumerate(parts[:-1]):
        nxt = parts[i + 1]
        source = source.get(part) if isinstance(source, dict) else None
        if nxt.isdigit():
            if part not in node:
                node[part] = copy.deepcopy(source) if isinstance(source, list) else []
            items = node[part]
            index = int(nxt)
            while len(items) <= index:
                items.append({})
            rest = ".".join(parts[i + 2 :])
            _set(
                items[index],
                source[index]
                if isinstance(source, list) and index < len(source)
                else {},
                rest,
                value,
            )
            return
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def build_patch(
    cfg: dict[str, Any], drifts: list[Drift], secret: dict[str, str] | None
) -> dict[str, Any]:
    """Build the /json/cfg body that fixes drifts; passwords replace their lengths."""
    patch: dict[str, Any] = {}
    for item in drifts:
        if item.path in SECRET_FIELDS:
            if secret is None:
                raise SystemExit(f"{item.path} needs the controller Secret")
            _set(
                patch, cfg, SECRET_FIELDS[item.path], secret[SECRET_LENGTHS[item.path]]
            )
        else:
            _set(patch, cfg, item.path, item.want)
    if "ota" in patch:
        if secret is None:
            raise SystemExit("OTA settings need the controller Secret")
        # A locked controller accepts OTA fields only with its current passcode;
        # an unlocked one takes this value as the new passcode.
        patch["ota"]["psk"] = secret["ota-passcode"]
    return patch


def needs_reboot(drifts: list[Drift]) -> bool:
    return any(d.path.startswith(REBOOT_PREFIXES) for d in drifts)


def restore_body(state: dict[str, Any]) -> dict[str, Any]:
    segments = [
        {key: seg[key] for key in STATE_SEGMENT_KEYS if key in seg}
        for seg in state.get("seg", [])
    ]
    return {"on": state["on"], "bri": state["bri"], "seg": segments}


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "<redacted>" if k == "psk" else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


# Runs inside the Home Assistant pod with only the standard library. It reads
# one JSON request on stdin and prints one JSON reply.
REMOTE = r"""
import hashlib, json, sys, urllib.request, uuid
req = json.load(sys.stdin)
base = "http://%s/" % req["host"]
def call(path, body=None, timeout=15):
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=timeout))
op = req["op"]
if op == "get":
    out = call(req["path"])
elif op == "post":
    out = call(req["path"], req["body"])
elif op == "flash":
    fw = urllib.request.urlopen(req["url"], timeout=120).read()
    digest = hashlib.sha256(fw).hexdigest()
    if digest != req["sha256"]:
        raise SystemExit("firmware checksum mismatch: %s" % digest)
    b = uuid.uuid4().hex
    body = ("--%s\r\nContent-Disposition: form-data; name=\"update\"; filename=\"fw.bin\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n" % b).encode() + fw + ("\r\n--%s--\r\n" % b).encode()
    r = urllib.request.Request(base + "update", data=body,
                               headers={"Content-Type": "multipart/form-data; boundary=%s" % b})
    page = urllib.request.urlopen(r, timeout=240).read().decode(errors="replace")
    out = {"ok": "Update successful" in page, "page": page[-300:]}
print(json.dumps(out))
"""


class Direct:
    """Plain HTTP from this host, for CI on the infrastructure VLAN."""

    def __init__(self, host: str) -> None:
        self.host = host

    def _call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://{self.host}/{path}",
            data=data,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)

    def get(self, path: str) -> Any:
        return self._call(path)

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return self._call(path, body)


class Pod:
    def __init__(self, host: str) -> None:
        self.host = host

    def _run(self, request: dict[str, Any]) -> Any:
        proc = subprocess.run(
            ["kubectl", *POD, "python3", "-c", REMOTE],
            input=json.dumps({"host": self.host, **request}),
            capture_output=True,
            check=False,
            text=True,
            timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"{self.host}: {proc.stderr.strip().splitlines()[-1:]}")
        return json.loads(proc.stdout)

    def get(self, path: str) -> Any:
        return self._run({"op": "get", "path": path})

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return self._run({"op": "post", "path": path, "body": body})

    def flash(self, firmware: dict[str, Any]) -> Any:
        return self._run(
            {"op": "flash", "url": firmware["url"], "sha256": firmware["sha256"]}
        )

    def wait_back(self, booted_before: float, timeout: float = 120) -> dict[str, Any]:
        """Wait until the controller answers after a reboot started at booted_before."""
        deadline = time.monotonic() + timeout
        time.sleep(5)
        while time.monotonic() < deadline:
            try:
                info = self.get("json/info")
                if info["uptime"] < time.monotonic() - booted_before + 5:
                    return info
            except RuntimeError:
                pass
            time.sleep(3)
        raise SystemExit(f"{self.host} did not come back within {timeout:.0f}s")


def read_secret(name: str) -> dict[str, str] | None:
    proc = subprocess.run(
        ["kubectl", "-n", NAMESPACE, "get", "secret", name, "-o", "json"],
        capture_output=True,
        check=False,
        text=True,
    )
    if proc.returncode != 0:
        if "NotFound" in proc.stderr:
            return None
        raise SystemExit(
            f"cannot read Secret {NAMESPACE}/{name}: {proc.stderr.strip()}"
        )
    data = json.loads(proc.stdout).get("data", {})
    values = {k: base64.b64decode(v).decode() for k, v in data.items()}
    missing = set(SECRET_LENGTHS.values()) - set(values)
    if missing:
        raise SystemExit(f"Secret {NAMESPACE}/{name} lacks {sorted(missing)}")
    return values


def inspect(
    config: dict[str, Any],
    ctrl: Controller,
    client: Direct | Pod,
    secrets_readable: bool,
) -> dict[str, Any]:
    """One controller's report entry: status ok, drift or error, and why."""
    result: dict[str, Any] = {"name": ctrl.name, "address": client.host}
    try:
        secret = read_secret(ctrl.secret) if secrets_readable else None
        info = client.get("json/info")
        drifts = drift(client.get("json/cfg"), desired(ctrl, secret))
        presets = preset_drift(client.get("presets.json"), ctrl.presets)
    except (OSError, RuntimeError, ValueError) as error:
        return {**result, "status": "error", "problems": [f"unreachable: {error}"]}
    problems = [f"{d.path}: {d.current!r} -> {d.want!r}" for d in drifts]
    problems += [f"preset {pid} missing or different" for pid in presets]
    if info["ver"] != config["firmware"]["version"]:
        problems.insert(0, f"firmware {info['ver']} -> {config['firmware']['version']}")
    if secrets_readable and secret is None:
        problems.append(
            f"Secret {NAMESPACE}/{ctrl.secret} not found; passwords unchecked"
        )
    status = "drift" if problems else "ok"
    return {**result, "status": status, "firmware": info["ver"], "problems": problems}


def check(
    config: dict[str, Any], names: list[str], direct: bool, report: Path | None
) -> int:
    results = []
    for name in names or sorted(config["controllers"]):
        ctrl = controller(config, name)
        host = address(ctrl.device)
        client = Direct(host) if direct else Pod(host)
        result = inspect(config, ctrl, client, secrets_readable=not direct)
        results.append(result)
        firmware = f", WLED {result['firmware']}" if "firmware" in result else ""
        print(f"{name} ({host}{firmware}): {result['status']}")
        for line in result["problems"]:
            print(f"  {line}")
    if direct:
        print("passwords unchecked: --direct cannot read the Secrets")
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"controllers": results}, indent=2) + "\n")
    return int(any(r["status"] != "ok" for r in results))


def _reboot_preserving_state(pod: Pod) -> None:
    state = pod.get("json/state")
    started = time.monotonic()
    pod.post("json/state", {"rb": True})
    pod.wait_back(started)
    pod.post("json/state", restore_body(state))


def apply(config: dict[str, Any], name: str, reboot: bool) -> int:
    ctrl = controller(config, name)
    pod = Pod(address(ctrl.device))
    secret = read_secret(ctrl.secret)
    cfg = pod.get("json/cfg")
    want = desired(ctrl, secret)
    if secret is None:
        want = {k: v for k, v in want.items() if not k.startswith("ota.")}
        print(
            f"Secret {NAMESPACE}/{ctrl.secret} not found: leaving OTA and AP passwords alone"
        )
    for pid in preset_drift(pod.get("presets.json"), ctrl.presets):
        print(f"{name}: saving preset {pid}")
        pod.post("json/state", preset_save_body(pid, ctrl.presets[pid]))
    drifts = drift(cfg, want)
    if not drifts:
        print(f"{name}: settings match")
        return int(bool(preset_drift(pod.get("presets.json"), ctrl.presets)))
    patch = build_patch(cfg, drifts, secret)
    print(f"{name}: posting {json.dumps(redact(patch), sort_keys=True)}")
    pod.post("json/cfg", patch)
    time.sleep(2)
    if needs_reboot(drifts):
        if reboot:
            print(f"{name}: rebooting, then restoring its light state")
            _reboot_preserving_state(pod)
        else:
            print(
                f"{name}: some changes take effect after a reboot (rerun with --reboot)"
            )
    left = drift(pod.get("json/cfg"), want)
    for item in left:
        print(f"  still drifting {item.path}: {item.current!r} -> {item.want!r}")
    presets_left = preset_drift(pod.get("presets.json"), ctrl.presets)
    for pid in presets_left:
        print(f"  preset {pid} still missing or different")
    return 1 if left or presets_left else 0


def flash(config: dict[str, Any], name: str) -> int:
    ctrl = controller(config, name)
    pod = Pod(address(ctrl.device))
    firmware = config["firmware"]
    info = pod.get("json/info")
    if info["ver"] == firmware["version"]:
        print(f"{name}: already on WLED {info['ver']}")
        return 0
    secret = read_secret(ctrl.secret)
    if pod.get("json/cfg")["ota"]["lock"]:
        if secret is None:
            raise SystemExit(
                f"{name} is OTA-locked and Secret {ctrl.secret} is missing"
            )
        # Unlock and allow uploads from the pod's subnet; apply restores both.
        pod.post(
            "json/cfg",
            {
                "ota": {
                    "psk": secret["ota-passcode"],
                    "lock": False,
                    "same-subnet": False,
                }
            },
        )
    state = pod.get("json/state")
    started = time.monotonic()
    print(f"{name}: flashing {firmware['asset']} over WLED {info['ver']}")
    result = pod.flash(firmware)
    if not result["ok"]:
        raise SystemExit(f"{name}: upload refused: {result['page']}")
    info = pod.wait_back(started, timeout=180)
    print(f"{name}: back on WLED {info['ver']}")
    pod.post("json/state", restore_body(state))
    status = apply(config, name, reboot=False)
    return status or int(info["ver"] != firmware["version"])


def secret_manifest(name: str, values: dict[str, str]) -> str:
    lines = [
        "apiVersion: v1",
        "kind: Secret",
        "metadata:",
        f"  name: {name}",
        f"  namespace: {NAMESPACE}",
        "type: Opaque",
        "stringData:",
        *(f"  {key}: {json.dumps(value)}" for key, value in values.items()),
    ]
    return "\n".join(lines) + "\n"


def create_secret(config: dict[str, Any], name: str, root: Path = ROOT) -> int:
    ctrl = controller(config, name)
    target = SECRETS_DIR / f"{ctrl.secret}.sops.yaml"
    if (root / target).exists():
        raise SystemExit(f"{target} already exists; rotate by hand")
    alphabet = string.ascii_letters + string.digits
    values = {
        key: "".join(secrets.choice(alphabet) for _ in range(24))
        for key in SECRET_LENGTHS.values()
    }
    proc = subprocess.run(
        ["sops", "--encrypt", "--filename-override", str(target),
         "--input-type", "yaml", "--output-type", "yaml", "/dev/stdin"],
        input=secret_manifest(ctrl.secret, values),
        capture_output=True,
        check=False,
        text=True,
        cwd=root,
    )  # fmt: skip
    if proc.returncode != 0:
        raise SystemExit(f"sops failed: {proc.stderr.strip()}")
    (root / target).write_text(proc.stdout)
    kustomization = root / SECRETS_KUSTOMIZATION
    entry = f"  - {target.name}\n"
    text = kustomization.read_text()
    if entry not in text:
        kustomization.write_text(text.rstrip("\n") + "\n" + entry)
    print(
        f"wrote {target} and listed it in {SECRETS_KUSTOMIZATION}; ship it, then run apply"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check_cmd = sub.add_parser("check")
    check_cmd.add_argument("names", nargs="*")
    check_cmd.add_argument("--direct", action="store_true")
    check_cmd.add_argument("--report", type=Path)
    apply_cmd = sub.add_parser("apply")
    apply_cmd.add_argument("name")
    apply_cmd.add_argument("--reboot", action="store_true")
    sub.add_parser("flash").add_argument("name")
    sub.add_parser("secret").add_argument("name")
    args = parser.parse_args(argv)
    config = load_config()
    if args.command == "check":
        return check(config, args.names, args.direct, args.report)
    if args.command == "apply":
        return apply(config, args.name, args.reboot)
    if args.command == "flash":
        return flash(config, args.name)
    return create_secret(config, args.name)


if __name__ == "__main__":
    sys.exit(main())

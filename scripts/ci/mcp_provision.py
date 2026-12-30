"""Provision the restricted homelab reader from the trusted CI operation.

Bootstrap material stays in root-only tmpfs across retries. Only Flux-encrypted
YAML is released to the observer after both permission checks succeed.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

from scripts import forgejo_provision as org

READER = "homelab-mcp-reader"
GIT = "https://git.rupan.dev"
CI = "http://ci.internal:8000"
CLIENT = "0b07d9b0-bd0a-4634-a0d3-a47f8c2229fb"
REPO = "/repos/JEFF7712/homelab"
NAME = "homelab-mcp-sources"
DIR = "/run/homelab-mcp-bootstrap"
STAGE = "/run/homelab-mcp-sources.sops.yaml"

# Use the running package and the same work directory as forgejo-provision-token.
CREATE = r"""
set -euo pipefail
dir=/run/homelab-mcp-bootstrap
install -d -m 0700 "$dir"
if test ! -s "$dir/created"; then
    export FORGEJO_WORK_DIR=/persist/forgejo FORGEJO_CUSTOM=/persist/forgejo/custom
    for credential in /run/credentials/forgejo.service/FORGEJO__*; do
        if test -e "$credential"; then export "$(basename "$credential")=$credential"; fi
    done
    forgejo="$(readlink -e /proc/$(systemctl show -p MainPID --value forgejo.service)/exe)"
    runuser -u forgejo -- "$forgejo" admin user create --username homelab-mcp-reader \
        --email homelab-mcp-reader@homelab.local --restricted --random-password \
        --random-password-length 40 --must-change-password=false --access-token \
        --access-token-name homelab-mcp --access-token-scopes read:repository > "$dir/new"
    mv "$dir/new" "$dir/created"
fi
cat "$dir/created"
"""


def remote(command: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["ssh", *shlex.split(os.environ["NIX_SSHOPTS"]), org.NAS_HOST, command],
        input=data,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise SystemExit(
            "NAS provisioning failed. Check account ownership and service state."
        )
    return result.stdout


def require(ok: bool, message: str) -> None:
    if not ok:
        raise SystemExit(message)


def check_permissions(value: dict[str, Any]) -> None:
    require(
        value.get("pull") is True
        and value.get("push") is False
        and value.get("admin") is False,
        "Reader must have pull only",
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Grant(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        if tag == "input" and fields.get("type") == "hidden":
            self.fields[fields.get("name") or ""] = fields.get("value") or ""


def request(
    opener: Any, url: str, form: dict[str, str] | None = None, **headers: str
) -> tuple[str, str]:
    require(
        urllib.parse.urlsplit(url).netloc in ("git.rupan.dev", "ci.internal:8000")
        and url.startswith((GIT + "/", CI + "/")),
        "Unexpected login destination",
    )
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    if url.startswith(GIT + "/"):
        headers.update({"Origin": GIT, "Referer": GIT + "/user/login"})
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        response = opener.open(req, timeout=15)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        require(
            response.status in (200, 201, 302, 303),
            f"{urllib.parse.urlsplit(url).path} HTTP {response.status}",
        )
        return response.headers.get("Location", ""), response.read(1048576).decode()


def woodpecker(password: str) -> str:
    session = urllib.request.build_opener(
        NoRedirect(), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    request(session, GIT + "/user/login")
    location, _ = request(
        session, GIT + "/user/login", {"user_name": READER, "password": password}
    )
    require(bool(location), "Reader sign-in failed")
    url, _ = request(session, CI + "/authorize")
    require(
        url.startswith(GIT + "/login/oauth/authorize?"),
        "Unexpected Forgejo OAuth endpoint",
    )
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    require(
        query.get("client_id") == [CLIENT]
        and query.get("redirect_uri") == [CI + "/authorize"]
        and len(query.get("state", [])) == 1,
        "Unexpected Woodpecker client",
    )
    callback, page = request(session, url)
    if not callback:
        grant = Grant()
        grant.feed(page)
        for key in ("client_id", "redirect_uri", "state"):
            require(grant.fields.get(key) == query[key][0], "Unexpected OAuth form")
        callback, _ = request(
            session, GIT + "/login/oauth/grant", {**grant.fields, "granted": "true"}
        )
    require(
        callback.startswith(CI + "/authorize?")
        and urllib.parse.parse_qs(urllib.parse.urlsplit(callback).query).get("state")
        == query["state"],
        "Unexpected callback",
    )
    target, _ = request(session, callback)
    require(
        "error" not in target, "Woodpecker refused login. Confirm non-admin enrollment."
    )
    _, user = request(session, CI + "/api/user")
    identity = json.loads(user)
    require(
        identity.get("login") == READER and not identity.get("admin"),
        "Wrong Woodpecker identity",
    )
    _, permissions = request(session, CI + "/api/repos/1/permissions")
    check_permissions(json.loads(permissions))
    _, config = request(session, CI + "/web-config.js")
    csrf = re.search(r'window.WOODPECKER_CSRF = "([^"]+)";', config)
    if not csrf:
        raise SystemExit("No Woodpecker form token")
    _, token = request(session, CI + "/api/user/token", {}, **{"X-CSRF-TOKEN": csrf[1]})
    return token.strip()


def seal(
    tokens: dict[str, str], name: str = NAME, namespace: str = "homelab-mcp"
) -> bytes:
    obj = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "type": "Opaque",
        "stringData": tokens,
    }
    encrypted = subprocess.run(
        [
            "sops",
            "--encrypt",
            "--filename-override",
            f"gitops/secrets/{name}.sops.yaml",
            "--input-type",
            "json",
            "--output-type",
            "yaml",
            "/dev/stdin",
        ],
        input=json.dumps(obj).encode(),
        capture_output=True,
        check=True,
    ).stdout
    require(
        b"sops:" in encrypted
        and all(len(v) > 30 and v.encode() not in encrypted for v in tokens.values()),
        "Encryption failed",
    )
    return encrypted


def main() -> None:
    if remote("if test -s " + STAGE + "; then echo staged; fi").strip():
        print("Encrypted reader Secret already staged")
        return
    account = remote("sudo bash -se", CREATE.encode()).decode()
    pwd = re.search(r"generated random password is '(.+)'", account)
    token = re.search(
        r"Access token was successfully created\.\.\. ([a-f0-9]{40})", account
    )
    if not pwd or not token:
        raise SystemExit("Forgejo did not return a fresh restricted identity")
    print("Created restricted Forgejo reader")
    try:
        owner = org.Forgejo(org.mint())
        user = owner.call("GET", "/users/" + READER)
        require(
            user.get("restricted") is True and not user.get("is_admin"),
            "Unexpected Forgejo identity",
        )
        path = REPO + "/collaborators/" + READER
        owner.call("PUT", path, {"permission": "read"})
    finally:
        org.owner_token("revoke")
    reader = org.Forgejo(token[1])
    check_permissions(reader.call("GET", REPO)["permissions"])
    reader.call("GET", REPO + "/branches/main")
    print("Verified Forgejo repository read")
    pat = woodpecker(pwd[1])
    _, response = request(
        urllib.request.build_opener(NoRedirect()),
        CI + "/api/repos/1/permissions",
        Authorization="Bearer " + pat,
    )
    check_permissions(json.loads(response))
    encrypted = seal({"forgejo": token[1], "woodpecker": pat})
    remote("sudo install -m 0444 /dev/stdin " + STAGE, encrypted)
    remote("sudo unlink " + DIR + "/created")
    print("Verified Woodpecker pull only and staged SOPS ciphertext")


if __name__ == "__main__":
    main()

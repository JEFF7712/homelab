import hashlib
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from scripts.ci.operation import SupersededSource, current_source

FORGEJO_API = "http://git.internal:3000/api/v1/repos/JEFF7712/homelab"
REQUIRED_CONTEXT = "ci/woodpecker/validation-v2"


def _required_contexts() -> list[str]:
    """validation-v2 plus any other context main's protection requires."""
    protection = json.loads(Path("config/ci/forgejo-protection.json").read_text())
    return list(dict.fromkeys([REQUIRED_CONTEXT, *protection["status_check_contexts"]]))


def _change_key(path: str, data: bytes) -> bytes:
    if path == "registry/images.lock.json":
        try:
            payload = json.loads(data)
        except ValueError:
            return data
        if isinstance(payload, dict):
            payload.pop("generated_at", None)
            return json.dumps(payload, sort_keys=True).encode()
    return data


def _api(
    token: str, path: str, *, data: dict | None = None, method: str | None = None
) -> dict:
    payload = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request(
        FORGEJO_API + path,
        data=payload,
        method=method,
        headers={
            "Authorization": f"token {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        return json.loads(body) if body else {}


LEGACY_BRANCH = re.compile(r"registry-promotion/[0-9a-f]{12}-[0-9a-f]{12}")


def superseded_pulls(pulls: list[dict], label: str, branch: str) -> list[dict]:
    """Open promotion PRs this run replaces: same scope, other content.

    Legacy branches keyed by main commit predate scopes; whichever scope runs
    first retires them, and the other scope regenerates its own if needed.
    """
    prefix = f"registry-promotion/{label}-"
    return [
        pull
        for pull in pulls
        if pull["head"]["ref"] != branch
        and (
            pull["head"]["ref"].startswith(prefix)
            or LEGACY_BRANCH.fullmatch(pull["head"]["ref"])
        )
    ]


def _assert_nix_agent_only(changed: list[str]) -> None:
    consumers = {
        "gitops/websites/nixagent/site.yaml",
        "gitops/websites/nixagent/deployment.yaml",
    }
    if set(changed) != consumers | {"registry/images.lock.json"}:
        raise ValueError("Automatic promotion may change only the nix-agent digest")
    for path in sorted(consumers):
        _assert_digest_only(path)
    previous = json.loads(
        subprocess.check_output(
            ["git", "show", "HEAD:registry/images.lock.json"], text=True
        )
    )
    current = json.loads(Path("registry/images.lock.json").read_text())
    previous.pop("generated_at", None)
    current.pop("generated_at", None)
    previous_images = previous.get("images", [])
    current_images = current.get("images", [])
    old_target = [
        item
        for item in previous_images
        if item.get("destination_repository") == "apps/nix-agent-site"
    ]
    new_target = [
        item
        for item in current_images
        if item.get("destination_repository") == "apps/nix-agent-site"
    ]
    if len(old_target) != 1 or len(new_target) != 1:
        raise ValueError("Automatic promotion requires one locked nix-agent image")
    previous["images"] = sorted(
        (
            item
            for item in previous_images
            if item.get("destination_repository") != "apps/nix-agent-site"
        ),
        key=lambda item: json.dumps(item, sort_keys=True),
    )
    current["images"] = sorted(
        (
            item
            for item in current_images
            if item.get("destination_repository") != "apps/nix-agent-site"
        ),
        key=lambda item: json.dumps(item, sort_keys=True),
    )
    if previous != current or old_target == new_target:
        raise ValueError("Automatic promotion changed unrelated lock policy")


DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _assert_digest_only(path: str) -> None:
    previous = subprocess.check_output(["git", "show", f"HEAD:{path}"], text=True)
    if DIGEST.sub("sha256:", previous) != DIGEST.sub("sha256:", Path(path).read_text()):
        raise ValueError(f"Automatic promotion changed more than digests in {path}")


def _assert_first_party_digests_only(changed: list[str]) -> None:
    """Automatic first-party promotion may only move first-party digests.

    GitOps consumers must differ from HEAD only in digests and the lock only
    in records for first-party (apps/) repositories. Anything else, such as a
    new repository, a policy field, or another image, needs a human.
    """
    allowed_static = {"registry/images.lock.json"}
    for path in changed:
        if path in allowed_static:
            continue
        if not (path.startswith("gitops/") and path.endswith((".yaml", ".yml"))):
            raise ValueError(f"Automatic promotion may not change {path}")
        _assert_digest_only(path)
    if "registry/images.lock.json" in changed:
        previous = json.loads(
            subprocess.check_output(
                ["git", "show", "HEAD:registry/images.lock.json"], text=True
            )
        )
        current = json.loads(Path("registry/images.lock.json").read_text())

        def others(lock: dict) -> tuple[list[str], dict]:
            lock = dict(lock)
            lock.pop("generated_at", None)
            images = lock.pop("images", [])
            first_party = sorted(
                item["id"]
                for item in images
                if item.get("destination_repository", "").startswith("apps/")
            )
            lock["images"] = sorted(
                (
                    item
                    for item in images
                    if not item.get("destination_repository", "").startswith("apps/")
                ),
                key=lambda item: json.dumps(item, sort_keys=True),
            )
            return first_party, lock

        if others(previous) != others(current):
            raise ValueError("Automatic promotion changed non-first-party lock policy")


def required_states(token: str, sha: str) -> list[str | None]:
    """The latest state of each required context on a commit, None if unset."""
    # Forgejo reports "statuses": null before the first status lands.
    statuses = _api(token, f"/commits/{sha}/status").get("statuses") or []
    states = []
    for context in _required_contexts():
        latest = max(
            (item for item in statuses if item.get("context") == context),
            key=lambda item: item.get("updated_at", ""),
            default=None,
        )
        states.append(latest.get("status") if latest else None)
    return states


def advance_pull(token: str, pull: dict, *, rebase: bool = True) -> str:
    """Take one step toward merging a PR on its required checks.

    Returns "merged", "pending" while checks run, or "behind" when the merge
    was refused for an outdated head and `rebase` is false. A run used to
    wait here for up to 30 minutes, past the 15-minute promote schedule, so
    the next run failed as an overlap while this one held a trusted CI slot
    (2026-12-16 to 22); now the next run picks the open PR up again.
    """
    number = int(pull["number"])
    current = _api(token, f"/pulls/{number}")
    states = required_states(token, current["head"]["sha"])
    if any(state in {"failure", "error"} for state in states):
        raise ValueError("Required homelab validation failed for promotion PR")
    if not all(state == "success" for state in states):
        print(f"Awaiting required validation on PR #{number}; a later run merges it")
        return "pending"
    try:
        _api(token, f"/pulls/{number}/merge", data={"Do": "merge"})
    except urllib.error.HTTPError as error:
        if (
            error.code != 405
            or b"head branch is behind the base branch" not in error.read()
        ):
            raise
        if not rebase:
            return "behind"
        _api(token, f"/pulls/{number}/update?style=rebase", data={})
        print(f"Rebased PR #{number} onto main; a later run merges it once validated")
        return "pending"
    print(f"Required validation passed; merged PR #{number}")
    return "merged"


def main() -> None:
    try:
        current_source(dict(os.environ))
    except SupersededSource:
        if os.environ.get("CI_PIPELINE_EVENT") == "deployment":
            raise
        print("Skipping promotion: main moved on; the newer commit promotes")
        return
    changed = subprocess.check_output(
        ["git", "diff", "--name-only", "--", "registry/images.lock.json", "gitops"],
        text=True,
    ).splitlines()
    if not changed:
        return
    scope = os.environ.get("CI_AUTO_MERGE_PROMOTION", "")
    auto_merge = scope in {"nix-agent-site", "first-party"}
    if scope == "nix-agent-site":
        _assert_nix_agent_only(changed)
    elif scope == "first-party":
        _assert_first_party_digests_only(changed)
    if any(not Path(path).is_file() for path in changed):
        raise ValueError("Promotion cannot delete files")
    content = b"".join(
        path.encode() + b"\0" + _change_key(path, Path(path).read_bytes())
        for path in sorted(changed)
    )
    # Keyed by scope and content, not by main commit: a rerun on a newer main
    # with the same promotion finds its open PR instead of opening another.
    label = scope or "review"
    branch = f"registry-promotion/{label}-{hashlib.sha256(content).hexdigest()[:12]}"
    token = os.environ["FORGEJO_PUBLISH_TOKEN"]
    base = "https://git.rupan.dev/api/v1/repos/JEFF7712/homelab/pulls"
    headers = {"Content-Type": "application/json", "Authorization": f"token {token}"}
    request = urllib.request.Request(base + "?state=open&limit=100", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        pulls = json.load(response)
    existing = next((pull for pull in pulls if pull["head"]["ref"] == branch), None)
    for pull in superseded_pulls(pulls, label, branch):
        _api(
            token, f"/pulls/{pull['number']}", data={"state": "closed"}, method="PATCH"
        )
        print(f"Closed superseded promotion PR #{pull['number']}")
    if existing:
        print(f"Promotion is already awaiting review: {existing['html_url']}")
        if auto_merge:
            advance_pull(token, existing)
        return
    subprocess.run(["git", "add", "--", *changed], check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Homelab CI",
            "-c",
            "user.email=ci@rupan.dev",
            "commit",
            "-m",
            "registry: promote first-party image digests",
        ],
        check=True,
    )
    with tempfile.TemporaryDirectory(prefix="forgejo-publish-") as temporary:
        helper = Path(temporary) / "credential"
        helper.write_text(
            '#!/usr/bin/env bash\nif [[ $1 == get ]]; then\n  printf "%s\\n" "username=$CI_PUBLISH_USERNAME" "password=$CI_PUBLISH_TOKEN"\nfi\n'
        )
        helper.chmod(0o700)
        subprocess.run(
            [
                "git",
                "-c",
                "credential.helper=",
                "-c",
                f"credential.https://git.rupan.dev.helper={helper}",
                "push",
                "https://git.rupan.dev/JEFF7712/homelab.git",
                f"HEAD:refs/heads/{branch}",
            ],
            check=True,
            env=dict(
                os.environ,
                CI_PUBLISH_TOKEN=token,
                CI_PUBLISH_USERNAME="homelab-publisher",
            ),
        )
    request = urllib.request.Request(
        base,
        data=json.dumps(
            {
                "base": "main",
                "head": branch,
                "title": "registry: promote first-party image digests",
            }
        ).encode(),
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        pull = json.load(response)
    print(f"Promotion is ready for review: {pull['html_url']}")
    if auto_merge:
        print("A later promote run merges it once the required checks pass")


if __name__ == "__main__":
    main()

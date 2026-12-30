"""Enforce protected targets before granting the Claude connector repo write.

Only add missing release rules. Preserve all existing main checks and never
relax a rule. Existing conflicting rules block provisioning.
"""

from __future__ import annotations

import re
from typing import Any

from scripts import forgejo_provision as org
from scripts.ci.mcp_provision import CREATE, DIR, READER, remote, require, seal

REPOS = ("homelab", "pod-agent", "nix-agent")
BOT = "claude"
STAGE = "/run/forgejo-mcp.sops.yaml"
RELEASE = "release/**"


def check_rule(rule: dict[str, Any]) -> None:
    require(
        rule.get("enable_push") is False and not rule.get("unprotected_file_patterns"),
        "A protected branch permits direct pushes",
    )


def protect(owner: org.Forgejo, repo: str) -> None:
    require(repo in REPOS, "Unexpected repository")
    base = "/repos/JEFF7712/" + repo
    rules = owner.call("GET", base + "/branch_protections?limit=50")
    require(len(rules) < 50, "Too many branch rules to verify")
    by_name = {x.get("rule_name") or x["branch_name"]: x for x in rules}
    require(
        "main" in by_name and owner.call("GET", base)["default_branch"] == "main",
        "Missing protected main",
    )
    check_rule(by_name["main"])
    for name, rule in by_name.items():
        if name.startswith("release/"):
            check_rule(rule)
    if RELEASE not in by_name:
        owner.call(
            "POST",
            base + "/branch_protections",
            {
                "rule_name": RELEASE,
                "branch_name": RELEASE,
                "enable_push": False,
                "apply_to_admins": True,
                "enable_merge_whitelist": True,
                "merge_whitelist_usernames": ["rupan"],
            },
        )
    refreshed = owner.call("GET", base + "/branch_protections?limit=50")
    release = [
        x for x in refreshed if (x.get("rule_name") or x["branch_name"]) == RELEASE
    ]
    require(len(release) == 1, "Missing release protection")
    check_rule(release[0])
    print(f"Verified branch protection on JEFF7712/{repo}")


def verify_bot(bot: org.Forgejo, repo: str) -> None:
    base = "/repos/JEFF7712/" + repo
    permissions = bot.call("GET", base)["permissions"]
    require(
        permissions.get("push") is True and permissions.get("admin") is False,
        "Unexpected bot permission",
    )
    main = False
    for page in range(1, 101):
        branches = bot.call("GET", f"{base}/branches?limit=50&page={page}")
        if not branches:
            break
        for branch in branches:
            name = branch["name"]
            if name == "main" or name.startswith("release/"):
                require(
                    branch.get("protected") is True
                    and branch.get("user_can_push") is False,
                    "Bot can push a protected branch",
                )
                main = main or name == "main"
    else:
        raise SystemExit("Incomplete branch inventory")
    require(main, "Missing main")


def main() -> None:
    if remote("if test -s " + STAGE + "; then echo staged; fi").strip():
        print("Encrypted bot credential already staged")
        return
    directory = DIR + "-claude"
    create = (
        CREATE.replace(DIR, directory)
        .replace(READER, BOT)
        .replace("read:repository", "write:repository,write:issue")
    )
    account = remote("sudo bash -se", create.encode()).decode()
    match = re.search(
        r"Access token was successfully created\.\.\. ([a-f0-9]{40})", account
    )
    if not match:
        raise SystemExit("Failed to create fresh Claude identity")
    bot = org.Forgejo(match[1])
    try:
        owner = org.Forgejo(org.mint())
        user = owner.call("GET", "/users/" + BOT)
        require(
            user.get("restricted") is True and not user.get("is_admin"),
            "Expected restricted bot",
        )
        for repo in REPOS:
            protect(owner, repo)
        for repo in REPOS:
            owner.call(
                "PUT",
                f"/repos/JEFF7712/{repo}/collaborators/{BOT}",
                {"permission": "write"},
            )
            verify_bot(bot, repo)
    finally:
        org.owner_token("revoke")
    encrypted = seal({"token": match[1]}, "forgejo-mcp", "forgejo-mcp")
    remote("sudo install -m 0444 /dev/stdin " + STAGE, encrypted)
    remote("sudo unlink " + directory + "/created")
    print("Staged encrypted Claude credential")


if __name__ == "__main__":
    main()

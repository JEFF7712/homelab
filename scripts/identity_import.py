"""Seed passwordless accounts from the existing Access grants, without merging by email."""

import argparse
import inspect
import json
import subprocess
from pathlib import Path
from typing import Any

POLICIES = Path("tofu/cloudflare-access/policies.tf.json")
GROUPS = {"main_rupan": "owner", "friends": "friends", "roommates": "roommates"}


def accounts(policies: dict[str, Any]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for key, role in GROUPS.items():
        policy = policies[key]
        if (
            policy["decision"] != "allow"
            or policy.get("exclude")
            or policy.get("require")
        ):
            raise ValueError(f"Unsupported Access constraints in {key}")
        if key == "main_rupan" and len(policy["include"]) != 1:
            raise ValueError("Expected one owner")
        for rule in policy["include"]:
            if set(rule) != {"email"}:
                raise ValueError(f"Unexpected selector in {key}")
            email = rule["email"]["email"].strip().lower()
            if email.count("@") != 1 or not all(email.split("@")):
                raise ValueError(f"Invalid address in {key}")
            roles = result.setdefault(email, [])
            if role in roles:
                raise ValueError(f"Duplicate address in {key}")
            roles.append(role)
    return result


def portal() -> None:
    from authentik.core.models import Application, Group
    from authentik.flows.models import Flow, FlowStageBinding
    from authentik.policies.models import PolicyBinding
    from authentik.stages.authenticator_static.models import AuthenticatorStaticStage
    from authentik.stages.authenticator_validate.models import (
        AuthenticatorValidateStage,
    )
    from authentik.stages.identification.models import IdentificationStage
    from authentik.stages.user_login.models import UserLoginStage

    setup = AuthenticatorStaticStage.objects.get(
        name="default-authenticator-static-setup"
    )
    setup.token_length = max(24, setup.token_length)
    setup.save(update_fields=["token_length"])
    recovery, created = Flow.objects.get_or_create(
        slug="homelab-recovery",
        designation="recovery",
        authentication="require_unauthenticated",
        defaults={
            "name": "Recover access",
            "title": "Sign in with a saved recovery code",
        },
    )
    identify, _ = IdentificationStage.objects.get_or_create(
        name="homelab-recovery-email",
        user_fields=["email"],
        show_matched_user=False,
        pretend_user_exists=True,
        password_stage=None,
        webauthn_stage=None,
    )
    codes, _ = AuthenticatorValidateStage.objects.get_or_create(
        name="homelab-recovery-code",
        device_classes=["static"],
        last_auth_threshold="seconds=0",
        not_configured_action="deny",
    )
    finish, _ = UserLoginStage.objects.get_or_create(
        name="homelab-recovery-session",
        session_duration="minutes=15",
        remember_me_offset="seconds=0",
    )
    expected = [identify, codes, finish]
    if created:
        for order, stage in enumerate(expected, 1):
            FlowStageBinding.objects.create(
                target=recovery, stage=stage, order=order * 10
            )
    bindings = FlowStageBinding.objects.filter(target=recovery).order_by("order")
    if list(bindings.values_list("stage_id", flat=True)) != [
        s.pk for s in expected
    ] or any(b.bindings.exists() for b in bindings):
        raise ValueError("Unexpected recovery stages or conditional bindings")
    login = IdentificationStage.objects.get(
        name="default-authentication-identification"
    )
    if login.recovery_flow_id not in (None, recovery.pk):
        raise ValueError("Review existing recovery flow")
    login.recovery_flow = recovery
    login.save(update_fields=["recovery_flow"])

    owner = Group.objects.get(name="homelab-owner", is_superuser=False)
    for slug, title, category, url, description in (
        ("cloudflare", "Cloudflare Access", "", "", ""),
        (
            "karakeep",
            "Karakeep",
            "Library",
            "https://karakeep.rupan.dev/",
            "Saved bookmarks and reading lists",
        ),
        ("romm", "RomM", "Library", "https://romm.rupan.dev/", "Retro games"),
        (
            "audiobookshelf",
            "Audiobookshelf",
            "Library",
            "https://audiobooks.rupan.dev/auth/openid?callback=%2Faudiobookshelf%2F",
            "Audiobooks and podcasts",
        ),
        (
            "immich",
            "Immich",
            "Library",
            "https://photos.rupan.dev/",
            "Photos and videos",
        ),
        (
            "jellyfin",
            "Jellyfin",
            "Library",
            "https://jellyfin.rupan.dev/sso/OID/start/Authentik",
            "Movies, shows and music",
        ),
        (
            "gameyfin",
            "Gameyfin",
            "Library",
            "https://games.rupan.dev/loginredirect",
            "PC games",
        ),
        (
            "grafana",
            "Grafana",
            "Operations",
            "https://grafana.rupan.dev/login/generic_oauth",
            "Server dashboards",
        ),
        (
            "forgejo",
            "Forgejo",
            "Operations",
            "https://git.rupan.dev/user/oauth2/Authentik",
            "Source code and issues",
        ),
        (
            "woodpecker",
            "Woodpecker",
            "Operations",
            "https://ci.rupan.dev/authorize",
            "Builds and deployments",
        ),
        (
            "homelab-security",
            "My devices",
            "Account",
            "https://auth.rupan.dev/if/user/#/settings",
            "Manage passkeys and recovery codes",
        ),
    ):
        if slug in ("woodpecker", "homelab-security"):
            app, new = Application.objects.get_or_create(
                slug=slug, provider=None, defaults={"name": title}
            )
            group = (
                owner
                if slug == "woodpecker"
                else Group.objects.get_or_create(name="service-portal")[0]
            )
            if group.is_superuser:
                raise ValueError("Unexpected administrative group")
            if new:
                PolicyBinding.objects.create(target=app, group=group, order=0)
            PolicyBinding.objects.get(
                target=app, group=group, enabled=True, negate=False, dry_run=False
            )
            if app.bindings.count() != 1:
                raise ValueError("Unexpected dashboard grant")
            if slug == "homelab-security":
                from authentik.core.models import User

                for user in User.objects.filter(
                    path__in=["homelab/access", "homelab/photos"]
                ):
                    user.groups.add(group)
        else:
            app = Application.objects.get(slug=slug, provider__name="Homelab " + slug)
        app.name = title
        app.group = category
        app.meta_launch_url = url
        app.meta_description = description
        app.meta_hide = slug == "cloudflare"
        app.save()


def providers() -> None:
    from authentik.core.models import Application, Group
    from authentik.crypto.models import CertificateKeyPair
    from authentik.flows.models import Flow
    from authentik.policies.models import PolicyBinding
    from authentik.providers.oauth2.models import (
        GrantType,
        OAuth2Provider,
        RedirectURI,
        RedirectURIMatchingMode,
        ScopeMapping,
    )

    owner = Group.objects.get(name="homelab-owner", is_superuser=False)
    signing = CertificateKeyPair.objects.get(name="authentik Self-signed Certificate")
    authorization = Flow.objects.get(
        slug="default-provider-authorization-implicit-consent"
    )
    invalidation = Flow.objects.get(slug="default-provider-invalidation-flow")
    email, _ = ScopeMapping.objects.get_or_create(
        name="Homelab confirmed email",
        defaults={
            "scope_name": "email",
            "expression": 'return {"email": request.user.email, "email_verified": request.user.attributes.get("confirmed_address") == request.user.email}',
        },
    )
    scopes = [email] + [
        ScopeMapping.objects.get(
            managed="goauthentik.io/providers/oauth2/scope-" + scope
        )
        for scope in ("openid", "profile")
    ]
    for slug, callbacks in {
        "cloudflare": ["https://rupan.cloudflareaccess.com/cdn-cgi/access/callback"],
        "karakeep": ["https://karakeep.rupan.dev/api/auth/callback/custom"],
        "romm": ["https://romm.rupan.dev/api/oauth/openid"],
        "grafana": ["https://grafana.rupan.dev/login/generic_oauth"],
        "gameyfin": ["https://games.rupan.dev/login/oauth2/code/oidc"],
        "forgejo": ["https://git.rupan.dev/user/oauth2/Authentik/callback"],
        "jellyfin": ["https://jellyfin.rupan.dev/sso/OID/redirect/Authentik"],
        "audiobookshelf": [
            "https://audiobooks.rupan.dev/auth/openid/callback",
            "https://audiobooks.rupan.dev/auth/openid/mobile-redirect",
        ],
        "immich": [
            "https://photos.rupan.dev" + path
            for path in ("/auth/login", "/user-settings", "/api/oauth/mobile-redirect")
        ],
    }.items():
        name = "Homelab " + slug
        provider, created = OAuth2Provider.objects.get_or_create(
            name=name,
            defaults={
                "signing_key": signing,
                "authorization_flow": authorization,
                "invalidation_flow": invalidation,
                "grant_types": [GrantType.AUTHORIZATION_CODE, GrantType.REFRESH_TOKEN],
            },
        )
        if created:
            provider.redirect_uris = [
                RedirectURI(RedirectURIMatchingMode.STRICT, url) for url in callbacks
            ]
            provider.save()
            provider.property_mappings.set(scopes)
            app = Application.objects.create(slug=slug, name=name, provider=provider)
            PolicyBinding.objects.create(target=app, group=owner, order=0)
        else:
            app = Application.objects.get(slug=slug, provider=provider)
            PolicyBinding.objects.get(
                target=app, group=owner, enabled=True, negate=False, dry_run=False
            )
            if [uri.url for uri in provider.redirect_uris] != callbacks or any(
                uri.matching_mode != RedirectURIMatchingMode.STRICT
                for uri in provider.redirect_uris
            ):
                raise ValueError(f"Review existing bindings and callbacks for {slug}")
        # A service grant is separate from the imported Access membership.
        # New groups are empty until the corresponding app link is checked.
        audiences = {
            "cloudflare": "service-games-access",
            "gameyfin": "service-games-access",
            "jellyfin": "service-jellyfin",
            "immich": "service-photos",
        }
        if slug in audiences:
            group, _ = Group.objects.get_or_create(name=audiences[slug])
            if group.is_superuser or app.policy_engine_mode != "any":
                raise ValueError("Unexpected service policy")
            if not app.bindings.filter(group=group).exists():
                if group.users.exists():
                    raise ValueError("Review preexisting service members")
                PolicyBinding.objects.create(target=app, group=group, order=10)
            PolicyBinding.objects.get(
                target=app, group=group, enabled=True, negate=False, dry_run=False
            )
        if app.bindings.count() != 1 + int(slug in audiences):
            raise ValueError(f"Review existing grants for {slug}")


def seed(entries: dict[str, list[str]], apply: bool) -> None:
    # Executed by ak shell inside the pinned worker.
    from authentik.core.models import (
        USER_ATTRIBUTE_CHANGE_EMAIL,
        USER_ATTRIBUTE_CHANGE_USERNAME,
        Group,
        User,
    )
    from authentik.flows.models import Flow, FlowStageBinding
    from authentik.stages.authenticator_validate.models import (
        AuthenticatorValidateStage,
    )
    from authentik.stages.authenticator_webauthn.models import (
        AuthenticatorWebAuthnStage,
    )
    from authentik.stages.identification.models import IdentificationStage
    from authentik.stages.user_login.models import UserLoginStage
    from django.db import transaction
    from django.db.models import Q

    created = 0
    with transaction.atomic():
        registration = AuthenticatorWebAuthnStage.objects.get(
            name="default-authenticator-webauthn-setup"
        )
        registration.user_verification = "required"
        registration.resident_key_requirement = "required"
        registration.save()
        validation = AuthenticatorValidateStage.objects.get(
            name="default-authentication-mfa-validation"
        )
        validation.webauthn_user_verification = "required"
        validation.save()
        login = IdentificationStage.objects.get(
            name="default-authentication-identification"
        )
        # A separate button starts a discoverable credential challenge even
        # when the browser does not support conditional passkey autofill.
        passkeys, fresh = Flow.objects.get_or_create(
            slug="homelab-passkey",
            designation="authentication",
            authentication="require_unauthenticated",
            defaults={
                "name": "Sign in with a passkey",
                "title": "Sign in with a passkey",
            },
        )
        finish = UserLoginStage.objects.get(name="default-authentication-login")
        if finish.remember_me_offset not in ("seconds=0", "days=14"):
            raise ValueError("Review existing remember-me duration")
        if finish.remember_me_offset != "days=14":
            finish.remember_me_offset = "days=14"
            finish.save(update_fields=["remember_me_offset"])
        challenge, _ = AuthenticatorValidateStage.objects.get_or_create(
            name="homelab-passkey-verification",
            device_classes=["webauthn"],
            webauthn_user_verification="required",
            not_configured_action="deny",
        )
        if fresh:
            FlowStageBinding.objects.create(target=passkeys, stage=challenge, order=10)
            FlowStageBinding.objects.create(target=passkeys, stage=finish, order=20)
        stages = FlowStageBinding.objects.filter(target=passkeys).order_by("order")
        if list(stages.values_list("stage_id", flat=True)) != [challenge.pk, finish.pk]:
            raise ValueError("Review unexpected passkey flow stages")
        if login.passwordless_flow_id not in (None, passkeys.pk):
            raise ValueError("Refusing to replace another passwordless flow")
        login.passwordless_flow = passkeys
        login.webauthn_stage = validation
        login.save()
        for email, roles in entries.items():
            matches = User.objects.filter(
                Q(email__iexact=email) | Q(username__iexact=email)
            )
            if matches.exists():
                user = matches.get()
                if (
                    user.username != email
                    or user.email != email
                    or user.path != "homelab/access"
                    or user.attributes.get("access_seed") != email
                ):
                    raise ValueError("Existing identity collision; refusing to link")
                existing = set(
                    user.groups.filter(name__startswith="homelab-").values_list(
                        "name", flat=True
                    )
                )
                if existing != {"homelab-" + role for role in roles}:
                    raise ValueError(
                        "Membership changed since import; review separately"
                    )
                continue
            user = User.objects.create_user(
                username=email,
                email=email,
                name=email.split("@")[0],
                path="homelab/access",
                type="internal" if "owner" in roles else "external",
                attributes={
                    "access_seed": email,
                    USER_ATTRIBUTE_CHANGE_EMAIL: False,
                    USER_ATTRIBUTE_CHANGE_USERNAME: False,
                },
            )
            for role in roles:
                group, _ = Group.objects.get_or_create(name="homelab-" + role)
                if group.is_superuser:
                    raise ValueError("Refusing administrative group")
                user.groups.add(group)
            created += 1
        providers()
        portal()
        if not apply:
            transaction.set_rollback(True)
    print(f"Access import complete: total={len(entries)} new={created} applied={apply}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="commit the transactional import"
    )
    args = parser.parse_args()
    entries = accounts(
        json.loads(POLICIES.read_text())["resource"][
            "cloudflare_zero_trust_access_policy"
        ]
    )
    source = (
        inspect.getsource(portal)
        + "\n"
        + inspect.getsource(providers)
        + "\n"
        + inspect.getsource(seed)
        + f"\nseed({entries!r}, {args.apply!r})\n"
    )
    subprocess.run(
        [
            "kubectl",
            "-n",
            "identity",
            "exec",
            "-i",
            "deploy/authentik-worker",
            "--",
            "ak",
            "shell",
        ],
        input=source,
        text=True,
        check=True,
    )


if __name__ == "__main__":
    main()

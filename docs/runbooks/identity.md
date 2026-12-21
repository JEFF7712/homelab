# Authentik rollout and recovery

The identity Flux unit owns two HTTP servers on distinct nodes, one worker
and a two-instance CloudNativePG cluster. The service is internal. Keep the
OIDC issuer at https://auth.rupan.dev on every network. Do not put Access
in front of its own upstream issuer. Preserve existing Cloudflare Google
and PIN methods until an independent browser has tested the new provider.

## Bootstrap

1. Check the server and worker rollouts, both database instances, the
   identity-garage archive and the initial completed backup. Confirm setup
   finished with the random bootstrap password before opening ingress.
   The emergency akadmin user stays separate from normal accounts.
2. Run from the repository root against the homelab cluster. The first
   invocation rolls the database transaction back. The second commits.
   Repeat the first command and expect zero new users.

   ```sh
   python -m scripts.identity_import
   HOMELAB_AUTHORIZED=1 python -m scripts.identity_import --apply
   python -m scripts.identity_import
   ```

   This is an initial import, not continuous provisioning. Only the three
   named Access allowlists feed the import. The owner group is an application
   grant, never an Authentik administrator. Unrelated app accounts stay
   local. Address or membership conflicts require manual reconciliation.
   Review removals in both systems and revoke active sessions separately.
3. Verify each person's mailbox through the existing trusted login before
   setting their confirmed_address attribute to that exact email. Never use
   an app profile alone as proof. The new accounts have no passwords.
   From an authenticated operator terminal, issue a short-lived link only
   to the verified recipient. Treat the output as a credential.

   ```sh
   kubectl -n identity exec deploy/authentik-worker -- ak create_recovery_key 10 "$account"
   ```

   Open the returned path on the canonical HTTPS origin, enroll a passkey
   under user settings, then test a new session. Register a second device
   for recovery. Do not post links in issues or logs.
4. The import prepares restricted confidential clients with exact callback
   URLs and individual secrets. Keep app registration disabled. Link from a
   signed-in app session and check the original user ID, roles and content.
   Preserve the existing Immich OAuth subject and Grafana mapping until
   account linking and rollback have been tested. Never bulk-replace IDs.
   Do not remove local recovery, native app tokens or extension policies.

## Recovery

If a client fails, restore its prior login settings before removing a provider.
Preserve the identity namespace and retained PVs. For database loss follow
[the CNPG recovery procedure](postgres-disaster-recovery.md) using the identity
archive prefix, an isolated recovery cluster and the original SOPS secret key.
Never start a second writer on the production archive. The archive shares
the NAS failure domain. Restore testing and an offsite copy are required
before relying on Authentik as the only login.

## Client bindings

Cloudflare Access uses Authentik as an OIDC identity provider with
PKCE. Discovery is at
`https://auth.rupan.dev/application/o/cloudflare/.well-known/openid-configuration`.
The IdP configuration lives in Cloudflare. The Access stack owns the
application provider lists. Keep the Grafana Access client and the previous
Immich client for rollback.
Keep Google and PIN available through the initial enrollment.

Karakeep and RomM use separate confidential clients. Keep their protected
extension and local logins. Both owner records were linked to the existing
Authentik user's stable subject after checking the owner against Access,
local administrator roles and the absence of conflicting links. RomM stores
the issuer and subject directly. Karakeep uses an additional custom account
row alongside the credential row. Neither application needs implicit linking
or open registration. A password account in this RomM release cannot be
linked by simply signing in through an email match.

Recovery for the optional clients is to revert the application environment
changes, retaining the original user records, passwords and provider secrets.
Do not delete and recreate the Authentik user to fix a login failure. Test
both old and new login methods before enabling automatic redirection.

## Passkey sign-in

The identification page offers passkey autofill and a separate passwordless
button. Test in a clean browser session. The passwordless button should open
a discoverable WebAuthn challenge without asking for a username. The normal
login form remains available for emergency access.

```sh
base=https://auth.rupan.dev/api/v3/flows/executor
curl -fsS "$base/default-authentication-flow/?query=" |
  jq -e '.passwordless_url == "/if/flow/homelab-passkey/"'
curl -fsS "$base/homelab-passkey/?query=" |
  jq -e '.component == "ak-stage-authenticator-validate" and
    (.device_challenges | length == 1) and
    (.device_challenges[0].challenge | .rpId == "auth.rupan.dev" and .userVerification == "required")'
```

## Default sign-in

The owner wildcard, Tally, Karakeep and the two Cloudflare SaaS clients
for Grafana and Immich redirect directly to Authentik. Keep the issuer
outside its own Access gate. The games gate offers Authentik and PIN to the existing friends list.
Shared Forgejo and approvals retain their previous login paths. Google and PIN
remain configured on the account for recovery. Revert the application
IdP list and redirect flag together to restore the provider chooser.

RomM starts OIDC automatically. Use `/login?bypass_autologin=true` for
the local recovery form. Karakeep keeps its login button because unattended
redirection requires disabling password authentication in this version.

The login stage offers an optional 14 extra days on private devices.
Leave remember-me off on shared devices. Access and individual clients
still enforce their own session limits.

The import also reserves owner-only clients for Forgejo and Audiobookshelf.
Provision each app separately and verify the original account before making
it the default. Woodpecker continues to delegate to Forgejo.

## Forgejo and Woodpecker

The NAS runs a one-shot service as forgejo before Forgejo startup. It
adds only the Authentik OAuth source to an existing Forgejo 15 database.
The CLI requires the secret in process arguments, so the service writes
the equivalent JSON in one SQLite transaction. Check the schema on major
upgrades. An existing conflicting or disabled source stops provisioning.
Local passwords, SSH keys and local second factors remain available.

Verify the Authentik button on the Git login page. Authenticate as the
existing account to associate the provider, then check repositories and
the Woodpecker OAuth callback. Keep registration closed. To roll back,
disable the source in site administration. Reverting the Nix module alone
does not remove an existing source.

## Audiobookshelf and Photos

Audiobookshelf keeps local and OpenID login. The sole root account was
linked with operator confirmation using the stable subject. Keep automatic
registration and email matching off. Set the OpenID redirect subfolder
to the empty string. An unset field produces an invalid callback path.
Check the browser and mobile flows separately.

The three other Immich identities are inactive external users under
`homelab/photos` with a photo_seed containing the Immich user ID.
They have no app grants or usable passwords. Verify mailbox ownership and
the signed-in Immich account before enabling an identity. Do not add
photo users to the owner group. Until enrollment is complete, use
[local login](https://photos.rupan.dev/auth/login?autoLaunch=0).

## Jellyfin

Jellyfin 10.11 uses the [SSO-Auth community plugin](https://github.com/danbro96/jellyfin-plugin-sso/releases/tag/v4.1.2.0)
version 4.1.2.0 on its persistent config volume. The release ZIP SHA256 is
`deac3e7c84c3df3ddbe37947c81f2002601a8db7edae702d0fb9295e421e595b`.
Recheck compatibility before a major upgrade. Grant service-jellyfin only after verifying a canonical link.
The plugin can create accounts for unmapped subjects.

Use the login page button or `/sso/OID/start/Authentik`. The provider
uses the exact redirect registered by the import. The canonical link
maps the owner's stable OIDC sub to the operator-confirmed existing admin
UUID. Keep role synchronization off, preserve existing live TV permissions
and leave the default password provider and Quick Connect unchanged.

The Jellyfin backup contains sensitive plugin configuration. For recovery
use local login, disable the provider and remove its login disclaimer form.
If startup fails, move the SSO-Auth plugin folder outside the plugins
directory and restart Jellyfin. Keep the configuration and account IDs.

## Dashboard and recovery

[Open the dashboard](https://auth.rupan.dev/if/user/). The import sets
launch URLs and groups applications by purpose. The Cloudflare broker
is hidden. The service-portal group sees account settings. Only the
owner sees the operations links. App permissions still apply at each
destination. Do not expose new apps by removing all policy bindings.

After enrolling a passkey, open My devices and generate static recovery
codes. Save them offline. The recovery link on the login screen accepts
an email and one unused code. The recovery session lasts 15 minutes.
Register a replacement passkey, remove the lost device, and revoke old
sessions. Without a saved code or another device, use the verified
operator procedure above.

## Service grants

* service-jellyfin requires a verified subject-to-UUID entry in the
  plugin and matching live TV permissions. Keep local users unchanged.
* service-games-access grants the games tile and the Cloudflare broker.
  The external friends allowlist remains in force. The Gameyfin roles
  scope maps each of the three recorded subjects to its existing username
  and role. Check saved password handling before enabling native OIDC.
* service-photos grants Immich directly without the Cloudflare broker.
  The Immich-specific openid scope preserves the original owner's subject
  and uses the Authentik UID for others. Registration remains disabled.
  Keep the mapping with the identity database. Recreating the provider
  without it requires restoring the mapping before enabling logins.
  Revert the encrypted config and deployment revision together to
  restore the previous Cloudflare client.

Membership requires verification and is independent from the initial
Access import. The import never enrolls a user or sends invitations.

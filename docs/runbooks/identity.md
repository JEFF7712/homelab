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
4. The import prepares owner-only confidential clients with exact callback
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

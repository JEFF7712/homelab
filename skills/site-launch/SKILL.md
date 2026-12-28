---
name: site-launch
description: Take a site from idea to public URL on the homelab. Use when adding a new website, exposing a new service publicly, or cutting over a producer to the local registry. Covers producer publish, manifests, tunnel, and go-live verification.
---

# Site Launch

End-to-end path for a stateless site: producer image -> local registry -> Flux manifests -> tunnel hostname -> public URL. Worked examples: `gitops/websites/rupan-dev/` (steady state), `gitops/websites/sovereign/` (staged launch with extras). Naming convention, all four must agree: namespace `<site>`, Deployment `website-deploy`, selector label `app: <site>-web`, Service `<site>-svc` (ClusterIP `80` -> the container port named `http`).

## Phase 1: producer publishes to the local registry

First-party images live at `registry.rupan.dev/apps/<project>`. For a new private Forgejo node release with `node_test` disabled:

1. Declare the private repository in `config/forgejo/organization.json`. Add `"apps/<project>": "JEFF7712/<repo>"` to `RESERVED_FORGEJO_FIRST_PARTY` in `scripts/registry/core.py`. Keep the entry for future platform deploys. Ship and deploy `forgejo-provision` first.
2. Request `just ship --resume <main-sha> --deploy application-provision` after the CI catalog and token event grant are live. CI activates the private source, restores team or direct write access, and provisions the scoped `forgejo-<project>` login and three push secrets. See [application CI](../../docs/runbooks/application-ci.md#provision-a-node-application-publisher) for retries.
3. Use the printed Woodpecker repository ID to enroll the node release in `config/ci/applications.json`. Prepare retained supply and deploy the policy before the default-branch release push. Confirm the first digest landed, then put that digest in `site.yaml` and render. Never deploy a placeholder digest.

For legacy `publisher-<project>` producers follow [local registry operations](../../docs/runbooks/local-registry.md#rotating-a-publisher-credential).

There is no producer checkout for some legacy sites (`cr-demo`, `ism`): those keep their exact current releases via lock import, not producer pushes. Producer changes themselves belong in the source repo under separate authorization.

## Phase 2: manifests

One directory per site under `gitops/websites/<site>/` holding a `site.yaml`, then `just websites-render`. The renderer owns every other manifest in the directory (`namespace.yaml`, `network-policy.yaml`, `deployment.yaml`, `service.yaml`, `pdb.yaml`, `kustomization.yaml`); `just check-gitops` fails on a hand edit to any of them. Minimal spec:

```yaml
profile: static   # nginx site on 8080 with HTTP / probes; `server` is TCP probes on `port`
image: registry.rupan.dev/apps/<project>@sha256:<digest>
```

`server` requires `port`. Optional knobs, each bounded by `scripts/websites/render.py`: `replicas` (1-5; above 1 adds a `minAvailable: 1` PDB), `memory: {request, limit}` (default 128Mi/256Mi), `service_name` (legacy names only; default `<site>-svc`), `protect_namespace: true` (namespace never pruned; required when an extra holds state), `extra_manifests` (handwritten sibling files appended to the kustomization, see `sovereign/`). Everything else is fixed by the profile: named `http` port, ClusterIP Service `80 -> http`, 500m CPU limit, `/tmp` emptyDir, non-root UID 101, read-only root, `ALL` capabilities dropped, RuntimeDefault seccomp, and `isolate-ingress` allowing only same-namespace, `cloudflare` and `observability`. A site that needs anything else (bus-display, uwagent) keeps handwritten manifests and no `site.yaml`.

When `site.yaml` cannot express a request (a volume, an env var, a sidecar), extend it: add the knob to `scripts/websites/render.py` with a test, or take the site out of generation by adding it to `HANDWRITTEN`, in the same PR. Reuse an existing knob before inventing one. No review is needed: the `policy/merge` status on the PR head checks the rendered manifests (other sites unchanged, changed objects hardened). If `just ship` returns its findings, fix and push; if it escalates (wider exposure, deleting a site or stored data, an unvetted kind), the operator decides. Handwritten extras that add new objects without touching generated ones stay site-scoped through `extra_manifests`.

- Register the directory in `gitops/websites/kustomization.yaml` and add a `website-deploy` healthCheck for the new namespace in `gitops/clusters/homelab-01/websites.yaml` (Flux `websites` Kustomization, path `./gitops/websites`, `prune: true`, 10m interval). Without the healthCheck entry Flux does not gate on the new Deployment.

Extras only when the site needs them (see `sovereign/`): a `nfs-cluster` PVC for state, an `ExternalSecret` against the `homelab-secrets` ClusterSecretStore for SOPS-managed tokens, path-scoped tunnel rules for per-path backends.

## Phase 3: edge

Delegate to the `tunnel-hostname` skill: ingress rule in `gitops/cloudflare/ingress-config.yaml` (specifics first, catch-all last), runbook list updated in position, `python -m unittest tests.test_cloudflare_tunnel`, `just ship` (its `cloudflare` route runs `cloudflare-plan` and `cloudflare-apply` for ingress changes), hand-made DNS CNAME, Access policy (Bypass for public, Allow-owner-email for sensitive). Origins must be Service DNS names, never a Cilium LB VIP.

## Phase 4: validate offline, then publish

```sh
nix develop ./flake -c kubectl kustomize gitops/websites > /tmp/homelab-websites.yaml
nix develop ./flake -c kubeconform -strict -ignore-missing-schemas /tmp/homelab-websites.yaml
nix develop ./flake -c yamllint gitops/websites gitops/clusters/homelab-01/websites.yaml
python -m unittest tests.test_cloudflare_tunnel
git diff --check
just check-changed
```

Publish a Forgejo PR, pass Woodpecker validation, and merge through main protection. Flux reconciles after its webhook or normal interval (GitRepository 1m, Kustomizations 10m). Confirm `websites` Kustomization `READY=True` at the new revision, then one ready pod and one ready endpoint in the site namespace.

## Phase 5: go-live verification

1. In-cluster: resolve the origin Service from a pod and curl it (proves Flux deployed the right content behind the Service).
2. Public: curl the hostname (proves tunnel + DNS). Confirm the Access behavior matches intent (public serves, sensitive challenges).
3. Steady state: future producer pushes flow through scheduled `registry-promote-first-party` (creates a Forgejo review PR moving the lock, `site.yaml` and rendered `deployment.yaml` digests together), then merge and Flux reconciliation. End-to-end latency includes producer CI, promotion, review, and Flux reconciliation.
4. Rollback is a Git revert; `prune: true` removes the site's resources.

## Gotchas

- Handwritten website kustomizations accept only apiVersion, kind and resources. Put ConfigMaps in explicit sibling manifests.

- Tunnel parity includes hostname, service and path. Preserve ingress order when adding path-scoped rules.
- Promotion is verification-only and never mirrors content; the scoped publisher writes its destination. Candidates the producer has not published are skipped, not queued.
- `registry-promote-first-party` needs the Woodpecker maintenance cron and repository-scoped `FORGEJO_PUBLISH_TOKEN`; promotion creates a review PR and cannot write protected main.
- Never trigger manual registry jobs (`registry_lock_import`, `cloudflare_apply`, retention) from a push; a repository push authorizes nothing by itself.

## Maintaining this skill

This file is a living doc. When a launch teaches something durable (a new required manifest, a changed promotion behavior, a moved gate), edit this file in the same session, keeping the five phases and one-line gotchas. Deep mechanics belong in `docs/runbooks/local-registry.md` (registry), `docs/runbooks/cloudflare-tunnel.md` (edge), and `docs/runbooks/ci-pipelines.md` (CI lanes); this file holds the launch path only. Verify doc edits with `just fmt-check`.

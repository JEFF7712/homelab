# Application CI

Application CI uses the existing exclusive Woodpecker policy extension. The
server owns both repository admission and validation commands. Homelab's
infrastructure workflows remain a separate policy branch.

## Catalog and permissions

`config/ci/applications.json` records application identity, default branch,
validation contract/image, artifact namespace, deployment ownership and state.
Supported validators include `static-site-v1`, `python-service-v1`,
`dotnet-service-v1`, `node-service-v1`, `nixos-config-v1` and `firmware-v1`.
Default branches, state and release kind are per application; the schema and
allowed validator/release combinations are enforced in `scripts/ci/applications.py`.
Read the application entry rather than applying the original Darkbit pilot to
every repository.

The Darkbit-specific setup and recovery observations below describe the initial
static-site pilot. Other application contracts use their own fixed validators,
retained supply and release builders.
Validation images must be digest-pinned references to the local upstream mirror.

Darkbit is enrolled as Woodpecker repository 2, mapped to Forgejo repository 3.
A null `woodpecker_repository_id` means deny all execution. After authorized
Forgejo migration and Woodpecker activation, record the actual Woodpecker
repository ID in a protected homelab change. IDs
are verified with exact owner/name and cannot reuse homelab's ID. A service
restart loads a newly deployed catalog; repository YAML cannot modify it.

Application validation uses only the sandbox agent and receives no configured
publisher, signing, promotion, infrastructure or deployment secrets. It runs an
immutable server-owned Python validator with isolated interpreter startup,
without executing application scripts or installing dependencies. Checkout still
uses the server's existing read-only clone identity. Verify that identity has
only the intended repository read access before live enrollment.

Push, PR and manual events validate. PR metadata/closure, tag and release events
run a separate no-op lifecycle workflow without validation or publication
credentials. Image publication remains restricted to default-branch pushes after
validation. Cron and deployment events are rejected.
Application variable overrides and operation requests are rejected before
homelab API lookups. Repository-selected workflow commands are ignored.

For NixOS, feature pushes run the source and lock validator under
`nixos-branch-hygiene`. Only the PR runs the required `application-validation`
for that branch. Main pushes and manual runs always include the full flake
check. PRs targeting main with 1 to 29 reported paths limited to Markdown docs,
desktop QML/JS/KDL/CSS, Quickshell QML/JS tests, Bash checks or the desktop
scripts `bar-popup` and `monitor-brightness` run the source validator and
formatting. Those two scripts also get Bash syntax checks. Full runs overlap
formatting with flake evaluation and require both to succeed. When the catalog
base matches the CI shell image, both sandbox hosts reuse its Nix store. Missing, larger, mixed or unknown path sets get full
validation. Use a manual run to force full evaluation.

The daily retention job exports `homelab_nixos_pr_*` gauges from completed
PR validations among the newest 50 Woodpecker pipelines. Durations measure
start to finish in seconds. Compare failures and reruns with runs. A same-head
recovery counts a failed PR followed by success at the same commit and ref.
It flags possible flakes, including infrastructure failures. In-place reruns
can overwrite old results. Empty samples omit timing gauges.


Forgejo requires authenticated repository access. Create pilot repositories
private, and repair Woodpecker metadata after visibility changes. The pinned
Forgejo adapter supplies both visibility and SCM privacy so repair can update
the clone authentication decision.

The clone account needs read-only access to each enrolled repository; do not
assume the original homelab/Darkbit pilot grants cover later enrollments.
Its token uses `read:repository` scope, with no write or admin permission.
The token lives in `secrets/woodpecker-clone.sops.env`, which homelab-04
decrypts through sops-nix into `/run/secrets/woodpecker-clone.env`. Edit it with
`sops` and ship the change; activation restarts the server.

Register the `node` read-only Zot credential as Darkbit's Woodpecker registry
pull credential. It supplies the fixed validation image, not publication
authority. Darkbit has no Woodpecker command-step secrets.

All agent tiers use `Restart=always` because disconnect exhaustion exits with
status zero. Explicit operator stops still suppress restarts during recovery.
Activation on homelab-04 was verified on 2026-10-08 after draining running
workflows. A clean SIGTERM exit of the idle deploy agent restarted automatically
after the configured 15-second delay with a new PID. All tiers were active and
scheduling was resumed afterward.

## Validation and limits

The validator requires index.html and style.css and checks referenced rendering
files, including nested HTML/CSS, for missing files, symlinks, root escapes and
external asset URLs. Ordinary outbound navigation links are allowed. CSS
escapes, srcset and HTML base URLs fail closed. This is a narrow static-site
contract, not a JavaScript network sandbox or proof of browser behavior.

The generated command embeds the validator from the deployed immutable Nix
source. It uses a pinned local Python image and does not invoke Nix or fetch
validation tooling. The policy service fails startup on malformed catalogs.

Run the application and homelab policy tests in the pinned environment:

```sh
nix develop ./flake -c python -m unittest tests.test_application_ci tests.test_forgejo_ci
```

### Provision a node application publisher

For a private node release with `node_test` disabled, declare the private
repository in `config/forgejo/organization.json` and map its registry path
to its full Forgejo name in `RESERVED_FORGEJO_FIRST_PARTY` in
`scripts/registry/core.py`. For example, `apps/residue` maps to
`JEFF7712/biotech-media`. Keep this mapping after the first release.
It controls provisioning and preservation of the live login on platform deploys.

After `forgejo-provision` creates the repository, the agent requests
`just ship --resume <main-sha> --deploy application-provision`. This explicit
deployment needs the current CI operation catalog and the
[Woodpecker deployment event grant](ci-pipelines.md#secret-events).
It checks all declarations and rejects unrelated Zot policy drift before
activation. For an inactive repository it temporarily grants
[repository admin](forgejo-organization.md#woodpecker-activation) to
`homelab-agent` for webhook setup. Use the printed numeric Woodpecker ID
when enrolling the source in `config/ci/applications.json`.

CI issues `forgejo-<project>` read/create/update on `apps/<project>` only.
A missing htpasswd entry or missing `<project>_registry_password` causes a
fresh password. CI checks both file hashes, pauses the credential watcher,
swaps both files and restarts Zot once for the batch. A failed login restores
both files and restarts Zot before any secret write. Root-only rollback copies
remain in `/persist/zot/application-provision-*` on nas-01.

All three application secrets allow only `push` with empty image filters.
Each run refreshes `registry_read_password` and `supply_read_password` from
homelab. When both publisher records exist CI retains them. Woodpecker
returns metadata only, so a release tests the stored password. If a partial
update leaves a stale publisher secret, remove that secret before retrying
with fresh validation. Resolve unexpected policy drift through the registry
platform operation first.

### Node test suites

A node release can set `"node_test": true` in `config/ci/applications.json`
(rupan-dev and uwagent do; it needs retained supply and no seeds). Its
`application-validation` workflow then gains two steps on PRs and pushes:
`prepare-test-inputs` downloads the pinned toolchains and npm cache with
`supply_read_password` and runs no repository code, and `application-tests`
installs with `npm ci --offline` and runs `npm test` with no secret. A failing
test turns `ci/woodpecker/application-validation` red and, on main, blocks the
release. Both steps run on the locked glibc `python:3.14.7` image rather than
the app's Alpine validation image: the retained musl node needs
`LD_LIBRARY_PATH`, which processes spawned with a sanitized environment (the
MCP SDK's stdio transport) lose, so they die at startup. The application repository's `supply_read_password` secret must allow
the `pull_request` and `manual` events as well as `push`; Woodpecker refuses
the whole pipeline otherwise. A lockfile change the pinned cache does not
cover fails with `ENOTCACHED`; a missing optional native fails later, because
npm skips optional packages it cannot fetch (a musl `@rolldown/binding-*`
absent from uwagent-supply v1 stopped vitest at startup). Refresh the cache
through [node supply](node-supply.md).

Branch protection must require `ci/woodpecker/application-validation` after
live webhook delivery is verified. Existing homelab protection continues to
require both validation-v2 and `policy/merge`. Do not change protection until the matching workflow
actually reports status.

## Implementation boundary

PRs, forks, manual runs and feature pushes validate source only (plus the
opt-in node test suite above). A main push also
runs `application-release` after validation. The server-owned static image
contract does not execute the repository Dockerfile, Python modules, package
scripts or build commands. It needs no host socket, privileged container or
general Dockerfile executor.

Input preparation reads the digest-pinned local unprivileged nginx image using
`registry_read_password`, the node read-only identity. Assembly receives no
secret and adds only index.html, style.css and regular files under assets/ to
the pinned base. Symlinks, missing/corrupt OCI blobs and oversized inputs fail
closed. Timestamps and archive ownership are fixed for deterministic output.

Publication receives only `darkbit_registry_password` for `forgejo-darkbit`.
It rechecks the complete base chain, config, source identity and regenerated
asset layer before any writes. It cannot execute repository code. Zot grants
this identity read/create/update on apps/darkbit only, with no delete or
cross-project permission. The legacy publisher remains separate for cutover.
These credentials are push-scoped to the application repository. The immutable
policy fixes all step images and commands; command-step secrets have empty
image filters, as required by the runner.
Recovery material is encrypted in `secrets/darkbit-release.sops.env`.

The registry client connects directly to 10.0.30.20 while verifying TLS for
registry.rupan.dev. Redirects cannot move release traffic to Cloudflare or an
external artifact service. Release tags reserve `0.0.1000001` through
`0.0.1999999` for Woodpecker pipeline numbers 1 through 999999, above the
legacy GitHub range. A conflicting existing tag is rejected. CI never writes
latest or deploys the cluster; a verified digest still needs a protected homelab
promotion PR and Flux reconciliation. Release signing and SBOM enforcement
remain separate unimplemented interfaces.

A successful release deploys itself. The CI policy service saw the release
pipeline start, so it watches it and starts the `release` schedule in the homelab
repository when it passes. That run opens a PR moving only first-party digests,
waits for the required checks and merges it, and Flux rolls it out. The schedule
also runs hourly, for a release the policy lost track of across a restart
(`journalctl -u woodpecker-policy` on homelab-04 names each release it promoted).

The source cutover passed live acceptance on 2026-10-08. Darkbit source PR 1
passed authenticated checkout and application validation and merged under
main protection. Test PR 2 proved repository-selected privileged commands were
ignored, a missing asset failed validation and prevented merging, and restoring
the asset returned validation to green. The test PR was closed without merging.
Unsigned policy HTTP requests were rejected with 403.

Local delivery passed on 2026-10-08. Darkbit pipeline 25 published
`0.0.1000025` from Forgejo commit
`06a94923008597dd32dcaa61d18950d8b3f23555`. Independent assembly matched
`sha256:9387340adce2259a4918a7ab5c243e64f557d99f51fc27f2c340a4a56d960623`.
Protected homelab PR 112 promoted the image and Flux deployed a healthy
replacement pod with that exact image identity. Pod assets matched source
bytes. Public HTTPS matched CSS and image bytes; HTML matched after reversing
Cloudflare's email-obfuscation rewrite. The GitHub publishing workflow and its
repository publishing secrets were retired after delivery acceptance.

The independent laptop checkpoint at
`/home/rupan/sovereign-recovery/darkbit/2026-10-08` contains verified source
bundles, encrypted clone and publisher credentials, pinned Python and nginx
OCI inputs, release artifacts and checksum manifests. Credential decryption
was verified with the workstation key, independent of the NAS. This is a
local checkpoint, not a tested off-host platform restore.

## Checkout toolchain

The server's default clone plugin is pinned to
`registry.rupan.dev/upstream/docker.io/woodpeckerci/plugin-git@sha256:0f06b03ec33137b556c77538563f66c400339052d0c5199d4c3ad1a2a37e1964`.
This is the same 2.10.0 upstream index previously observed in the live Docker
cache, verified against the upstream manifest. The explicit build-input
inventory includes it so checkout tooling cannot depend on an untracked
external tag.

Import and verify the reviewed lock through the protected
`registry-lock-import` operation before activating the clone pin. The implicit
clone step uses the server-selected plugin and read-only source identity;
repository pipeline files do not select it. Verify a new checkout with the
local pinned image after activation, without treating an existing cached image
as evidence of local retention.

Activation passed on 2026-10-08: protected homelab deployment pipeline 709
copied and verified all 94 upstream lock records without failures. An
independent node-reader check verified the clone index and all amd64 blobs
against the retained recovery tool. Homelab-04 generation 44 activated the
local default after the agents drained. Darkbit manual pipeline 30 passed
checkout and application validation; homelab manual pipeline 710 passed
checkout. Neither test published an application release. Generation 43 is the
host rollback point, and all three agents resumed their previous scheduling.

The import exposed stale Woodpecker importer and maintenance credentials.
The existing host-side passwords authenticated successfully, while the old
Woodpecker and GitLab copies returned 401. Woodpecker was repaired without
rotating passwords or widening event restrictions. The independent checkpoint
now includes `registry-ci.sops.json`, encrypted for the same recovery recipients
as the clone escrow. GitLab's stale copies remain a separate legacy repair;
they are not part of the accepted local delivery path.

On 2026-10-08, a fresh rootless Podman store with zero images restored the
production source commit `06a94923008597dd32dcaa61d18950d8b3f23555` from its
retained Git bundle, using the retained Git plugin image. The retained Python
image and trusted assembly script then reproduced production digest
`sha256:9387340adce2259a4918a7ab5c243e64f557d99f51fc27f2c340a4a56d960623`
from the pinned nginx inputs. Checkout, assembly and runtime each used
`--network=none`, without credentials. Runtime served the recovered HTML,
stylesheet and PNG bytes from a read-only container running as UID 101.

The receipt is `cold-proof-20261008/receipt.json` under the independent laptop
checkpoint above. `release-checkpoint.json` records retained file hashes,
including the Git tool and this receipt. The proof covers Linux amd64 static
application recovery using an available Podman runtime. It does not bootstrap
Podman, Woodpecker, Forgejo, Zot, Flux, k3s or the underlying hosts.

Clean complete offline CI and independent platform recovery remain separate
gates under the
[lifecycle RFC](../research/2026-10-08-sovereign-application-lifecycle-rfc.md).
Homelab validation still needs retained Nix flake sources and complete check
closures; public ingress still uses Cloudflare. Signing and SBOM enforcement
also remain open.

## Homelab CI runtime

Server-owned homelab validation and operation steps use
`registry.rupan.dev/upstream/docker.io/nixos/nix@sha256:7a007c766426c1877758ddc5cb87a965ac131fc78c582ce0083d922d51ae945c`.
The registry prefix changes; the reviewed image digest is unchanged. Its
index and selected amd64 contents are retained in Zot, and an independent
verified OCI copy is at
`/home/rupan/sovereign-recovery/homelab-ci/2026-10-08/nix-tool`.
Both enrolled repositories have a node-only registry reader. The explicit
GitLab disaster-recovery configuration retains its legacy Docker Hub image
reference and is outside the local CI acceptance path.

Local clone and runtime images remove public registry lookups from those
steps. Nix source and binary retention, provider and schema inputs, a clean
offline validation run and independent platform recovery are separate gates.

## GitHub runner retirement

All in-cluster GitHub Actions runners were removed on 2026-10-21, including
the last four (Darkbit, Pod Agent, Soluble, Bookshelf). Each of those images was
already published by its `forgejo-<id>` publisher through Woodpecker, and the
runners ran privileged Docker-in-Docker with hostPath storage, which gave any
workflow root on its node. `automation` now enforces the `baseline` Pod
Security level, so a privileged runner cannot return without changing that.
Workflows triggered on the GitHub mirrors stay queued without a runner.

The NixOS host runners on homelab-04 are separate; see
[CI pipelines](ci-pipelines.md).

## NixOS artifact publishing

The manual `nixos-publish` operation resolves `JEFF7712/nixos-config/main`,
verifies the cloned tip, and builds the laptop system and installer ISO for
Attic. The `forgejo_source_read_token` needs `read:repository` access to both
`JEFF7712/homelab` and `JEFF7712/nixos-config`. Repository collaboration alone
does not grant access through a token restricted to a different repository.
The checkout uses a temporary Git askpass helper; credentials stay out of URLs.
The retention collector includes recursively archived external inputs. Relative
vendored inputs have no separate archive path and remain in the retained parent
source; their external descendants are still collected.

## Policy deployment and recovery

The NixOS policy package includes the Node release implementation and validates
workflow generation for every enrolled application during its build. The
service uses immutable operation and application catalogs from that same
configuration.

After an emergency policy override, verify the rebuilt package, deploy the
reviewed configuration and retire the override. Check the effective service
command and `PYTHONPATH`: both must use the deployed Nix store inputs. An
override under `/run/systemd/system` disappears on reboot and can retain an
older operation catalog even while application code is updated separately.

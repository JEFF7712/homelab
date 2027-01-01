# Every recipe line runs in the pinned dev shell (scripts/dev). Lines run directly when
# already inside it (direnv, nix develop, CI; any of the repo's shells sets
# HOMELAB_DEV_SHELL, unlike IN_NIX_SHELL, which an unrelated nix shell also
# sets), from latency-bounded hooks, or outside a checkout carrying the flake.
set shell := ["bash", "-c", 'if [[ -n "${HOMELAB_DEV_SHELL:-}" || -n "${AGENT_HOOK_ACTIVE:-}" || ! -f flake/flake.nix ]]; then exec bash -c "$@"; fi; exec scripts/dev bash -c "$@"', "just-shell"]

# Python under the ruff lint and format gates; scripts/checks/python.sh lists
# the same paths (tests/test_python_gate_paths.py keeps them equal).
python_paths := "scripts opnsense_reconciler tests flake/modules services/bus-display services/led-matrix services/song-timeline gitops/observability/network-monitor gitops/media/spotify-sync gitops/offline/kiwix-update gitops/canvas/app gitops/inference gitops/gpu-hub/app"

agent-context *args:
    python -m scripts.agent context {{args}}

[positional-arguments]
agent-run id client *args:
    python -m scripts.agent agent-run "$@"

[positional-arguments]
agent-verify *args:
    python -m scripts.agent verify "$@"

[positional-arguments]
agent-smoke id client *args:
    python -m scripts.agent.client_smoke "$@"

doctor *args:
    python -m scripts.agent doctor {{args}}

# Remove .worktrees/ checkouts that are clean and fully merged into main.
worktree-gc *args:
    python -m scripts.agent.worktree_gc {{args}}

# Archive complete task records and report stale active ones.
task-gc *args:
    python -m scripts.agent.task_gc {{args}}

# Install or rotate the Canvas API token (hidden prompt, encrypted in place).
canvas-token *args:
    python -m scripts.canvas_token {{args}}

# Copy the Obsidian vault's notes to the learning server.
learning-vault *args:
    scripts/dev python scripts/learning_vault.py {{args}}

# Vendor a tagged JEFF7712/canvas-mcp release into gitops/canvas.
canvas-vendor tag *args:
    python -m scripts.canvas_vendor {{tag}} {{args}}

# Run a command on the next free cluster GPU (docs/runbooks/gpu-jobs.md).
[positional-arguments]
gpu-run *args:
    HOMELAB_AUTHORIZED=1 python -m scripts.gpu_run "$@"

# The shared GPU pool at gpu.rupan.dev (docs/runbooks/gpu-hub.md): login, status, run, ...
[positional-arguments]
gpu-pool *args:
    @python gitops/gpu-hub/app/gpu_pool_cli.py "$@"

# Read-only one-shot diagnosis of a Flux Kustomization or namespace.
diag name *args:
    python -m scripts.agent.diag {{name}} {{args}}

check-changed *args:
    python -m scripts.agent check-changed {{args}}

check:
    bash scripts/checks/all.sh

fmt:
    ruff format {{python_paths}}
    nixfmt $(git ls-files -co --exclude-standard '*.nix')
    for stack in tofu/*/; do tofu -chdir="$stack" fmt; done

fmt-check:
    ruff format --check {{python_paths}}
    bash scripts/checks/lint-changed.sh yaml gitops home-assistant
    bash scripts/checks/lint-changed.sh nix
    for stack in tofu/*/; do tofu -chdir="$stack" fmt -check; done

check-python:
    bash scripts/checks/python.sh

check-nix target="all":
    bash scripts/checks/nix.sh {{target}}

# Evaluate Git-tracked files only. check-nix also runs lint and build planning.
eval-nix target="all":
    bash scripts/checks/nix.sh {{target}} --eval-only

cache-populate:
    nix build --no-link --print-out-paths \
      ./flake#nixosConfigurations.nas-01.config.system.build.toplevel \
      ./flake#nixosConfigurations.adguard-netbird-01.config.system.build.toplevel \
      ./flake#nixosConfigurations.homelab-01.config.system.build.toplevel \
      ./flake#nixosConfigurations.homelab-02.config.system.build.toplevel \
      ./flake#nixosConfigurations.homelab-03.config.system.build.toplevel \
      ./flake#nixosConfigurations.homelab-04.config.system.build.toplevel \
      ./flake#nixosConfigurations.homelab-05.config.system.build.toplevel \
      ./flake#checks.x86_64-linux.agent-workspace-network \
      ./flake#checks.x86_64-linux.agent-workspace-packet-flow \
      ./flake#checks.x86_64-linux.agent-workspace-host-reservations \
      ./flake#checks.x86_64-linux.agent-workspace-libvirt-normalization \
      ./flake#checks.x86_64-linux.zot-registry \
      ./flake#checks.x86_64-linux.zot-registry-service \
      ./flake#checks.x86_64-linux.gpu-pool-helper \
      ./flake#checks.x86_64-linux.niks3-cache-service \
      ./flake#checks.x86_64-linux.opnsense-types \
      ./flake#checks.x86_64-linux.opnsense-config \
      ./flake#checks.x86_64-linux.tofu-types \
      ./flake#checks.x86_64-linux.tofu-config \
      ./flake#checks.x86_64-linux.fleet-inventory \
      ./flake#checks.x86_64-linux.kiosk-tty1 \
      ./flake#checks.x86_64-linux.kernel-modules-aggregation \
      ./flake#checks.x86_64-linux.topology \
      ./flake#devShells.x86_64-linux.default \
      ./flake#devShells.x86_64-linux.ci \
      ./flake#devShells.x86_64-linux.ops \
      | niks3 push --stdin --server-url http://10.0.30.20:8090 --auth-token-path "${NIKS3_TOKEN_FILE:?set NIKS3_TOKEN_FILE to the niks3 push token file}"

deploy-fleet *args:
    python -m scripts.deploy_fleet {{args}}

# Reboot hosts onto their installed kernel (03:00-05:00 America/Chicago).
fleet-reboot *args:
    python -m scripts.fleet_reboot {{args}}

# Plan a rack or full homelab shutdown from the operator's LAN laptop.
[positional-arguments]
lab-shutdown *args:
    python -m scripts.lab_shutdown "$@"

[positional-arguments]
deployment-report *args:
    python -m scripts.ci.deployment_report "$@"

topology:
    mkdir -p artifacts
    nix build --no-write-lock-file './flake#topology' --out-link artifacts/topology

tofu-render:
    python -m scripts.tofu_config

tofu-check:
    python -m scripts.tofu_config --check

tofu-provider-options:
    python -m scripts.tofu_config --provider-options

opnsense-render: tofu-render

opnsense-check: tofu-check

opnsense-provider-options:
    python -m scripts.opnsense_config --provider-options

check-gitops:
    bash scripts/checks/gitops.sh

websites-render:
    python -m scripts.websites.render

websites-diff base="origin/main" head="WORKTREE":
    python -m scripts.websites.canonical diff {{base}} {{head}}

voice-stt backend="nemotron":
    python3 scripts/voice_stt_switch.py {{backend}}

jarvis-acoustic-eval *args:
    python3 scripts/jarvis_acoustic_eval.py {{args}}

voice-topology *args:
    python3 scripts/voice_topology.py --live {{args}}

voice-topology-check:
    python3 scripts/voice_topology.py --check

check-registry:
    bash scripts/checks/registry.sh

registry-inventory:
    mkdir -p artifacts/registry
    python -m scripts.registry inventory --output artifacts/registry/images.inventory.json

registry-snapshot-live:
    python -m scripts.registry snapshot-live

registry-resolve: registry-inventory
    python -m scripts.registry resolve --inventory artifacts/registry/images.inventory.json --output registry/images.lock.json

registry-plan:
    python -m scripts.registry plan --lock registry/images.lock.json

registry-promote *args="":
    python -m scripts.registry promote --lock registry/images.lock.json {{args}}

registry-check:
    bash scripts/checks/registry-refresh.sh
    python -m scripts.registry check --lock registry/images.lock.json

registry-check-auth report="artifacts/registry/auth-report.json":
    python -m scripts.registry check-auth --lock registry/images.lock.json --report {{report}}

# Serves a throwaway zot on loopback and asserts what its collector keeps, so
# the retention guarantee is tested rather than assumed. Touches nothing real.
registry-gc-fixture report="artifacts/registry/gc-fixture-report.json":
    python -m scripts.registry.gc_fixture --report {{report}}

# Pulls upstream mirror digests through the registry with a short-lived pod and
# prints the commit trailer a same-change update needs.
registry-prefetch +references:
    HOMELAB_AUTHORIZED=1 python -m scripts.registry.prefetch {{references}}

# Creates or rotates scoped publisher credentials for repositories whose
# lock-rendered policy already grants a publisher, and installs their
# deployment-scoped Woodpecker secrets. Restarts zot once.
registry-provision-publisher +repositories:
    python -m scripts.registry.provision_publisher {{repositories}}

registry-access-control output="artifacts/registry/access-control.json":
    python -m scripts.registry access-control --lock registry/images.lock.json --output {{output}}

registry-reconcile-retention report="artifacts/registry/retention-report.json":
    python -m scripts.registry reconcile-retention --lock registry/images.lock.json --report {{report}}

registry-copy report="artifacts/registry/import-report.json":
    python -m scripts.registry copy --lock registry/images.lock.json --report {{report}}

registry-verify report="artifacts/registry/verify-report.json":
    python -m scripts.registry verify --lock registry/images.lock.json --report {{report}}

registry-scan scans="artifacts/registry/trivy-scans.json":
    python -m scripts.registry scan --lock registry/images.lock.json --output {{scans}}

# Weekly trivy audit: scans every locked image by digest-pinned reference,
# then folds the reports into the decoupled CVE report. Exits nonzero when
# any image is vulnerable or unscannable, so the weekly schedule goes red.
# Copy and verify never depend on this; scanner outages stay indeterminate.
registry-cve-audit scans="artifacts/registry/trivy-scans.json" report="artifacts/registry/cve-report.json":
    python -m scripts.registry scan --lock registry/images.lock.json --output {{scans}}
    python -m scripts.registry audit-cves --lock registry/images.lock.json --scans {{scans}} --report {{report}}

check-tofu:
    bash scripts/checks/tofu.sh

check-docs:
    python -m scripts.checks.docs

# Move the Nix provider mirror CI uses to the versions the tofu locks pin.
tofu-providers-sync:
    python scripts/ci/sync_providers.py

provision-check-deps:
    export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentofu/plugins}"; mkdir -p "$TF_PLUGIN_CACHE_DIR"; pids=""; for stack in tofu/*/; do tofu -chdir="$stack" init -backend=false -lockfile=readonly & pids="$pids $!"; done; rc=0; for pid in $pids; do wait "$pid" || rc=1; done; exit "$rc"

refresh-crd-schemas:
    python scripts/checks/provision_schemas.py

task-new id *args:
    python -m scripts.agent task-new {{id}} {{args}}

task-resume id *args:
    python -m scripts.agent task-resume {{id}} {{args}}

task-checkpoint id *args:
    python -m scripts.agent task-checkpoint {{id}} {{args}}

task-export id *args:
    python -m scripts.agent task-export {{id}} {{args}}

status target *args:
    python -m scripts.agent status {{target}} {{args}}

check-ha:
    bash scripts/checks/home-assistant.sh

workspace-validate *args:
    python -m scripts.agent_workspaces --manifest config/agent-workspaces/workspaces.json validate {{args}}

workspace-plan *args:
    python -m scripts.agent_workspaces --manifest config/agent-workspaces/workspaces.json plan {{args}}

workspace-status id *args:
    python -m scripts.agent_workspaces --manifest config/agent-workspaces/workspaces.json status {{id}} {{args}}

workspace-provision id *args:
    python -m scripts.agent_workspaces --manifest config/agent-workspaces/workspaces.json provision {{id}} {{args}}

workspace-deprovision id *args:
    python -m scripts.agent_workspaces --manifest config/agent-workspaces/workspaces.json deprovision {{id}} {{args}}

netbird-agent-workspaces *args:
    python scripts/netbird_agent_workspaces.py {{args}}

ha-inventory *args:
    python -m scripts.home_assistant inventory {{args}}

ha-capture *args:
    python -m scripts.home_assistant capture {{args}}

ha-diff *args:
    python -m scripts.home_assistant diff {{args}}

ha-adopt *args:
    python -m scripts.home_assistant adopt {{args}}

ha-validate *args:
    python -m scripts.home_assistant validate {{args}}

ha-plan *args:
    python -m scripts.home_assistant plan {{args}}

ha-apply *args:
    python -m scripts.home_assistant apply {{args}}

ha-verify *args:
    python -m scripts.home_assistant verify {{args}}

ha-revert *args:
    python -m scripts.home_assistant revert {{args}}

# Live Jarvis routing eval (executes local-path device actions; run when
# someone is home to observe). Offline corpus checks run in the unit suite.
jarvis-eval-live *args:
    python -m scripts.jarvis_eval {{args}}

# One-command change delivery: push, PR, wait for required CI, merge, run
# the routed deployment operations, and verify Flux. See docs/runbooks/ship.md.
[positional-arguments]
ship *args:
    python -m scripts.agent.ship "$@"

# Forgejo PR flow for agents. Requires `tea` login and the dedicated
# git-agent SSH identity (see docs/runbooks/ci-pipelines.md). Publishing and
# merging require explicit authorization. Merge only after validation-v2 is
# green.
forgejo-pr title target="main":
    tea pr create --repo JEFF7712/homelab --base '{{target}}' --head $(git branch --show-current) --title '{{title}}'

forgejo-merge index:
    tea pr merge --repo JEFF7712/homelab {{index}}

woodpecker-settings mode="plan":
    python -m scripts.ci.woodpecker_settings {{mode}}

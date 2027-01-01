#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
for tool in ruff pyright python; do command -v "$tool" >/dev/null || { echo "missing required tool: $tool; run nix develop ./flake" >&2; exit 127; }; done
# Keep equal to python_paths in the justfile (tests/test_python_gate_paths.py).
ruff_paths=(
  scripts opnsense_reconciler tests flake/modules services/bus-display
  services/led-matrix services/song-timeline gitops/observability/network-monitor gitops/media/spotify-sync
  gitops/offline/kiwix-update gitops/canvas/app gitops/inference gitops/gpu-hub/app
)
# Scripts that ConfigMap generators deploy from gitops/, linted but not
# formatted: they were extracted byte for byte from inline ConfigMaps, and
# reformatting them would only churn running workloads.
ruff_lint_only_paths=(
  gitops/automation gitops/media
  gitops/media/lidarr-extended/10-render-extended-conf
  gitops/voice/exporter gitops/voice/satellite
)
if [[ "${CI_LINT_EXTERNAL:-0}" != "1" ]]; then
  ruff format --check "${ruff_paths[@]}"
fi
ruff check --select E,F,I,UP --ignore E501 "${ruff_paths[@]}" "${ruff_lint_only_paths[@]}"
# Left out of pyright because their imports exist only on the target host or
# in a separate environment, not in this dev shell: the MQTT/BLE/NVML/numpy
# host bridges in flake/modules (ledfx-roku-bridge, roku-bridge,
# apollo-ble-bridge, controller-pairer, bedroom-audio-fft,
# nvidia_gpu_exporter), scripts/jarvis_wake_eval.py, scripts/voice_id, and
# the services/* subprojects, which type-check in their own uv environments,
# and gitops/voice/satellite's __main__.py and satellite.py, patched copies
# of upstream linux-voice-assistant modules that import its package.
pyright_paths=(
  scripts/agent scripts/ci scripts/registry scripts/cloudflare scripts/websites
  scripts/verifier scripts/home_assistant
  scripts/agent_workspaces scripts/checks scripts/omarchy_vm scripts/switches scripts/voice
  scripts/deploy_fleet.py scripts/opnsense_config.py scripts/tofu_config.py
  scripts/fleet_reboot.py scripts/jarvis_acoustic_eval.py scripts/jarvis_eval.py
  scripts/jev_decision_gate.py scripts/k3s_backup_source.py scripts/nemotron_bench.py
  scripts/netbird_agent_workspaces.py scripts/prometheus_storage_migrate.py
  scripts/record_jev_decisions.py scripts/recovery_guest.py scripts/recovery_host.py
  scripts/recovery_pack.py scripts/score_l1_acceptance.py
  scripts/lan_gateway.py
  scripts/homelab_ops_access.py
  scripts/voice_stt_switch.py scripts/voice_topology.py scripts/canvas_token.py scripts/canvas_vendor.py scripts/gpu_run.py scripts/gpu_pool.py scripts/gpu_node/gpu_pool_guard.py
  gitops/canvas/app gitops/gpu-hub/app gitops/inference/gateway.py
  flake/modules/moonlight-autostart.py flake/modules/repo_monitor.py flake/modules/kiosk-rotate.py
  flake/modules/kiosk-frame-watchdog.py
  flake/modules/kiosk-ha-token-seed.py flake/modules/jarvis-spectrum.py
  flake/modules/bedroom-bluetooth.py flake/modules/omarchy_vm
  gitops/observability/network-monitor/monitor.py gitops/media/spotify-sync/sync.py
  gitops/automation/forgejo-dashboard/dashboard.py
  gitops/automation/renovate-reviewer/renovate-agent.py
  gitops/media/arr-queue-hygiene/hygiene.py gitops/media/arr-secret-sync/sync.py
  gitops/media/beets/nightly.py gitops/media/jellyfin-backup/backup.py
  gitops/media/soularr/run.py gitops/media/navidrome-lookup/lookup.py
  gitops/media/lidarr-extended/10-render-extended-conf
  gitops/voice/exporter/exporter.py gitops/voice/satellite/__init__.py
  gitops/voice/satellite/healthcheck.py gitops/voice/satellite/stream_ducker.py
  opnsense_reconciler
)
pyright "${pyright_paths[@]}" &
pyright_pid=$!

if [[ -n "${CI_SCOPED_TEST_MODULES:-}" ]]; then
  read -ra scoped_modules <<< "$CI_SCOPED_TEST_MODULES"
  python -m scripts.ci.tests --jobs "${CI_UNIT_TEST_JOBS:-1}" \
    --output artifacts/ci/unit-tests.xml "${scoped_modules[@]}" &
elif [[ "${CI_UNIT_TESTS_EXTERNAL:-0}" == "1" ]]; then
  # repository-contract runs the suite in the Nix sandbox, where every module
  # that needs a real nix (shutil.which("nix")) skips, so run those here.
  # all.sh's SKIP_NIX_EVAL=1 spares the nix lane's host evaluation that the
  # flake lane repeats; it must not skip these tests as well. Two workers
  # (one module each) cut the subset from 176 s to 120 s; each module's
  # evaluator peaks near 0.8 GB beside the flake lane's.
  SKIP_NIX_EVAL=0 python -m scripts.ci.tests --start tests --nix-integration \
    --jobs "${CI_NIX_INTEGRATION_JOBS:-2}" \
    --output "${CI_TEST_REPORT:-artifacts/ci/nix-integration.xml}" &
elif [[ -n "${CI_TEST_REPORT:-}" ]]; then
  python -m scripts.ci.tests --output "$CI_TEST_REPORT" &
elif [[ "${CI_UNIT_TEST_JOBS:-1}" -gt 1 ]]; then
  # CI validation (scripts/ci/validate.py) sets the worker count: run
  # serially, the whole suite took about six of a branch push's nine minutes
  # on one CPU (2026-12-22). Local runs stay serial inside the agent
  # workspaces' shared memory.
  python -m scripts.ci.tests --jobs "$CI_UNIT_TEST_JOBS" \
    --output artifacts/ci/unit-tests.xml &
else
  python -m unittest discover -s tests -v &
fi
unittest_pid=$!

pyright_rc=0
unittest_rc=0
wait "$pyright_pid" || pyright_rc=$?
wait "$unittest_pid" || unittest_rc=$?

if [[ $pyright_rc -ne 0 ]]; then
  exit "$pyright_rc"
fi
if [[ $unittest_rc -ne 0 ]]; then
  exit "$unittest_rc"
fi

#!/usr/bin/env bash
# Invoked inside the chosen WSL distribution by GpuPool.ps1.
set -euo pipefail

action=$1
machine=$2
gpu=$3
memory=$4
cpus=$5
image=$6
hours=$7
accept=$8
auto_update=$9
client="$HOME/.local/bin/gpu-pool"

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

check_host() {
    grep -qi microsoft /proc/sys/kernel/osrelease && [[ -c /dev/dxg ]] ||
        fail 'Use a GPU-capable WSL 2 distribution with the Windows NVIDIA driver.'
    [[ $EUID -ne 0 && $(cat /proc/1/comm) == systemd ]] ||
        fail 'Use a regular Linux user with sudo and systemd as PID 1.'
    [[ -x "$client" ]] || fail 'Install the reviewed client at ~/.local/bin/gpu-pool.'
    for tool in sudo python3 docker nvidia-smi systemctl; do
        command -v "$tool" >/dev/null || fail "Missing $tool in this distribution."
    done
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || fail 'Python 3.9 or newer is required.'
    systemctl is-active --quiet docker || fail 'Docker Engine must run inside this distribution.'
    local uuid endpoint daemon actual
    uuid=$(nvidia-smi --query-gpu=uuid --format=csv,noheader,nounits | sed -n "$((gpu + 1))p")
    [[ "$uuid" == GPU-* ]] || fail "GPU index $gpu is unavailable."
    endpoint=$(sudo docker context inspect --format '{{.Endpoints.docker.Host}}')
    [[ "$endpoint" == unix:///var/run/docker.sock ]] || fail 'Expected the local rootful Docker socket.'
    daemon=$(sudo docker info --format '{{.OperatingSystem}} {{json .SecurityOptions}}')
    [[ "$daemon" != *'Docker Desktop'* && "$daemon" != *rootless* ]] ||
        fail 'Remote, desktop-managed and rootless engines are unsupported.'
    sudo iptables -w 5 -nL DOCKER-USER >/dev/null ||
        fail 'The Linux helper requires Docker with the DOCKER-USER iptables chain.'
    [[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]] ||
        fail 'Supply -ProbeImage with the full local sha256 image ID of a trusted CUDA image.'
    # Use the same device selector and user as the lender. Reject runtimes
    # exposing all cards despite the caller selecting one.
    actual=$(sudo docker run --rm --pull=never --network=none --read-only         --user=61077:61077 --cap-drop=ALL --security-opt=no-new-privileges         --gpus="device=$uuid" --entrypoint=nvidia-smi "$image"         --query-gpu=uuid --format=csv,noheader,nounits)
    [[ "$actual" == "$uuid" ]] || fail 'The runtime did not expose exactly the selected GPU.'
    printf 'WSL prerequisites passed for GPU %s. No pool registration was made by the checks.\n' "$gpu"
}

case "$action" in
    Check) check_host ;;
    Login) exec "$client" login ;;
    Lend)
        check_host
        args=(lend --name "$machine" --gpu "$gpu" --memory "$memory" --cpus "$cpus")
        if [[ -n "$hours" ]]; then args+=(--hours "$hours"); fi
        if [[ -n "$accept" ]]; then args+=(--accept "$accept"); fi
        if [[ "$auto_update" == 1 ]]; then args+=(--auto-update "$HOME/.config/gpu-pool/release.pub"); fi
        exec "$client" "${args[@]}"
        ;;
    Machine) exec "$client" machine ;;
    Pause) exec "$client" pause ;;
    Pause30) exec "$client" pause --minutes 30 ;;
    Drain) exec "$client" drain ;;
    Resume) exec "$client" resume ;;
    Upgrade) check_host; exec "$client" upgrade ;;
    Unlend) exec "$client" unlend ;;
    *) fail 'Unknown action.' ;;
esac

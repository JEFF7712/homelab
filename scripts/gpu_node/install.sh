#!/usr/bin/env bash
# Join Sam's PC (Pop!_OS/Ubuntu 24.04) to the cluster as a GPU-only k3s worker.
# Run as root from a directory holding this file, gpu_pool_guard.py and:
#   join-token   K10<ca hash>::<bootstrap token>, valid for workers only
#   pause-token  token of the sam-pc-pause ServiceAccount
#   cluster-ca.crt
# It starts paused. uninstall.sh reverses it. See docs/runbooks/sams-pc.md.
set -euo pipefail
cd "$(dirname "$0")"

K3S_VERSION=v1.36.7+k3s1
K3S_SHA256=4fb5ac92de0e3a374e84120d2b4b593aa70e2b48a15a5f75fe5b609bf056122f
STORAGE=/home/freeze/Storage
IMAGE=$STORAGE/homelab-gpu-pool.img
DISK=/var/lib/homelab-gpu

((EUID == 0)) || { echo 'run as root' >&2; exit 1; }
for file in gpu_pool_guard.py join-token pause-token cluster-ca.crt; do
  [[ -s $file ]] || { echo "missing $file" >&2; exit 1; }
done
nvidia-smi >/dev/null || { echo 'the NVIDIA driver is not working; reboot first' >&2; exit 1; }
for path in /var/lib/rancher /var/lib/kubelet "$IMAGE"; do
  [[ ! -e $path ]] || { echo "$path already exists; run uninstall.sh first" >&2; exit 1; }
done
mountpoint -q "$STORAGE" || { echo "$STORAGE is not mounted" >&2; exit 1; }

# A 100 GB file system in a file: pool images and scratch data cannot use more.
fallocate -l 100G "$IMAGE"
chmod 600 "$IMAGE"
mkfs.ext4 -q -m 0 -L homelab-gpu "$IMAGE"
mkdir -p "$DISK" /var/lib/rancher /var/lib/kubelet
cat >>/etc/fstab <<EOF
$IMAGE $DISK ext4 loop,nofail,x-systemd.requires-mounts-for=$STORAGE 0 0 # homelab-gpu
$DISK/rancher /var/lib/rancher none bind,nofail,x-systemd.requires-mounts-for=$DISK 0 0 # homelab-gpu
$DISK/kubelet /var/lib/kubelet none bind,nofail,x-systemd.requires-mounts-for=$DISK 0 0 # homelab-gpu
EOF
systemctl daemon-reload
mount "$DISK"
mkdir -p "$DISK/rancher" "$DISK/kubelet"
mount /var/lib/rancher
mount /var/lib/kubelet

# k3s registers the nvidia runtime when it finds this toolkit.
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey |
  gpg --dearmor --yes -o /usr/share/keyrings/homelab-nvidia-container-toolkit.gpg
echo 'deb [signed-by=/usr/share/keyrings/homelab-nvidia-container-toolkit.gpg] https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /' \
  >/etc/apt/sources.list.d/homelab-nvidia-container-toolkit.list
apt-get update -q
# The kubelet mounts the pool share with nfs-common. NFS 4 needs no rpcbind,
# which would listen on every network.
systemctl mask rpcbind.service rpcbind.socket
apt-get install -qy nvidia-container-toolkit nfs-common

curl -fsSL -o /usr/local/bin/k3s.new \
  "https://github.com/k3s-io/k3s/releases/download/${K3S_VERSION/+/%2B}/k3s"
echo "$K3S_SHA256  /usr/local/bin/k3s.new" | sha256sum --check --quiet
chmod 755 /usr/local/bin/k3s.new
mv /usr/local/bin/k3s.new /usr/local/bin/k3s

install -d -m 700 /etc/rancher/k3s /etc/homelab-gpu
install -d -m 755 /var/lib/homelab-gpu-guard
install -m 600 join-token pause-token cluster-ca.crt /etc/homelab-gpu/
install -m 755 gpu_pool_guard.py /usr/local/bin/gpu-pool
touch /var/lib/homelab-gpu-guard/paused

# The cluster names images by the lab registry's mirror paths. This machine gets
# no registry login, so it takes the same digests from the public registries.
{
  printf 'mirrors:\n  registry.rupan.dev:\n    endpoint:\n'
  for host in quay.io nvcr.io ghcr.io registry.k8s.io registry-1.docker.io; do
    printf '      - https://%s\n' "$host"
  done
  printf '    rewrite:\n'
  # k3s copies these into TOML unescaped, so no backslashes.
  # shellcheck disable=SC2016
  for host in docker.io quay.io nvcr.io ghcr.io registry.k8s.io; do
    printf '      "^upstream/%s/(.*)": "$1"\n' "${host//./[.]}"
  done
} >/etc/rancher/k3s/registries.yaml

# About 12 GB of memory and half the CPU threads are left for Jobs.
cat >/etc/rancher/k3s/config.yaml <<'EOF'
server: https://10.0.30.11:6443
token-file: /etc/homelab-gpu/join-token
node-name: sam-pc
node-label:
  - nvidia.com/gpu.present=true
  - homelab.rupan.dev/gpu-memory-gib=12
node-taint:
  - nvidia.com/gpu=sam-pc:NoSchedule
kubelet-arg:
  - system-reserved=cpu=12,memory=19Gi
  - eviction-hard=memory.available<1Gi,nodefs.available<5Gi,imagefs.available<10Gi
  - container-log-max-size=10Mi
  - container-log-max-files=3
EOF

# At shutdown, Jobs get time to save and go back in the queue.
install -d -m 700 /var/lib/rancher/k3s/agent/etc/kubelet.conf.d
cat >/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/50-homelab-shutdown.conf <<'EOF'
apiVersion: kubelet.config.k8s.io/v1beta1
kind: KubeletConfiguration
shutdownGracePeriod: 40s
shutdownGracePeriodCriticalPods: 5s
EOF

cat >/etc/NetworkManager/conf.d/homelab-gpu.conf <<'EOF'
[keyfile]
unmanaged-devices=interface-name:cilium*;interface-name:lxc*
EOF
systemctl reload NetworkManager

# Cilium expects an API server on 127.0.0.1:6443, as on the server nodes; an
# agent has it on 6444 (same redirect as flake/modules/k3s-server.nix).
cat >/etc/homelab-gpu/redirect.nft <<'EOF'
table ip homelab_gpu
delete table ip homelab_gpu
table ip homelab_gpu {
  chain output {
    type nat hook output priority -100;
    ip daddr 127.0.0.1 tcp dport 6443 redirect to :6444
  }
}
EOF

cat >/etc/systemd/system/homelab-gpu-node.service <<'EOF'
[Unit]
Description=Homelab GPU pool worker (k3s agent)
After=network-online.target
Wants=network-online.target
RequiresMountsFor=/var/lib/rancher /var/lib/kubelet
AssertPathIsMountPoint=/var/lib/rancher
AssertPathIsMountPoint=/var/lib/kubelet

[Service]
Type=notify
ExecStartPre=-/sbin/modprobe -a br_netfilter overlay
ExecStartPre=/usr/sbin/nft -f /etc/homelab-gpu/redirect.nft
ExecStart=/usr/local/bin/k3s agent
KillMode=process
Delegate=yes
LimitNOFILE=1048576
LimitNPROC=infinity
TasksMax=infinity
TimeoutStartSec=0
Restart=always
RestartSec=5s

[Install]
WantedBy=multi-user.target
EOF
cat >/etc/systemd/system/homelab-gpu-guard.service <<'EOF'
[Unit]
Description=Pause homelab GPU jobs while Sam uses the GPU
After=homelab-gpu-node.service

[Service]
Environment=HOME=/root
ExecStart=/usr/local/bin/gpu-pool guard
Restart=always
RestartSec=2s

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now homelab-gpu-guard.service homelab-gpu-node.service
echo 'installed and paused; "gpu-pool resume" accepts Jobs'

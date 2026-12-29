#!/usr/bin/env bash
# Remove everything install.sh added, including pool images and scratch data.
# nvidia-container-toolkit and nfs-common stay; `apt remove` them if unwanted.
set -uo pipefail
((EUID == 0)) || { echo 'run as root' >&2; exit 1; }

systemctl disable --now homelab-gpu-guard.service homelab-gpu-node.service
# KillMode=process leaves the containers running when k3s stops.
for scope in /sys/fs/cgroup/kubepods*; do
  [[ -e $scope/cgroup.kill ]] && echo 1 >"$scope/cgroup.kill"
done
pkill -f '/var/lib/rancher/k3s/data/.*/containerd' || true
sleep 3
awk '$2 ~ "^/(run/k3s|run/netns/cni-|var/lib/kubelet/|var/lib/rancher/)" { print $2 }' /proc/self/mounts |
  sort -r | xargs -r -n1 umount
for link in cilium_vxlan cilium_net cilium_host; do ip link delete "$link" 2>/dev/null; done
nft delete table ip homelab_gpu
umount /var/lib/kubelet /var/lib/rancher /var/lib/homelab-gpu || {
  echo 'pool storage is still in use; reboot and run this again' >&2
  exit 1
}
sed -i '/# homelab-gpu$/d' /etc/fstab
rmdir /var/lib/kubelet /var/lib/rancher /var/lib/homelab-gpu
rm -f /home/freeze/Storage/homelab-gpu-pool.img /usr/local/bin/k3s /usr/local/bin/gpu-pool \
  /etc/systemd/system/homelab-gpu-{node,guard}.service /etc/NetworkManager/conf.d/homelab-gpu.conf \
  /etc/systemd/logind.conf.d/99-kubelet.conf /etc/rancher/k3s/{config,registries}.yaml /etc/cni/net.d/05-cilium.conflist \
  /etc/apt/sources.list.d/homelab-nvidia-container-toolkit.list \
  /usr/share/keyrings/homelab-nvidia-container-toolkit.gpg
rm -rf /etc/homelab-gpu /var/lib/homelab-gpu-guard
systemctl unmask rpcbind.service rpcbind.socket
systemctl daemon-reload
systemctl reload NetworkManager
echo 'removed; reboot to clear the leftover network rules'

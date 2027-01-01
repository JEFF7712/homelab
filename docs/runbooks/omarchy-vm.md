# Akshath Omarchy VM (decommissioned)

Akshath's guest on homelab-05 was removed on 2027-01-01 at his confirmation
that he no longer needs it. Its service, bridge, firewall rules, SSH forward
on `10.0.30.15:2222`, metrics, alerts and dashboard are gone, and the kubelet
reservation on homelab-05 dropped by 4 CPUs and 5 GiB.

No deployment deletes its data: `/persist/omarchy-vm/akshath` on homelab-05
still holds `system.qcow2` (about 16 GiB allocated), `OVMF_VARS.fd` and the
installer inputs, and no backup exists. Only root can delete it, permanently.

To bring the guest back, revert the commit that removed
`flake/modules/omarchy-vm.nix` and deploy homelab-05; it boots the retained
disk.

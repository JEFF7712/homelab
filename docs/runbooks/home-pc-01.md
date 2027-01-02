# home-pc-01 (remote gaming desktop)

`home-pc-01` is an HP Pavilion Gaming Desktop 690 (Ryzen 7 1700, Radeon RX 550,
16 GB, one 1 TB HDD) at another house, running Plasma for the family. It is a
NetBird peer only (`100.94.53.129`, `home-pc-01.netbird.cloud`); it has no LAN
address, so it is not an inventory host. `flake/flake.nix` adds it to
`nixosConfigurations` through `remoteHosts`.

## Access

LAN hosts cannot open connections into the mesh directly (see
[NetBird](netbird.md)). CI and the agent VM (both seen as `homelab-04`) use the
`home-pc-01-ssh` relay on `adguard-netbird-01`, `10.0.30.10:2201`, which
reconnects from `100.94.249.145`: the source `flake/modules/remote-host-access.nix`
admits for the CI deploy key (`rupan`) and the agent VM observer key. The
NetBird policy `homelab-to-home-pc-01` admits `adguard-netbird-01` on TCP 22;
it is dashboard state, managed through the NetBird API. Operator keys stay
unrestricted on `rupan`. The policy `homelab-admins-to-home-pc-01-ssh` admits
`homelab-admins` devices directly on TCP 22 (`ssh rupan@100.94.53.129`), so
operator access does not depend on the homelab. Users are mutable: family
members manage their own passwords with `passwd`.

```sh
ssh -p 2201 agent-observer@10.0.30.10   # read-only, from the agent VM
```

The peer has login expiration disabled so it never drops off the mesh.

Keep the peer out of every NetBird group except `All`. It starts no connections
to the homelab, and the policies for it name the peer itself. It joined under
the owner's account, whose auto-group put it in `homelab-admins` and gave the
family PC all homelab subnets until 2027-01-01. Group propagation is on, so
check its groups again after changing the owner's auto-groups.

## Deploy

`just ship` routes `flake/hosts/home-pc-01/`, `flake/modules/fleet-ssh-keys.nix`
and `config/ci/remote-hosts.known_hosts` to `deploy-home-pc-01`, which builds
on the PC (`--build-host`) through the relay and checks that the system is
`running` with NetBird, sshd, the display manager and `/home` up. The host key
is pinned for the relay endpoint in `config/ci/remote-hosts.known_hosts`. The PC may be off or in use; it is not in
`deploy-fleet`. Resume a failed run with `just ship --resume <sha> --deploy
deploy-home-pc-01`.

## Desktop

`flake/hosts/home-pc-01/desktop.nix` gives the family a finished desktop: a
Plymouth splash with the HP firmware logo (`bgrt`) and a silent boot, the
Breeze SDDM login, Noto fonts (CJK and emoji), Chrome, LibreOffice, VLC, Zoom,
Spotify and Discord, network printing (CUPS with Avahi), Bluetooth, fwupd
firmware updates, KDE Connect, and Flatpak with Flathub in Discover for
user-installed apps.

The boot menu is hidden. To boot an older generation (for example after a
bad deploy), hold **Space** while the PC powers on and pick it from the
systemd-boot menu. `tests/test_home_pc_01.py` keeps the remote-safety settings
(C-state limit, watchdog, panics, no sleep, `nofail` `/home`) in place.

## Games

`flake/hosts/home-pc-01/gaming.nix`: Steam with Proton-GE and Protontricks for the Steam library; Wine (staging, WoW64) with Winetricks, Lutris (any installer or store), Heroic (Epic, GOG, Amazon) and Bottles (isolated per-app prefixes) for Windows games bought elsewhere; Gamescope, GameMode and MangoHud; FlightGear with the Honeycomb HID profiles; Prism Launcher.

### X-Plane 11

Open **Games → X-Plane 11** in Plasma. The launcher uses a local Steam install
(app 269950), then checks Laminar's Linux installation list and the usual
Desktop and home directories. Otherwise it opens the official Linux installer.
Choose the demo or enter a purchased Laminar key locally. Steam owners should
install through Steam first. Reopen the same menu item after installation.
In Settings → Joystick calibrate the Honeycomb Alpha and Bravo before flying.

`flake/hosts/home-pc-01/x-plane.nix` pins the installer and supplies GTK 2
and GLU in a private Steam runtime. Run `x-plane-11 --check` to verify installer
library resolution without starting a desktop session.

## Uptime monitor

Gatus on port 8080 (NetBird `wt0` only) probes every public hostname from
outside the LAN; see [uptime monitor](uptime-monitor.md).

## Offsite backup

The PC holds the homelab's offsite backup copy: an append-only restic
`rest-server` on port 8000 (NetBird `wt0` only) storing
`/home/.offsite-backup`. `adguard-netbird-01` pushes to it weekly (Mondays); see
[external backup recovery](external-backup-recovery.md#offsite-copy-home-pc-01).
The service sees an empty `/home` with only that directory bound in.

## Hardware quirks

- **CPU idle freeze:** first-gen Ryzen can hang a core in C6, exposed as `C2`
  by `acpi_idle`. `processor.max_cstate=1` keeps C1 only, but the PC still
  froze on 2026-12-29 and 2026-12-30, so `disable-ryzen-c6.service` also clears
  the CPU's own C6 enable bits. This can lower the single-core boost clock. Its
  log must say `C6 State - Core - Disabled` after the first run.
- **Watchdog:** the SP5100 TCO watchdog resets the PC 30 s after systemd stops
  responding, and lockups panic and reboot after 10 s. It is armed from the
  initrd, so a freeze during boot resets the PC too. A hang in the firmware
  before Linux starts still needs the power button.
- **Crash dumps:** after a panic, the next boot writes the saved kernel log to
  the journal: `journalctl -u systemd-pstore -o verbose --all`. The dump of
  2026-12-30 predates this and is in `/var/lib/systemd/pstore` (root only).
- **Firmware:** BIOS F.14 (2018-07-12). HP lists F.60 for board 8433 (avoid
  F.57). It is not on LVFS, so updating needs a person at the PC.
- **No sleep:** the sleep targets are disabled. Plasma's idle suspend took the
  PC off NetBird for three hours on 2026-11-23; screens still blank.
- **TPM:** the HP ACPI TPM2 table is broken (`tpm_crb_acpi` `-EBUSY`);
  `systemd.tpm2.enable = false` avoids two 90 s waits for `/dev/tpm0`.
- **GPU:** the installer kernel hung in `amdgpu` flip-done timeouts; the latest
  kernel is used.

## Disk

| Partition | Size | Mount |
|---|---|---|
| `sda1` (`home`) | 622 GB | `/home`, `nofail` so a failed mount still boots |
| `sda6` (`NIXBOOT`) | 2 GB | `/boot` (systemd-boot; fallback `\EFI\BOOT\BOOTX64.EFI` is second in the firmware order) |
| `sda7` (`nixos`) | 308 GB | `/` |

Windows was removed on 2026-11-23; the pre-removal partition table is in
`/root/sda-partition-table-before-windows-removal.sfdisk`. A store damaged by an
interrupted install was repaired with `nix-store --verify --check-contents
--repair`; run the same if units fail on unreadable or empty store files.

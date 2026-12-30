# Lend a Windows GPU through WSL 2

This experimental companion launches the [Linux helper](gpu-hub.md) inside one named WSL distribution. Windows provides the controls and GPU driver. The helper runs under Linux systemd. The companion makes no Windows administrator, startup, driver or firewall changes.

## Before registering

1. Use Windows 11, PowerShell 7.4 or later, an NVIDIA GPU with [CUDA on WSL](https://learn.microsoft.com/en-us/windows/ai/directml/gpu-cuda-in-wsl), and an updated WSL 2 Ubuntu distribution. Run `wsl.exe --list --verbose` and check its exact name and version. Use the [Windows NVIDIA driver](https://docs.nvidia.com/cuda/wsl-user-guide/index.html). Avoid installing a Linux display driver inside WSL.
2. Enable [systemd for that distribution](https://learn.microsoft.com/en-us/windows/wsl/systemd). Use a regular Linux account with sudo, Python 3.9+, a working `nvidia-smi` on PATH and rootful Docker Engine with the NVIDIA Container Toolkit. Docker must run **inside this distribution**, using its local Unix socket and the iptables DOCKER-USER chain. Docker Desktop integration, remote daemons and rootless Docker are unsupported. The helper configures Linux networking where containers run.
3. In WSL, install a reviewed copy of the pool client as `~/.local/bin/gpu-pool` and mark it executable. See [setup](../../gitops/gpu-hub/app/agents.md). Have a trusted CUDA image already available to this Docker engine. Run `sudo docker image inspect --format '{{.Id}}' IMAGE` and note the full local image ID. The check starts a disposable, network-disabled container from this image with the helper's device selector and user. It refuses runtimes that cannot select the requested GPU. It never pulls an image.
4. Only lend to people you trust. WSL has driver and device-selection limitations. Linux game detection cannot see native Windows games. Pause manually before gaming. Keep a WSL terminal open while lending and drain before suspending, rebooting or shutting down WSL.

## Start the desktop controls

Keep `GpuPool.ps1` and `worker.sh` together in [windows-pool](../../scripts/gpu_node/windows-pool/). Open a normal PowerShell 7 terminal there. Replace the sample values with your distribution, a unique machine name and allowed pool members.

```powershell
$image = Read-Host 'Local CUDA image ID including sha256 prefix'
.\GpuPool.ps1 -Distro Ubuntu -Machine sam-laptop -Gpu 0 -Memory 4 -Cpus 2 -ProbeImage $image -Accept 'sam,alex' -Hours '22:00-07:00'
```

For a per-user Start menu shortcut, run the installer from the same directory. It copies the Windows controls and Bash runner into `%LOCALAPPDATA%\GpuPool`. It leaves Linux installation and login to you. Rerun the installer to update the controls or settings.

```powershell
.\Install-GpuPool.ps1 -Distro Ubuntu -Machine sam-laptop -ProbeImage $image -Accept 'sam,alex' -Hours '22:00-07:00'
```

Open **GPU Pool (WSL)** in Start. Minimize to the notification area and right-click the icon to check status, pause, drain or resume. Double-click to restore. Exit leaves the helper running. Run `.\Install-GpuPool.ps1 -Uninstall` to remove just the Windows controls and shortcut.

To opt into signed helper updates, obtain the trusted OpenSSH Ed25519 public key independently from the operator. Save it inside WSL at `~/.config/gpu-pool/release.pub` and add `-AutoUpdate` to the installer or desktop launch command before starting lending. The client must match the signed release. The Linux service updates only while idle. The Windows controls and the user's local CLI still require manual upgrades.

Keep the terminal visible for Linux password prompts. **Check** verifies prerequisites and the selected GPU without registering. **Login** asks for your personal pool key in the terminal. The companion never accepts a key on the command line. **Start lending** repeats the check, registers the machine and installs the Linux systemd service via sudo. Without `-Accept`, all pool members may use it. Hours follow the distribution's local clock.

**Status** displays the helper's last local report. Confirm that the machine also appears online at [gpu.rupan.dev](https://gpu.rupan.dev). **Pause** and **Pause 30 min** interrupt current work. **Drain** finishes current work and blocks new jobs. **Resume** clears both manual controls. **Upgrade** requires a drained helper and a freshly reviewed client in `~/.local/bin`. Closing the window leaves the Linux service installed.

Each control also works in the terminal. Use the same distribution every time.

```powershell
.\GpuPool.ps1 -Distro Ubuntu -Action Drain
.\GpuPool.ps1 -Distro Ubuntu -Action Machine
.\GpuPool.ps1 -Distro Ubuntu -Action Unlend
```

Wait for `draining` before uninstalling to avoid interrupting work. If remote removal fails, retry from WSL with `~/.local/bin/gpu-pool unlend --name sam-laptop`. Check `journalctl -u gpu-pool-helper` inside WSL for service errors.

## Verification

Run `pwsh -NoProfile -File scripts/gpu_node/windows-pool/Test-GpuPool.ps1` for offline argument tests. Linux also exercises dispatch using a simulated client. Run `scripts/dev shellcheck scripts/gpu_node/windows-pool/worker.sh` for the Bash entry point. A real Windows desktop and GPU are required to verify WinForms, terminal prompts, the runtime check and the full lending cycle.

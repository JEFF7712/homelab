# Hardware

## HP Chromebook 14 G5 — $0

- CPU: Intel Celeron N3350
- RAM: 4 GB
- Storage: 24 GB eMMC
- MAC: 0c:37:96:b2:a6:1f

## HP EliteDesk 800 G3 Mini — $214.97

- Unit: $72.85
- CPU: Intel Core i5-6500T (35 W)
- RAM: 16 GB DDR4 SODIMM
- Storage: 500 GB SSD, 1 TB WD Black SN850X NVMe 2280 — $110.00
- NIC: 2× 1 GbE (second port $20.00)
- MAC: 18:60:24:28:7d:1a
- PSU: 90W 19V 4.74A, 7.4×5.0 mm — $12.12

## CLI ar9070 ×2 — $63.75

- CPU: AMD Ryzen Embedded V1605B (4C/8T, Vega 8)
- RAM: 16 GB
- Storage: 64 GB SSD (live-verified on both units, 2026-11-11)
- NIC: 1 GbE
- MAC (unit 1): 00:50:ac:93:01:b0
- MAC (unit 2): 00:50:ac:93:02:d6
- Unit 2 (homelab-03) resets its BIOS settings after power loss, so it
  stays off or fails to boot until boot order and AC power recovery are set
  again; unit 1 keeps its settings. Suspected dead CMOS coin cell (not yet
  inspected, 2026-12-15).

## Dell Wyse 5070 — $32.71

- Role: `adguard-netbird-01`, NixOS AdGuard and NetBird appliance
- Unit: $32.71
- CPU: Intel Celeron J4105
- RAM: 8 GB
- Storage: 64 GB SSD; 1 TB HGST HTS721010A9E630 HDD mounted at `/mnt/backups` (live-verified 2026-11-11)
- NIC: 1 GbE
- MAC: 54:48:10:d2:0f:78

## Jonsbo N2 — $961.92

- Case: Jonsbo N2, black, 5× 3.5" hot-swap — $128.90
- PSU: Lian Li SP750 V2, SFX, Gold — $124.99
- Cooler: Noctua NH-L9a-AM4 — $49.95
- CPU: AMD Ryzen 5 5600G — $99.11
- Board: Gigabyte B550I AORUS PRO AX — $188.99
- RAM: 1× 16 GB DDR4 ECC UDIMM (unbuffered) — $79.11
- HBA: LSI/Broadcom 9300-8i, IT mode, low-profile + 2× SFF-8643 → 4× SATA forward — $64.98
- Cables: 90° SATA data pack — $9.89
- Storage: 2× WD PC SN520 256 GB NVMe 2280 — $56.00
- Storage: Seagate Exos X16 ST10000NM002G, 10 TB SAS — $110.00
- Storage: Seagate BarraCuda ST2000DM008, 2 TB, 7200 RPM, 256 MB cache, SATA 6 Gb/s, 3.5" (media2 pool: offline archive at /tank/offline; no-create branch of /tank/media) — $50.00
- Storage: WD RE4 WD1003FBYZ, 1 TB, 7200 RPM, SATA (salvaged, ~78k power-on hours) — local backup disk — $0.00
- Storage: WD Re WD3000FYYZ, 3 TB, 7200 RPM, SATA (salvaged, ~85k power-on hours; media3 pool, merged into /tank/media) — $0.00
- NIC: Realtek 2.5 GbE (onboard)

## Dell Wyse 5070 Extended — $157.18

- Role: OPNsense router
- Chassis: Dell Wyse 5070 Extended, J5005, 8 GB RAM, 32 GB SSD, PCIe slot — $114.99
- NIC: Intel I350-T2, dual 1 GbE, low-profile — $42.19
- NIC: 1 GbE (onboard)
- MAC: b4:96:91:13:56:06

## Netgear R6400v2 ×2 — $0

- Unit (1): Netgear R6400v2 — $0
- Unit (2): Netgear R6400v2 — $0

## Dell Precision 3460 SFF — $0

- Role: k3s GPU worker (`10.0.30.14`)
- Unit: $0
- CPU: Intel Core i5-13600 (14C/20T, 6P + 8E, up to 5.0 GHz)
- iGPU: Intel UHD Graphics 770 (Quick Sync)
- GPU: NVIDIA T1000 4 GB (Turing TU117, low-profile)
- RAM: 32 GB DDR5-4800 (2× 16 GB)
- Storage: 1 TB NVMe SSD (WD PC SN810, `nvme-PC_SN810_NVMe_WDC_1024GB_230907801780`)
- NIC: Intel I219-LM 1 GbE (onboard) (`enp0s31f6`)
- MAC: c4:5a:b1:e6:ee:91

## Dell Precision 3450 SFF — $0

- Role: k3s GPU worker (`10.0.30.15`)
- Unit: $0
- CPU: Intel Core i5-11600 (6C/12T, up to 4.8 GHz)
- iGPU: Intel UHD Graphics 750
- GPU: NVIDIA T600 4 GB (Turing TU117, low-profile)
- RAM: 32 GB DDR4-3200 (2× 16 GB)
- Storage: 1 TB NVMe SSD (KIOXIA XG7, `nvme-KXG70ZNV1T02_NVMe_KIOXIA_1024GB_42MFC3FQFTC5`)
- NIC: Intel I219-LM 1 GbE (onboard) (`enp0s31f6`)
- MAC: b0:4f:13:11:5d:21

## GeeekPi 8U 10" cabinet — $147.76

- Cabinet: GeeekPi 8U, 10 inch, DeskPi RackMate T1, 7.87" depth — $127.99
- Patch panel: GeeekPi 12-port Cat6, 10 inch 0.5U — $19.77

## Power — $183.55

- UPS: APC Back-UPS XS 1500M (BX1500M), battery backup + surge protection; USB-monitored by `nas-01` via NUT ([runbook](docs/runbooks/ups.md)) — $158.24
- Power strip: 8-outlet heavy-duty metal, wall-mount, 6 ft cord, 1825W/125V/15A, black — $25.31

## Other — $194.56

- Switch: TP-Link TL-SG108E, 8-port gigabit — $26.38
- MAC (TL-SG108E): bc:07:1d:2e:79:82
- Switch: TP-Link TL-SG105, 5-port gigabit, unmanaged — $13.00
- Switch: TP-Link TL-SG105E, 5-port gigabit, Easy Smart managed — $18.00
- HDD: 1 TB (unused) — $40.00
- Cables: Monoprice SlimRun Cat6A, 0.5 ft, white, 5-pack — $9.66
- Cables: Cable Matters Cat6A shielded, 1 ft, white, 5-pack — $9.99
- Cables: Cable Matters Cat6A shielded, 3 ft, white, 5-pack — $13.99
- Cables: Cat8 flat, 25 ft, white — $7.19
- Fans: ARCTIC P12 Slim PWM PST, 120 mm, 3-pack — $25.48
- Fan controller: 12V PC fan speed controller, 3–12V DC 36W, 4-way splitter — $14.99
- PSU: DC 12V 2A wall adapter, 5.5 mm barrel — $6.97
- Adapter: USB 3.0 to SATA, 2.5"/3.5" HDD/SSD — $8.91

**Total: $1,956.40**

## ASRock B660M Pro RS desktop

- Role: `homelab-06`, remote until it moves to the rack
- CPU: Intel Core i7-12700 (12C/20T, UHD 770)
- RAM: 32 GB DDR4 (2× 16 GB G.Skill F4-3200C16-16GVR, running at 2667 MT/s)
- Storage: 500 GB Samsung 980 PRO NVMe
- NIC: 1 GbE (I219-V), no Wi-Fi
- MAC: a8:a1:59:ab:43:db

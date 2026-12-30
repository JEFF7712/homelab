# Personal GPU job alerts on mobile

The optional [forwarder](../../scripts/gpu_node/notify.py) runs from a trusted repository checkout on a personal Linux machine. Every 30 seconds it checks your existing GPU pool login. It sends a count of new or changed jobs by state, for example `2 running, 1 done`. Notifications omit job IDs, commands, reasons, names and logs. The initial poll establishes a baseline silently. Changes between polls can be missed and restarts discard the baseline.

1. Sign in with `gpu-pool login` as the local user who will run the forwarder. Verify the expected account on gpu.rupan.dev. Use the same account throughout. The script honors the CLI's environment overrides and refuses other pool URLs.
2. Use a private topic on `https://ntfy.rupan.dev` with a dedicated token limited to publishing on that topic. Have the service owner provision access first. Choose a topic beginning with `gpu-pool-` followed by 8 to 54 lowercase letters, numbers, underscores or hyphens. Subscribe in the ntfy mobile app using a separate account with read access. Keep its connection active. The forwarder requests no message cache and disables Firebase forwarding. Offline phones can miss notifications.
3. In your CLI config directory (normally `~/.config/gpu-pool`), create `notify.json` with mode `0600` using a private editor. Replace the examples below. Keep the token out of shell history, source control and service arguments.

```json
{"owner":"sam","topic":"gpu-pool-replace123","ntfy_token":"replace_me"}
```

Run `python3 scripts/gpu_node/notify.py` with Python 3.10+ from the repository. Stop with Ctrl+C. For a user service, save the following as `~/.config/systemd/user/gpu-pool-notify.service` after adjusting the absolute paths.

```ini
[Unit]
Description=Personal GPU pool mobile notifications

[Service]
ExecStart=/usr/bin/python3 /home/sam/homelab/scripts/gpu_node/notify.py
Restart=on-failure
RestartSec=60
NoNewPrivileges=yes

[Install]
WantedBy=default.target
```

Run `systemctl --user daemon-reload` then `systemctl --user enable --now gpu-pool-notify.service`. Check `journalctl --user -u gpu-pool-notify` for errors. To opt out, run `systemctl --user disable --now gpu-pool-notify.service` and revoke the publisher token. No helper installation or pool registration is needed.

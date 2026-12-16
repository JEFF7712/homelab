"""Read NUT telemetry and log the proposed rack shutdown sequence."""

import subprocess
import sys
import time
from dataclasses import dataclass

# Brief outages ride through on battery; the UPS holds the rack for about an hour.
OUTAGE_GRACE_SECONDS = 600
LOW_RUNTIME_SECONDS = 300
POLL_SECONDS = 5

SHUTDOWN_PLAN = (
    "Would gracefully stop k3s storage clients on homelab-01, homelab-02, and homelab-03,"
    " then shut down those hosts after confirming workloads have stopped.",
    "Would stop backup services on adguard-netbird-01, then shut down that host.",
    "Would stop NFS and shut down nas-01 after its storage clients have stopped.",
    "Would cycle the UPS output only after verifying safe shutdown and AC-restore behavior.",
)


@dataclass(frozen=True)
class Sample:
    flags: frozenset[str]
    runtime_seconds: int | None

    @classmethod
    def parse(cls, output: str) -> "Sample | None":
        values = dict(
            line.split(": ", 1) for line in output.splitlines() if ": " in line
        )
        flags = frozenset(values.get("ups.status", "").split())
        if len(flags & {"OL", "OB"}) != 1:
            return None
        try:
            runtime = int(values.get("battery.runtime", ""))
        except ValueError:
            runtime = -1
        return cls(flags, runtime if runtime >= 0 else None)


@dataclass
class ShutdownDryRun:
    on_battery_since: float | None = None
    planned: bool = False
    telemetry_available: bool | None = None

    def observe(self, sample: Sample | None, now: float) -> list[str]:
        events = []
        if sample is None:
            if self.telemetry_available is not False:
                events.append(
                    "UPS telemetry unavailable. A pending grace timer will restart with valid telemetry."
                )
            self.telemetry_available = False
            if not self.planned:
                self.on_battery_since = None
            return events

        if self.telemetry_available is not True:
            events.append(
                f"UPS telemetry available ({' '.join(sorted(sample.flags))})."
            )
        self.telemetry_available = True

        if "OL" in sample.flags:
            if self.planned:
                events.append(
                    "Utility power restored after the dry-run decision. Clearing the outage."
                )
            elif self.on_battery_since is not None:
                events.append(
                    "Utility power restored during the grace period. Cancelling the pending shutdown."
                )
            self.on_battery_since = None
            self.planned = False
            return events

        if self.planned:
            return events
        if self.on_battery_since is None:
            self.on_battery_since = now
            events.append(
                f"On battery. Starting the {OUTAGE_GRACE_SECONDS}-second grace period."
            )

        if "LB" in sample.flags:
            reason = "UPS reports low battery"
        elif (
            sample.runtime_seconds is not None
            and sample.runtime_seconds < LOW_RUNTIME_SECONDS
        ):
            reason = (
                f"UPS estimates {sample.runtime_seconds} seconds of remaining runtime"
            )
        elif now - self.on_battery_since >= OUTAGE_GRACE_SECONDS:
            reason = "utility power has been off for the full grace period"
        else:
            return events

        self.planned = True
        events.append(f"Would start coordinated shutdown because {reason}.")
        events.extend(SHUTDOWN_PLAN)
        return events


def main(upsc: str, ups: str) -> None:
    observer = ShutdownDryRun()
    while True:
        try:
            result = subprocess.run(
                [upsc, ups],
                capture_output=True,
                text=True,
                check=True,
                timeout=3,
            )
            sample = Sample.parse(result.stdout)
        except (OSError, subprocess.SubprocessError):
            sample = None

        for event in observer.observe(sample, time.monotonic()):
            print(event, flush=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main(*sys.argv[1:])

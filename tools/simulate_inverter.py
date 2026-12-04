#!/usr/bin/env python3
"""Run a synthetic Kaco SP4600 on a PTY for local end-to-end testing.

Example:
    python tools/simulate_inverter.py --link /tmp/pvm-sim-tty
    PVM_CONFIG=deploy/config.sim.toml uvicorn --app-dir server pvm.api:app --port 8099
"""

from __future__ import annotations

import argparse
import os
import pty
import select
import signal
import sys
import time
import tty
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from pvm.protocol import DETAILS_CMD, TOTALS_CMD  # noqa: E402
from pvm.simulator import (  # noqa: E402
    SimulatedInverter,
    details_frame,
    totals_frame,
)


def _parse_hour(value: str) -> float:
    try:
        hours, minutes = value.split(":")
        hour = int(hours) + int(minutes) / 60.0
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError(f"invalid time {value!r}, expected HH:MM") from None
    if not 0 <= hour < 24:
        raise argparse.ArgumentTypeError(f"invalid time {value!r}, expected HH:MM")
    return hour


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--link", default="/tmp/pvm-sim-tty", help="symlink to the PTY (default: %(default)s)")
    parser.add_argument("--start-time", type=_parse_hour, default=13.0, help="simulated start time HH:MM (default: 13:00)")
    parser.add_argument("--speed", type=float, default=60.0, help="simulated seconds per real second (default: 60; 0 freezes)")
    args = parser.parse_args()

    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    device = os.ttyname(slave)

    if args.link:
        try:
            os.unlink(args.link)
        except FileNotFoundError:
            pass
        os.symlink(device, args.link)

    print(f"INVERTER_SIM_DEVICE={device}")
    if args.link:
        print(f"INVERTER_SIM_LINK={args.link}")
    print("Press Ctrl-C to stop.", flush=True)

    inverter = SimulatedInverter(hour=args.start_time, speed=args.speed)
    buffer = b""

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        while True:
            ready, _, _ = select.select([master], [], [], 0.5)
            inverter.tick()
            if not ready:
                continue
            try:
                data = os.read(master, 4096)
            except OSError:
                data = b""
            buffer += data
            while True:
                found = [
                    (buffer.find(command), command, frame)
                    for command, frame in (
                        (DETAILS_CMD, details_frame(inverter.details())),
                        (TOTALS_CMD, totals_frame(inverter.totals())),
                    )
                    if command in buffer
                ]
                if not found:
                    break
                index, command, frame = min(found, key=lambda item: item[0])
                buffer = buffer[index + len(command):]
                try:
                    os.write(master, frame)
                except OSError as exc:
                    print(f"write failed: {exc}", file=sys.stderr, flush=True)
                    buffer = b""
    except KeyboardInterrupt:
        pass
    finally:
        if args.link:
            try:
                os.unlink(args.link)
            except FileNotFoundError:
                pass
        os.close(master)
        os.close(slave)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

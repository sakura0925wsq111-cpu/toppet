"""Measure physical button-to-render latency, including with the monitor closed.

Requires the input-fix firmware and real GPIO18 presses. Does not synthesize
button events, change configuration, invoke AI services, or write device flash.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import time

import serial


def open_port(port: str) -> serial.Serial:
    connection = serial.Serial(port=None, baudrate=921600, timeout=0.05)
    connection.dtr = False
    connection.rts = False
    connection.port = port
    connection.open()
    return connection


def read_for(connection: serial.Serial, seconds: float) -> str:
    end = time.monotonic() + seconds
    data = bytearray()
    while time.monotonic() < end:
        data.extend(connection.read(connection.in_waiting or 1))
    return data.decode("utf-8", "replace")


def diagnostics(connection: serial.Serial) -> tuple[dict, list[dict], str]:
    # Drain stale logs before requesting a snapshot from the RAM counters.
    read_for(connection, 0.3)
    for _ in range(3):
        connection.write(b"DIAG\n")
        connection.flush()
        raw = read_for(connection, 1.0)
        values: dict = {}
        samples = []
        for line in raw.splitlines():
            fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
            parsed = {k: int(v) if v.isdigit() else v for k, v in fields.items()}
            if "[DIAG]" in line:
                values.update(parsed)
            if "[EDGE]" in line:
                samples.append(parsed)
        if "presses" in values and "uplink_queue" in values and "[DIAG] END" in raw:
            return values, samples, raw
    raise RuntimeError("No complete DIAG snapshot; verify firmware/port")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM5")
    parser.add_argument("--mode", choices=("monitored", "closed"), required=True)
    parser.add_argument("--seconds", type=float, default=45)
    parser.add_argument("--minimum-rounds", type=int, default=3)
    parser.add_argument("--max-ms", type=int, default=200)
    parser.add_argument("--stress-logs", action="store_true",
                        help="Fill the diagnostic TX buffers before closing the reader")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 55:
        parser.error("--seconds must be between 5 and 55")

    connection = open_port(args.port)
    try:
        before, _, before_raw = diagnostics(connection)
        if before.get("build") != "input-fix-20261024a":
            raise RuntimeError("Unexpected device firmware identity")
        print(f"READY mode={args.mode} seconds={args.seconds:g}; press/release GPIO18 at least {args.minimum_rounds} times", flush=True)
        if args.mode == "closed":
            if args.stress_logs:
                # A read-only snapshot burst produces output faster than the
                # deliberately non-reading host consumes it. No fake inputs.
                connection.write(b"DIAG\n" * 32)
                connection.flush()
                time.sleep(0.25)
            connection.close()
            print("SERIAL_CLOSED: no host serial reader during this window", flush=True)
            time.sleep(args.seconds)
            connection = open_port(args.port)
            observed = ""
        else:
            observed = read_for(connection, args.seconds)
        after, samples, after_raw = diagnostics(connection)
    finally:
        connection.close()

    delta = {k: after[k] - before[k] for k in
             ("presses", "releases", "rendered_p", "rendered_r", "offline_frames", "uplink_aborts", "log_drops")}
    first_id = before["presses"] + before["releases"]
    new_samples = [sample for sample in samples if sample["id"] > first_id]
    errors = []
    if delta["presses"] < args.minimum_rounds or delta["releases"] < args.minimum_rounds:
        errors.append("Not enough physical press/release rounds")
    if delta["presses"] != delta["rendered_p"] or delta["releases"] != delta["rendered_r"]:
        errors.append("Some physical edges did not complete rendering")
    if len(new_samples) != delta["presses"] + delta["releases"]:
        errors.append("RAM sample history incomplete")
    for sample in new_samples:
        sample["edge_to_ui_ms"] = (sample["ui_ms"] - sample["edge_ms"]) & 0xFFFFFFFF
        sample["input_to_ui_ms"] = (sample["ui_ms"] - sample["input_ms"]) & 0xFFFFFFFF
        if not sample["rendered"] or sample["edge_to_ui_ms"] > args.max_ms:
            errors.append(f"Edge {sample['id']} exceeded render latency limit")
    if not after["host"] and after["uplink_queue"]:
        errors.append("Offline uplink queue did not remain empty")
    if args.mode == "closed" and args.stress_logs and delta["log_drops"] <= 0:
        errors.append("Requested log pressure was not observed")
    result = {
        "mode": args.mode, "seconds": args.seconds, "before": before, "after": after,
        "delta": delta, "samples": new_samples, "max_allowed_ms": args.max_ms,
        "errors": errors, "passed": not errors,
        "measurement": "first sampled physical edge to completed local expression and bubble draw; includes debounce",
        "physical_contact_time_and_panel_scanout": "not measured",
        "serial_reader_closed": args.mode == "closed",
        "log_backpressure_stressed": args.mode == "closed" and args.stress_logs,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    args.output.with_suffix(".log").write_text(before_raw + observed + after_raw, encoding="utf-8")
    print(json.dumps({"passed": result["passed"], "delta": delta,
                      "max_edge_to_ui_ms": max((s["edge_to_ui_ms"] for s in new_samples), default=None),
                      "errors": errors}, ensure_ascii=False), flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Evaluate one add_sub rewrite against the RTL-OPT baseline."""

import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True

from reproduce import (HERE, LIBRARY, PROJECT, STA, UPSTREAM, command, compare_traces,
                       ports, provenance, simulation, synthesize, verify, write_json)
from summarize import local_sta, synth_stats

BASELINE = "add_sub"
TIMING_LIMIT_NS = "0.6"


def measure(folder, name):
    status = synthesize(folder, name)
    if status != "ok":
        raise ValueError(f"{name}: expected standard ABC mapping, found {status}")
    stats = synth_stats((folder / f"{name}.yosys.rpt").read_text())
    env = dict(os.environ, RTL_OPT_DESIGN=name, RTL_OPT_REPORT=name,
               RTL_OPT_NETLIST=f"{name}.yosys.v", RTL_OPT_TIMING_LIMIT_NS=TIMING_LIMIT_NS,
               RTL_OPT_USE_VCD="0")
    status = command(folder, f"{name}.sta", [STA, "-no_init", "-exit", str(HERE / "analyze.tcl")],
                     timeout=90, env=env)
    timing = local_sta(folder, name, status, simulation_status=None)
    if status != "ok" or any(value is None for value in
                             (stats.get("area"), timing["slack"], timing["delay"])):
        raise ValueError(f"{name}: area or timing report unavailable")
    return {
        "area_um2": str(stats["area"]),
        "delay_ps": str(timing["delay"]),
        "slack_ps": str(timing["slack"]),
    }


def evaluate(folder, candidate):
    reference_ports = ports(folder, BASELINE)
    if ports(folder, candidate) != reference_ports:
        return {"qualified": False, "status": "different interfaces"}

    base_sim = simulation(folder, BASELINE, reference_ports, None, "rtl", "ordered")
    trial_sim = simulation(folder, candidate, reference_ports, None, "rtl", "ordered")
    result = {"qualified": False, "simulation": compare_traces(folder, base_sim, trial_sim)}
    if result["simulation"]["status"] not in ("match", "different"):
        return {**result, "status": "simulation unavailable or inconclusive"}

    formal = verify(folder, BASELINE, candidate, reference_ports, None, "rtl")
    result["formal"] = formal
    if formal != "proved" or result["simulation"]["status"] != "match":
        return {**result, "status": "functional gate failed"}

    baseline, trial = [measure(folder, name) for name in (BASELINE, candidate)]
    base_area, trial_area = [Decimal(item["area_um2"]) for item in (baseline, trial)]
    area_gain = (base_area - trial_area) / base_area * 100
    timing_pass = Decimal(trial["slack_ps"]) >= 0
    qualified = timing_pass and area_gain > 0
    return {**result, "qualified": qualified, "status": "measured", "baseline": baseline,
            "candidate": trial, "timing_pass": timing_pass,
            "area_reduction_pct": str(round(area_gain, 3))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--top", choices=("add_sub_candidate", "add_sub_ref"),
                        default="add_sub_candidate")
    parser.add_argument("--output", type=Path, default=PROJECT / "build/rtl-opt-add-sub")
    args = parser.parse_args()
    if not args.source.is_file():
        parser.error(f"candidate source does not exist: {args.source}")

    args.output.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="run.", dir=args.output.resolve()))
    print(f"Reports: {folder}", flush=True)
    shutil.copyfile(LIBRARY, folder / "nangate45.lib")
    original = UPSTREAM / "benchmark" / BASELINE / f"{BASELINE}.v"
    for name, source in ((BASELINE, original), (args.top, args.source)):
        for kind in ("source", "rtl"):
            shutil.copyfile(source, folder / f"{name}.{kind}.sv")

    write_json(folder / "provenance.json", {**provenance(), "timing_limit_ns": TIMING_LIMIT_NS})
    try:
        result = evaluate(folder, args.top)
    except ValueError as error:
        result = {"qualified": False, "status": "evaluation error", "detail": str(error)}
    write_json(folder / "result.json", result)
    print(json.dumps(result, indent=2))
    return 2 if result["status"] == "evaluation error" else 0


if __name__ == "__main__":
    raise SystemExit(main())

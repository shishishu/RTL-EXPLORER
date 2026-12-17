#!/usr/bin/env python3
"""Screen RTL-OPT LLM candidates for an out-of-sample check of frozen strategies.

Run after reproduce.py. All 160 candidate records stay in manifest.json. Eligible
RTL files are copied verbatim to <name>/<name>.rtl.sv. The split holds out
implementations, not design tasks. No PPA direction is used in the filter.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from reproduce import (PROJECT, UPSTREAM, RESETS, compare_traces, ports, simulation,
                       verify, write_json)
from summarize import NUMBER, functional_result, read, value, values


LLM = UPSTREAM / "Results/LLM_Test_result"
ARCHIVE = LLM / "LLM_results"


def formality(case, model, name):
    folder = ARCHIVE / f"fm_result_{model}" / f"{case}_rpt"
    if not folder.is_dir():
        return "missing"
    diagnosis = read(folder / "points.rpt")
    if "FM-005" in diagnosis:
        return "incomplete"
    passed = read(folder / "passing_points.rpt")
    failed = read(folder / "failing_points.rpt")
    # At least one GPT directory contains a DS report.
    if (set(re.findall(r"i:/WORK/(\w+)", passed + failed)) != {name}
            or set(re.findall(r"r:/WORK/(\w+)", passed + failed)) != {f"{case}_ref"}):
        return "wrong design"
    if "i:/WORK/" in failed:
        return "failed"
    if "FM-006" in diagnosis and re.search(r"[1-9]\d* Passing compare point", passed):
        return "passed"
    return "inconclusive"


def dc_archive(name):
    folder = ARCHIVE / "dc_results" / name
    netlist = folder / "results" / f"{name}.mapped.v"
    area, qor, power, timing = (
        read(folder / "report" / f"{report}.rpt")
        for report in ("area", "qor", "power", "timing")
    )
    if not qor:
        return "missing", None
    if "UID-4" in qor:
        return "undefined design", None
    if (not all(re.search(rf"^Design\s*:\s*{name}\s", r, re.M)
                for r in (area, qor, power, timing))
            or not re.search(rf"\bmodule\s+{name}\s*\(", read(netlist))
            or "Total cell area:" not in area or "slack" not in timing):
        return "missing or mismatched reports", None
    # Use the same QoR fields and units as summarize.dc_report().
    cells = value(r"Leaf Cell Count:\s+(\d+)", qor)
    area = value(rf"^\s*Cell Area:\s+({NUMBER})", qor)
    delays = values(rf"Critical Path Length:\s+({NUMBER})", qor)
    slack = values(rf"Critical Path Slack:\s+({NUMBER})", qor)
    power = values(rf"^Total\s+.*?\s+({NUMBER})\s+uW\s*$", power)
    if not all((cells, area, delays, slack, power)):
        return "missing PPA", None
    return "ok", dict(cells=int(cells), area=float(area), delay=float(max(delays) * 1000),
                      slack=float(min(slack) * 1000), power=float(power[-1]))


def validate(folder, suite, source, row):
    case, name = row["case"], row["name"]
    reset = RESETS.get(case)
    for suffix in ("source.sv", "rtl.sv"):
        (folder / f"{case}.{suffix}").symlink_to(suite / case / f"{case}.{suffix}")
        (folder / f"{name}.{suffix}").symlink_to(source)
    interface = ports(folder, case)
    try:
        if ports(folder, name) != interface:
            row["simulation"] = "different interfaces"
            return
    except (KeyError, ValueError):
        row["simulation"] = "elaboration failed"
        return
    baseline, candidate = (simulation(folder, top, interface, reset, "rtl", "ordered")
                           for top in (case, name))
    trace = compare_traces(folder, baseline, candidate)
    row.update(simulation=trace["status"], trace=trace,
               sat=verify(folder, case, name, interface, reset, "rtl"))
    if candidate["status"] != "ok":
        compile_log = read(folder / f"{name}.rtl.ordered.compile.log")
        row["simulation_error"] = next((line for line in compile_log.splitlines()
                                        if "error:" in line), candidate["status"])
        return
    # Independently confirm that the archived DC netlist follows the candidate
    # for the very same inputs, without using DC to re-synthesize it.
    (folder / "cells.v").symlink_to(suite / case / "cells.v")
    archived = ARCHIVE / "dc_results" / name / "results" / f"{name}.mapped.v"
    (folder / f"{name}.dc.v").symlink_to(archived)
    gates = simulation(folder, name, interface, reset, "dc", "ordered")
    row["dc_simulation"] = compare_traces(folder, candidate, gates)["status"]
    row["eligible"] = (row["simulation"] == row["dc_simulation"] == "match"
                       and row["sat"] in ("proved", "bounded-pass (8 steps)"))


def screen(case, model, pair_pass, suite, output):
    name = f"{case}_{model}"
    source, = (p for p in (LLM / "Code" / name).iterdir() if p.suffix in (".v", ".sv"))
    fm = formality(case, model, name)
    status, dc = dc_archive(name)
    row = dict(case=case, name=name, model=model.upper(), fm=fm, dc=dc, dc_status=status,
               local_pair_pass=pair_pass, eligible=False, simulation=None, sat=None,
               dc_simulation=None, sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    if fm == "passed" and dc and pair_pass:
        with tempfile.TemporaryDirectory(prefix="llm-check-") as tmp:
            validate(Path(tmp), suite, source, row)
        if row["eligible"]:
            (output / name).mkdir(exist_ok=True)
            shutil.copyfile(source, output / name / f"{name}.rtl.sv")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT / "build/rtl-opt-calibration/llm-prep")
    parser.add_argument("--suite", type=Path, default=PROJECT / "build/rtl-opt-suite")
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    suite, output = args.suite.resolve(), args.output.resolve()
    output.mkdir(exist_ok=True, parents=True)
    upstream = subprocess.check_output(["git", "-C", UPSTREAM, "rev-parse", "HEAD"],
                                       text=True).strip()
    if upstream != json.loads((suite / "provenance.json").read_text())["upstream"]:
        raise ValueError("Rerun the baseline suite on the same RTL-OPT commit")
    cases = sorted(p.name for p in (UPSTREAM / "benchmark").iterdir()
                   if p.is_dir() and not p.name.endswith("_ref"))
    with ThreadPoolExecutor(args.jobs) as pool:
        jobs = []
        for case in cases:
            evaluation = json.loads((suite / case / "evaluation.json").read_text())
            _, passed = functional_result(evaluation, case)
            for model in ("ds", "dsr", "gpt", "mini"):
                jobs.append(pool.submit(screen, case, model, passed, suite, output))
        rows = [job.result() for job in jobs]
    write_json(output / "manifest.json", rows)
    for key in ("fm", "dc_status", "simulation", "sat", "dc_simulation", "eligible"):
        print(key, dict(Counter(row[key] for row in rows)))
    print("Eligible designs", len({row["case"] for row in rows if row["eligible"]}))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Run the RTL-OPT benchmark sequentially and preserve commands and raw reports."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
UPSTREAM = Path(os.environ.get("RTL_OPT_DIR", PROJECT.parent / "RTL-OPT")).resolve()
YOSYS = os.environ.get("YOSYS", "yowasp-yosys")
STA = os.environ.get("STA", "sta")
LIBRARY = UPSTREAM / "Results/RTL-OPT_Yosys/nangate45.lib"
LIBERTY_MODELS = "read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch nangate45.lib"


def write_json(path, data):
    pending = path.with_suffix(f".{os.getpid()}.tmp")
    pending.write_text(json.dumps(data, indent=2) + "\n")
    pending.replace(path)


def command(folder, label, args, timeout, env=None):
    with (folder / f"{label}.log").open("w") as log:
        log.write(f"$ {shlex.join(args)}\n")
        log.flush()
        try:
            result = subprocess.run(args, cwd=folder, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=timeout, env=env)
            return "ok" if result.returncode == 0 else f"error ({result.returncode})"
        except subprocess.TimeoutExpired:
            log.write(f"\nTime limit of {timeout} s reached\n")
            return "timeout"


def yosys(folder, label, script, timeout=180, tool=YOSYS):
    path = folder / f"{label}.ys"
    path.write_text(script + "\n")
    return command(folder, label, [tool, "-Q", "-T", "-s", path.name], timeout)


def prepare(folder, case):
    for name in (case, f"{case}_ref"):
        source, = sorted(path for path in (UPSTREAM / "benchmark" / name).iterdir()
                         if path.suffix in (".v", ".sv"))
        shutil.copyfile(source, folder / f"{name}.source.sv")
        target = folder / f"{name}.rtl.sv"
        rtl = source.read_text()
        if case == "mux_encode":
            # Preserve data[i] as bit slice [8*i +: 8] for the packed gate-level port.
            rtl, count = re.subn(r"(\binput\s+(?:wire\s+)?)(?:\[7:0\]\s+data\s*\[0:7\])",
                                 r"\g<1>[63:0] data", rtl)
            if count != 1:
                raise ValueError(f"Unexpected array interface in {source}")
            rtl = re.sub(r"\bdata\[(\d+)\]", r"data[8*\1 +: 8]", rtl)
            rtl = re.sub(r"\bdata\[sel\]", "data[8*sel +: 8]", rtl)
        target.write_text(rtl)
        archived = UPSTREAM / "Results/RTL-OPT_DC" / name / "results" / f"{name}.mapped.v"
        shutil.copyfile(archived, folder / f"{name}.dc.v")
    shutil.copyfile(LIBRARY, folder / "nangate45.lib")


def synthesize(folder, name):
    steps = f"""
read -sv {name}.rtl.sv
hierarchy -check -top {name}
proc; fsm; opt; memory; opt
techmap; opt
dfflibmap -liberty nangate45.lib
abc -liberty nangate45.lib
tee -o {name}.yosys.rpt stat -top {name} -liberty nangate45.lib
clean
write_verilog -noattr {name}.yosys.v
"""
    status = yosys(folder, f"{name}.synth", steps, timeout=300)
    if status != "timeout":
        return status
    fast_steps = steps.replace("abc -liberty", "abc -fast -liberty")
    retry = yosys(folder, f"{name}.fast", fast_steps, timeout=90)
    return "ok (ABC -fast)" if retry == "ok" else f"timeout; ABC -fast {retry}"


def ports(folder, name):
    status = yosys(folder, f"{name}.ports", f"""
read_verilog -sv {name}.rtl.sv
hierarchy -check -top {name}
proc
write_json {name}.ports.json
""", tool="yosys")
    if status != "ok":
        raise ValueError(f"Could not elaborate interface of {name}: {status}")
    module = json.loads((folder / f"{name}.ports.json").read_text())["modules"][name]
    return {port: (data["direction"], len(data["bits"]))
            for port, data in module["ports"].items()}


def netlist_path(folder, name, kind):
    archived = folder / f"{name}.{kind}.v"
    if kind != "dc" or name != "mux_dead_ref":
        return archived.name
    # The missing adder model connects exclusively to its two RTL input ports.
    rtl = (folder / f"{name}.source.sv").read_text()
    if not re.search(r"module adder\s*\(\s*input[^;]*\ba\b[^;]*\bb\b", rtl):
        raise ValueError("The archived mux_dead_ref adder interface changed")
    reduced, count = re.subn(r"^\s*adder add_module\s*\(\s*\.a\(a\),\s*\.b\(b\)\s*\);",
                             "", archived.read_text(), flags=re.M)
    if count != 1:
        raise ValueError("The archived mux_dead_ref adder instance changed")
    analyzable = folder / f"{name}.dc-analyzable.v"
    analyzable.write_text(reduced)
    return analyzable.name


def recount(folder, name):
    return yosys(folder, f"{name}.dc-stat", f"""
read_liberty -lib nangate45.lib
read_verilog {netlist_path(folder, name, "dc")}
hierarchy -check -top {name}
flatten
tee -o {name}.dc.rpt stat -top {name} -liberty nangate45.lib
""", tool="yosys")


def verify(folder, name, implementation, interface, reset, kind, nonzero=None):
    reference_source = f"read_verilog -sv {name}.rtl.sv"
    if kind == "rtl":
        candidate_source = f"read_verilog -sv {implementation}.rtl.sv"
        candidate_top = implementation
    else:
        candidate_source = f"{LIBERTY_MODELS}\nread_verilog {netlist_path(folder, name, kind)}"
        candidate_top = name
        if kind == "dc" and name in ("mux_encode", "mux_encode_ref"):
            # DC packs array element zero in bits 63:56.
            packed = reverse_data_bytes("data")
            wrapper = folder / f"{name}.dc-interface.v"
            wrapper.write_text(f"""
module {name}(input [2:0] sel, input [63:0] data, output [7:0] out);
    archived impl (.sel(sel), .data({packed}), .out(out));
endmodule
""")
            candidate_source += f"\nrename {name} archived\nread_verilog {wrapper.name}"
    sequence = ""
    if "clk" in interface:
        warmup = reset[2] if reset and len(reset) > 2 else 1
        sequence = f"-seq 8 -prove-skip {warmup}"
        if reset:
            signal, active = reset[:2]
            for step in range(1, warmup + 1):
                sequence += f" -set-at {step} in_{signal} {active}"
    label = f"{name}.{kind}-equivalence"
    miter = "miter -equiv -flatten -make_assert reference candidate miter"
    if nonzero:
        label += ".nonzero"
        inputs = {port: width for port, (direction, width) in interface.items()
                  if direction == "input"}
        declarations = ", ".join(f"input [{width - 1}:0] in_{port}" for port, width in inputs.items())
        connections = ", ".join(f".in_{port}(in_{port})" for port in inputs)
        wrapper = folder / f"{label}.sv"
        wrapper.write_text(f"""
module miter({declarations});
    wire trigger;
    miter_core impl ({connections}, .trigger(trigger));
    always @* begin
        assume (in_{nonzero} != 0);
        assert (!trigger);
    end
endmodule
""")
        miter = (f"miter -equiv -flatten reference candidate miter_core\n"
                 f"read_verilog -formal {wrapper.name}")
        sequence += " -set-assumes"
    status = yosys(folder, label, f"""
{reference_source}
hierarchy -check -top {name}
proc
memory_map
flatten
design -stash reference
{candidate_source}
hierarchy -check -top {candidate_top}
proc
memory_map
flatten
design -stash candidate
design -copy-from reference -as reference {name}
design -copy-from candidate -as candidate {candidate_top}
{miter}
hierarchy -check -top miter
proc
flatten
async2sync
opt -full
check -assert
sat -timeout 18 -set-def-inputs {sequence} -prove-asserts -show-inputs -show-outputs -dump_vcd {label}.cex.vcd miter
""", timeout=26, tool="yosys")
    log = (folder / f"{label}.log").read_text()
    if "no model found: SUCCESS" in log:
        return "bounded-pass (8 steps)" if "clk" in interface else "proved"
    if "model found: FAIL" in log:
        return "counterexample"
    if re.search(r"timeout|Time limit", log, re.IGNORECASE):
        return "timeout"
    return status if status != "ok" else "inconclusive"


RESETS = {
    "fsm": ("rst_n", 0), "fsm_encode": ("rst_n", 0), "gray": ("rst_n", 0),
    "mac": ("reset", 1, 4), "register": ("reset", 1), "ticket_machine": ("clear", 1),
}


def stimuli(interface, reset, workload):
    inputs = [(name, width) for name, (direction, width) in sorted(interface.items())
              if direction == "input" and name != "clk"]
    bits = sum(width for _, width in inputs)
    mask = (1 << bits) - 1
    reset_offset = next((sum(width for _, width in inputs[index + 1:])
                         for index, (name, _) in enumerate(inputs)
                         if reset and name == reset[0]), None)
    if workload == "transitions":
        # Use the same closed de Bruijn sequence as the comparator pilot.
        values = []
        for first in range(1 << bits):
            values.append(first)
            for second in range(first + 1, 1 << bits):
                values.extend((first, second))
        values.append(0)
        assert len(set(zip(values, values[1:]))) == 1 << (2 * bits)
        return inputs, values
    if "clk" not in interface and bits <= 8:
        return inputs, list(range(1 << bits))

    rng = random.Random(42)
    values = [0, mask] + [1 << bit for bit in range(bits)]
    values.extend(mask ^ (1 << bit) for bit in range(bits))
    values.extend(rng.getrandbits(bits) for _ in range(128))
    if reset_offset is not None:
        active = reset[1]
        bit = 1 << reset_offset
        values = [(value & ~bit) | ((1 - active) * bit) for value in values]
        cycles = reset[2] if len(reset) > 2 else 1
        values[:0] = [active * bit] * cycles
    return inputs, values


def reverse_data_bytes(signal):
    slices = (f"{signal}[{8 * index} +: 8]" for index in range(8))
    return "{" + ", ".join(slices) + "}"


def simulation(folder, name, interface, reset, kind, workload):
    inputs, vectors = stimuli(interface, reset, workload)
    outputs = [(port, width) for port, (direction, width) in sorted(interface.items())
               if direction == "output"]
    prefix = f"{name}.{kind}.{workload}"
    source = f"{name}.source.sv" if kind == "rtl" else netlist_path(folder, name, kind)
    array_port = kind == "rtl" and name in ("mux_encode", "mux_encode_ref")
    sequential = "clk" in interface
    declarations = [f"reg [{width - 1}:0] sig_{port};" for port, width in inputs]
    declarations += [f"wire [{width - 1}:0] sig_{port};" for port, width in outputs]
    if sequential:
        declarations.append("reg sig_clk = 0;")
    if array_port:
        declarations += ["wire [7:0] unpacked_data [0:7];",
                         "for (genvar i=0; i<8; i=i+1) assign unpacked_data[i] = sig_data[8*i +: 8];"]
    signals = {port: f"sig_{port}" for port in interface}
    if array_port:
        signals["data"] = "unpacked_data"
    if kind == "dc" and name in ("mux_encode", "mux_encode_ref"):
        signals["data"] = reverse_data_bytes("sig_data")
    connections = ", ".join(f".{port}({signal})" for port, signal in signals.items())
    bit_count = sum(width for _, width in inputs)
    assignment = ", ".join(f"sig_{port}" for port, _ in inputs)
    observed = ", ".join(f"sig_{port}" for port, _ in outputs)
    vector_file = f"{prefix}.vectors.hex"
    (folder / vector_file).write_text("".join(f"{value:x}\n" for value in vectors))
    lines = ["`timescale 1ns/1ps", "module tb;", *declarations,
             f"{name} dut ({connections});",
             f"reg [{bit_count - 1}:0] vectors [0:{len(vectors) - 1}];",
             "initial begin", f'$readmemh("{vector_file}", vectors);']
    if kind != "rtl":
        lines += [f'$dumpfile("{prefix}.vcd");', "$dumpvars(0, dut);"]
    lines += [f"for (integer i=0; i<{len(vectors)}; i=i+1) begin",
              f"{{{assignment}}} = vectors[i];"]
    if sequential:
        lines += ["#1; sig_clk = 1;", "#0.5;"]
    else:
        lines += ["#1;"]
    lines += [f'$display("TRACE %0d %b", i, {{{observed}}});']
    if sequential:
        lines += ["#0.5; sig_clk = 0;"]
    lines += ["end", "$finish;", "end", "endmodule"]
    (folder / f"{prefix}.tb.sv").write_text("\n".join(lines) + "\n")
    files = [source, f"{prefix}.tb.sv"]
    if kind != "rtl":
        files.insert(0, "cells.v")
    status = command(folder, f"{prefix}.compile",
                     ["iverilog", "-g2012", "-s", "tb", "-o", f"{prefix}.sim", *files], 90)
    if status == "ok":
        vvp_limit = 240 if name == "divider_32bit" else 90
        status = command(folder, f"{prefix}.sim", ["vvp", f"{prefix}.sim"], vvp_limit)
    return {"status": status, "vectors": len(vectors), "trace": f"{prefix}.sim.log"}


def compare_traces(folder, left, right):
    if left["status"] != "ok" or right["status"] != "ok":
        return {"status": "simulation unavailable"}
    pattern = re.compile(r"^TRACE (\d+) ([01xz]+)$", re.M)
    a, b = [pattern.findall((folder / run["trace"]).read_text()) for run in (left, right)]
    if len(a) != left["vectors"] or len(b) != right["vectors"] or len(a) != len(b):
        return {"status": "trace length mismatch"}
    differing = []
    unknown = 0
    unknown_only_differences = 0
    for (index, expected), (_, actual) in zip(a, b):
        if any(x in expected + actual for x in "xz"):
            unknown += 1
        if any(x in "01" and y in "01" and x != y for x, y in zip(expected, actual)):
            differing.append([index, expected, actual])
        elif expected != actual:
            unknown_only_differences += 1
    return {"status": "different" if differing else ("unknown" if unknown else "match"),
            "vectors": len(a), "different": len(differing), "unknown": unknown,
            "unknown_only_differences": unknown_only_differences,
            "first_difference": differing[0] if differing else None}


def evaluate(folder, case, names, run_formal, resume):
    synth = json.loads((folder / "synthesis.json").read_text())
    interfaces = {name: ports(folder, name) for name in names}
    reset = RESETS.get(case)
    workloads = ["ordered", "transitions"] if case == "comparator_2bit" else ["ordered"]
    destination = folder / "evaluation.json"
    previous = json.loads(destination.read_text()) if resume and destination.is_file() else {}
    result = {"interfaces": interfaces, "reset": reset, "rtl": {}, "mappings": {},
              "formal": previous.get("formal", {})}
    for name in names:
        result["rtl"][name] = {}
        for workload in workloads:
            result["rtl"][name][workload] = simulation(
                folder, name, interfaces[name], reset, "rtl", workload)
    same_interface = interfaces[names[0]] == interfaces[names[1]]
    result["rtl_comparison"] = {
        workload: compare_traces(folder, *(result["rtl"][name][workload] for name in names))
        for workload in workloads
    } if same_interface else {"status": "different interfaces"}

    yosys(folder, "cell-models", LIBERTY_MODELS + "\nwrite_verilog -noattr cells.v", tool="yosys")
    for name in names:
        interface = interfaces[name]
        result["mappings"][name] = {}
        for kind in ("yosys", "dc"):
            stats = recount(folder, name) if kind == "dc" else synth[name]
            result["mappings"][name][kind] = {"stats": stats, "workloads": {}}
            if not stats.startswith("ok"):
                continue
            old_mapping = previous.get("mappings", {}).get(name, {}).get(kind, {})
            for workload in workloads:
                prior = old_mapping.get("workloads", {}).get(workload, {})
                if (old_mapping.get("stats") == stats and prior.get("sta") == "ok"
                        and prior.get("simulation", {}).get("status") == "ok"):
                    result["mappings"][name][kind]["workloads"][workload] = prior
                    continue
                sim = simulation(folder, name, interface, reset, kind, workload)
                prefix = f"{name}.{kind}.{workload}"
                env = dict(os.environ, RTL_OPT_DESIGN=name, RTL_OPT_REPORT=prefix,
                           RTL_OPT_NETLIST=netlist_path(folder, name, kind),
                           RTL_OPT_USE_VCD="1" if sim["status"] == "ok" else "0")
                sta = command(folder, f"{prefix}.sta",
                              [STA, "-no_init", "-exit", str(HERE / "analyze.tcl")], 90, env)
                result["mappings"][name][kind]["workloads"][workload] = {
                    "simulation": sim,
                    "comparison": compare_traces(folder, result["rtl"][name][workload], sim),
                    "sta": sta,
                }

    if run_formal:
        result["formal"] = formal_checks(folder, case, names, interfaces, synth, reset)
    elif resume and destination.is_file():
        result["formal"] = json.loads(destination.read_text())["formal"]
    write_json(destination, result)


def formal_checks(folder, case, names, interfaces, synth, reset):
    baseline, golden = names
    results = {"rtl": verify(folder, baseline, golden, interfaces[baseline], reset, "rtl")
               if interfaces[baseline] == interfaces[golden] else "different interfaces"}
    for name in names:
        for kind in ("yosys", "dc"):
            if kind == "dc" or synth[name].startswith("ok"):
                results[f"{name}.{kind}"] = verify(
                    folder, name, None, interfaces[name], reset, kind)
    if case.startswith("divider_") or case == "calculation":
        nonzero = "b" if case == "calculation" else "B"
        results["rtl.nonzero"] = verify(folder, baseline, golden, interfaces[baseline],
                                        reset, "rtl", nonzero=nonzero)
        if case == "calculation":
            for name in names:
                for kind in ("yosys", "dc"):
                    if kind == "dc" or synth[name].startswith("ok"):
                        results[f"{name}.{kind}.nonzero"] = verify(
                            folder, name, None, interfaces[name], reset, kind, nonzero=nonzero)
    return results


def provenance():
    return {
        "upstream": subprocess.check_output(["git", "-C", UPSTREAM, "rev-parse", "HEAD"],
                                             text=True).strip(),
        "liberty_sha256": hashlib.sha256(LIBRARY.read_bytes()).hexdigest(),
        "synthesis": subprocess.check_output([YOSYS, "-V"], text=True).strip(),
        "formal": subprocess.check_output(["yosys", "-V"], text=True).strip(),
        "sta": subprocess.check_output([STA, "-version"], text=True).strip(),
        "iverilog": subprocess.check_output(["iverilog", "-V"], text=True,
                                           stderr=subprocess.DEVNULL).splitlines()[0],
        "dc_shell": shutil.which("dc_shell"),
        "fm_shell": shutil.which("fm_shell"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*")
    parser.add_argument("--output", type=Path,
                        default=PROJECT / "build/rtl-opt-suite")
    parser.add_argument("--phase", choices=("synth", "evaluate", "formal", "all"), default="all")
    parser.add_argument("--resume", action="store_true",
                        help="Reuse completed evaluation measurements after an interrupted run")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cases = args.cases or sorted(p.name for p in (UPSTREAM / "benchmark").iterdir()
                                 if p.is_dir() and not p.name.endswith("_ref"))
    write_json(output / "provenance.json", provenance())
    for index, case in enumerate(cases, 1):
        folder = output / case
        folder.mkdir(exist_ok=True)
        print(f"[{index}/{len(cases)}] {case} ({args.phase})", flush=True)
        names = (case, f"{case}_ref")
        if args.phase in ("synth", "all"):
            prepare(folder, case)
            status = {name: synthesize(folder, name) for name in names}
            write_json(folder / "synthesis.json", status)
        if args.phase in ("evaluate", "all"):
            evaluate(folder, case, names, args.phase == "all", args.resume)
        if args.phase == "formal":
            result = json.loads((folder / "evaluation.json").read_text())
            synth = json.loads((folder / "synthesis.json").read_text())
            result["formal"] = formal_checks(folder, case, names, result["interfaces"],
                                             synth, result["reset"])
            write_json(folder / "evaluation.json", result)


if __name__ == "__main__":
    main()

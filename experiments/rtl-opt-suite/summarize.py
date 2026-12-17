#!/usr/bin/env python3
"""Compare RTL-OPT source reports with the preserved local test evidence."""

import argparse
from collections import Counter
import csv
from decimal import Decimal
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True

from reproduce import PROJECT, UPSTREAM

NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
PPA_METRICS = {"area": "面积", "delay": "延时", "power": "功耗"}
PPA_UNITS = {"area": "µm²", "delay": "ps", "power": "µW"}
PPA_SOURCES = {
    "Yosys＋OpenSTA": "本地 OpenSTA · yosys · ordered",
    "DC 存档＋OpenSTA": "本地 OpenSTA · dc · ordered",
    "DC 原报告": "上游 DC",
}


def read(path):
    return path.read_text(errors="replace") if path.is_file() else ""


def values(pattern, text):
    return [Decimal(value) for value in re.findall(pattern, text, re.M)]


def value(pattern, text):
    return next(iter(values(pattern, text)), None)


def synth_stats(report):
    if "=== design hierarchy ===" in report:
        report = report.split("=== design hierarchy ===")[-1]
    block = re.search(r"Number of cells:\s+(\d+)([^\n]*\n(?:\s+\w+\s+\d+\n)*)", report)
    if not block:
        return {}
    histogram = dict(re.findall(r"^\s+(\w+)\s+(\d+)$", block[2], re.M))
    return {"cells": int(block[1]), "area": value(rf"Chip area for (?:top )?module[^\n]+:\s*({NUMBER})", report),
            "types": histogram}


def dc_report(design):
    folder = UPSTREAM / "Results/RTL-OPT_DC" / design / "report"
    qor = read(folder / "qor.rpt")
    power = re.findall(rf"^Total\s+.*?\s+({NUMBER})\s+uW\s*$", read(folder / "power.rpt"), re.M)
    critical = values(rf"Critical Path Length:\s+({NUMBER})", qor)
    slack = values(rf"Critical Path Slack:\s+({NUMBER})", qor)
    return {"cells": value(r"Leaf Cell Count:\s+(\d+)", qor),
            "area": value(rf"^\s*Cell Area:\s+({NUMBER})", qor),
            "delay": max(critical) * 1000 if critical else None,
            "slack": min(slack) * 1000 if slack else None,
            "power": Decimal(power[-1]) if power else None}


def formality(case):
    folder = UPSTREAM / "Results/RTL-OPT_FM" / f"{case}_rpt"
    if not folder.exists():
        return "无存档", "missing"
    failed = read(folder / "failing_points.rpt")
    if "No failing points available before matching" in failed:
        return "尚未完成匹配", "unmatched"
    count = len(re.findall(r"^\{.*?/WORK/", failed, re.M))
    if count:
        return f"{count} 个失败比较点", "failing"
    passing = re.search(r"(\d+) Passing compare points?", read(folder / "passing_points.rpt"))
    if passing:
        return f"{passing[1]} 个通过比较点，未列出失败点", "passing"
    return "存档无明确结果", "inconclusive"


def local_sta(folder, prefix, timing_status, simulation_status):
    timing = read(folder / f"{prefix}.timing.rpt")
    arrivals = values(rf"^\s*({NUMBER})\s+data arrival time", timing)
    slack = value(rf"worst slack max\s+({NUMBER})", read(folder / f"{prefix}.slack.rpt"))
    power = read(folder / f"{prefix}.power.rpt") if simulation_status == "ok" else ""
    total = re.search(rf"^Total\s+{NUMBER}\s+{NUMBER}\s+{NUMBER}\s+({NUMBER})", power, re.M)
    activity = read(folder / f"{prefix}.activity.rpt") if simulation_status == "ok" else ""
    return {"delay": max(arrivals) * 1000 if arrivals else None,
            "slack": slack * 1000 if slack is not None else None,
            "power": Decimal(total[1]) * 10**6 if total else None,
            "vcd": value(r"^vcd\s+(\d+)", activity),
            "unannotated": value(r"^unannotated\s+(\d+)", activity),
            "sta_status": timing_status}


def format_value(number, places):
    if number is None:
        return "—"
    return f"{number:.{places}f}"


def pair(items, key, places=3):
    return " → ".join(format_value(item.get(key), places) for item in items)


def direction(items, key):
    baseline, golden = [item.get(key) for item in items]
    if baseline is None or golden is None:
        return "—"
    if golden == baseline:
        return "="
    return "↓" if golden < baseline else "↑"


def ppa_winner(items):
    trend = {direction(items, name) for name in PPA_METRICS}
    if "—" in trend:
        return "缺数据"
    if trend == {"="}:
        return "三项持平"
    if "↓" not in trend:
        return "普通版占优"
    if "↑" not in trend:
        return "golden 占优"
    return "各有升降"


def stats_match(original, local):
    if not original:
        return "原报告缺失"
    if not local:
        return "本地综合无结果"
    if original == local:
        return "统计一致"
    return "统计不同"


def simulation(comparison):
    if "vectors" not in comparison:
        return comparison.get("status", "未运行")
    message = f"{comparison['vectors']} 组，{comparison['different']} 组有确定值差异"
    if comparison["unknown"]:
        message += f"，{comparison['unknown']} 组含 X/Z"
    if comparison["first_difference"]:
        index, expected, actual = comparison["first_difference"]
        message += f"，首个差异在索引 {index}（`{expected}` → `{actual}`）"
    return message


def rtl_evidence(fm, formal, comparison):
    if fm in {"failing", "passing"}:
        local_diff = formal == "counterexample" or comparison.get("different", 0) > 0
        if fm == "failing":
            return "本地也观察到差异" if local_diff else "本地现有检查未重现差异"
        if local_diff:
            return "本地观察到差异"
        if formal in {"proved", "bounded-pass (8 steps)"}:
            return "结论方向相符"
        return "本地证明未完成"
    return "无明确上游结论可比"


def functional_result(evaluation, case):
    formal = evaluation["formal"]
    rtl = formal.get("rtl")
    if rtl == "counterexample":
        return "RTL 有反例", False
    if rtl == "timeout":
        return "RTL SAT 超时", False
    if rtl not in {"proved", "bounded-pass (8 steps)"}:
        return "RTL 验证未完成", False

    expected_gates = [(name, tool) for name in (case, f"{case}_ref") for tool in ("yosys", "dc")]
    gate_sat = [formal.get(f"{name}.{tool}") for name, tool in expected_gates]
    if "timeout" in gate_sat:
        return "网表 SAT 超时", False
    if any(status not in {"proved", "bounded-pass (8 steps)"} for status in gate_sat):
        return "网表 SAT 未通过", False

    rtl_sim = evaluation["rtl_comparison"]
    if "ordered" not in rtl_sim:
        return "RTL 仿真未通过", False
    for workload, comparison in rtl_sim.items():
        if comparison.get("status") != "match":
            return "RTL 仿真未通过", False
        for name, tool in expected_gates:
            gate = evaluation["mappings"][name][tool]["workloads"].get(workload, {})
            if gate.get("comparison", {}).get("status") != "match":
                return "网表仿真未通过", False
    return ("本地证明通过" if rtl == "proved" else "本地有界通过（8 步）"), True


def metric_match(original, local):
    if original is None or local is None:
        return "缺失"
    return "相同" if original == local else "不同"


def ppa_trend(items):
    return tuple(direction(items, key) for key in PPA_METRICS)


def ppa_agreement(first, second):
    trends = ppa_trend(first), ppa_trend(second)
    if any("—" in trend for trend in trends):
        return "缺数据"
    return "是" if trends[0] == trends[1] else "否"


def ppa_change(items):
    labels = []
    for key in PPA_METRICS:
        sign = direction(items, key)
        baseline, golden = (item.get(key) for item in items)
        if sign in {"=", "—"} or not baseline:
            labels.append(sign)
            continue
        percent = abs((golden - baseline) / baseline)
        labels.append(f"{sign}{percent:.2%}" if percent >= Decimal("0.0001") else f"{sign}<0.01%")
    return " / ".join(labels)


def write_comparison(output, results):
    columns = ["案例", "本地功能", "Formality 存档", "Yosys 普通 / golden",
               "DC 单元数 普通 / golden", "DC 面积差 普通 / golden（µm²）", *PPA_SOURCES,
               "两种网表方向一致"]
    case_lines, eligible, records = [], [], []
    dc_matches = Counter()
    for row in results:
        case = row["case"]
        evaluation = json.loads((output / case / "evaluation.json").read_text())
        status, passed = functional_result(evaluation, case)
        if passed:
            eligible.append(row)
        fm_status, _ = formality(case)
        evidence = rtl_evidence(row["fm"], row["rtl_formal"],
                                evaluation["rtl_comparison"].get("ordered", {}))
        record = {"案例": case, "本地功能": status, "纳入通过子集": "是" if passed else "否",
                  "Formality 存档": fm_status, "Formality 对照": evidence}
        dc_original, dc_local = (row["rows"][key] for key in ("上游 DC", PPA_SOURCES["DC 存档＋OpenSTA"]))
        for version, original, local, yosys_match in zip(("普通", "golden"), dc_original, dc_local,
                                                         row["yosys_match"]):
            record[f"Yosys {version} 报告对照"] = yosys_match
            for key, label in {"cells": "单元数", **PPA_METRICS}.items():
                match = metric_match(original.get(key), local.get(key))
                record[f"DC {version} {label}对照"] = match
                dc_matches[key, match] += 1
        cell_labels = [record[f"DC {version} 单元数对照"] for version in ("普通", "golden")]
        area_labels = ["=" if delta == 0 else "缺失" if delta is None else f"{delta:+.6f}"
                       for delta in row["dc_area_delta"]]
        for label, source in PPA_SOURCES.items():
            items = row["rows"][source]
            record[f"{label} 变化"] = ppa_change(items)
            for version, item in zip(("普通", "golden"), items):
                for key, metric in PPA_METRICS.items():
                    record[f"{label} {version} {metric}（{PPA_UNITS[key]}）"] = item.get(key)
        yosys, dc, original = (row["rows"][key] for key in PPA_SOURCES.values())
        record["两种网表方向一致"] = ppa_agreement(yosys, dc) if passed else ""
        record["Yosys 与 DC 原报告方向一致"] = ppa_agreement(yosys, original) if passed else ""
        records.append(record)
        fm_short = {"passing": "有通过点", "failing": "有失败点", "missing": "缺失",
                    "unmatched": "未匹配", "inconclusive": "无明确结果"}[row["fm"]]
        if row["fm"] == "failing" and passed:
            fm_short += f"（{status}）"
        elif row["fm"] == "passing" and row["rtl_formal"] == "counterexample":
            fm_short += "（本地有反例）"
        case_lines.append([f"[{case}](cases/{case}.md)", status, fm_short, " / ".join(row["yosys_match"]),
                           " / ".join(cell_labels), " / ".join(area_labels),
                           *(record[f"{label} 变化"] if passed else "—" for label in PPA_SOURCES),
                           record["两种网表方向一致"] or "—"])

    lines = [
        "# RTL-OPT 案例与原报告对照", "",
        f"共 {len(results)} 个案例。每行的两版报告对照均为普通版 / golden 版。"
        "Yosys 的『逐字节一致』覆盖报告全文，『统计一致』覆盖单元数、类型分布和面积。",
        "DC 单元数和面积来自存档网表重数。面积差为本地减原报告，`=` 表示报告数值完全相同。"
        f"DC 延时和功耗的绝对数值分别有 {dc_matches['delay', '不同']} 和 {dc_matches['power', '不同']} 份"
        "与本地 OpenSTA 复评不同。两种网表的 OpenSTA 复评均使用 100 ps 时序目标、50 ps 数据输入转换、"
        "1 fF 输出负载以及同一案例的顺序波形。",
        "", "PPA 单元格依次显示面积、最长路径延时和总功耗的百分比变化，方向为普通版 → golden。"
        "纳入条件是 RTL 对 RTL，以及两种映射的四份网表各自对对应 RTL 的仿真与 SAT 均通过。"
        "时序案例的 SAT 通过覆盖 8 步。未纳入案例的 PPA 仍可在 CSV 和案例页查看。", "",
        f"## 功能通过的 {len(eligible)} 个案例", "",
        "| 数据来源 | 面积 ↓ / = / ↑ | 延时 ↓ / = / ↑ | 功耗 ↓ / = / ↑ | golden 占优 | 普通版占优 | 持平 | 有取舍 | 缺数据 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, source in PPA_SOURCES.items():
        pairs = [row["rows"][source] for row in eligible]
        counts = [Counter(direction(items, key) for items in pairs) for key in PPA_METRICS]
        triplets = [" / ".join(str(count[sign]) for sign in ("↓", "=", "↑")) for count in counts]
        winners = Counter(ppa_winner(items) for items in pairs)
        cells = [label, *triplets, *(str(winners[key]) for key in
                 ("golden 占优", "普通版占优", "三项持平", "各有升降", "缺数据"))]
        lines.append("| " + " | ".join(cells) + " |")
    selected = [record for record in records if record["纳入通过子集"] == "是"]
    same = sum(record["两种网表方向一致"] == "是" for record in selected)
    original_same = sum(record["Yosys 与 DC 原报告方向一致"] == "是" for record in selected)
    lines += ["", f"本地统一复评下，三项 PPA 方向全部相同的是 **{same}/{len(selected)}** 个。"
              f"用 DC 原报告对照 Yosys / OpenSTA 时是 **{original_same}/{len(selected)}** 个。"
              "占优表示三项均不变差，且至少一项改善。", "",
              "## 逐案例对照", "",
              "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines.extend("| " + " | ".join(cells) + " |" for cells in case_lines)
    lines.extend(["", "[筛选表与绝对 PPA 值（CSV）](comparison.csv) · [工具与条件](../../experiments/rtl-opt-suite/README.md)", ""])
    (output / "comparison.md").write_text("\n".join(lines))
    with (output / "comparison.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def report_case(case, output, reports):
    folder = output / case
    evaluation = json.loads((folder / "evaluation.json").read_text())
    synthesis = json.loads((folder / "synthesis.json").read_text())
    designs = (case, f"{case}_ref")
    original = [dc_report(name) for name in designs]
    archive = [synth_stats(read(folder / f"{name}.dc.rpt")) for name in designs]
    yosys_paths = [folder / f"{name}.yosys.rpt" for name in designs]
    upstream_paths = [UPSTREAM / "Results/RTL-OPT_Yosys" / f"{name}.rpt" for name in designs]
    upstream_yosys = [synth_stats(read(path)) for path in upstream_paths]
    local_yosys = [synth_stats(read(path)) for path in yosys_paths]
    yosys_matches = []
    for source, target, expected, actual in zip(upstream_paths, yosys_paths, upstream_yosys, local_yosys):
        if source.is_file() and target.is_file() and source.read_bytes() == target.read_bytes():
            yosys_matches.append("逐字节一致")
        else:
            yosys_matches.append(stats_match(expected, actual))
    formal = evaluation["formal"]
    rtl_formal = formal.get("rtl", "未运行")
    rtl_sim = evaluation["rtl_comparison"].get("ordered", {})
    fm_label, fm_category = formality(case)
    clocked = "clk" in evaluation["interfaces"][case]
    reset = evaluation["reset"]
    workload = evaluation["rtl"][case]["ordered"]["vectors"]
    data_bits = sum(width for port, (direction, width) in evaluation["interfaces"][case].items()
                    if direction == "input" and port != "clk")
    if not clocked and data_bits <= 8:
        conditions = f"穷举 {data_bits} 个输入位的 {workload} 种组合"
    else:
        conditions = f"{workload} 组输入，包含边界向量和固定种子的 128 组伪随机向量"
    if clocked:
        conditions += "，仿真时钟周期 2 ns，SAT 有界 8 步"
        if reset:
            cycles = reset[2] if len(reset) > 2 else 1
            conditions += f"，前 {cycles} 个周期 `{reset[0]}={reset[1]}`"
        else:
            conditions += "，首周期用于建立状态"
    else:
        conditions += "，每组保持 1 ns，SAT 检查二值输入"
    if case == "comparator_2bit":
        conditions += "，另覆盖 256 种有向输入转换"
    lines = [
        f"# {case}", "",
        f"本地测试使用{conditions}。OpenSTA 时序目标 100 ps，数据输入转换 50 ps，输出负载 1 fF。", "",
        "## 功能验证", "",
        "| 检查 | 本地 Icarus 仿真 | 本地 Yosys SAT |",
        "|---|---|---|",
        f"| 普通 RTL → golden RTL | {simulation(rtl_sim)} | {rtl_formal} |",
    ]
    for name in designs:
        for mapping in ("yosys", "dc"):
            workloads = evaluation["mappings"][name][mapping]["workloads"]
            test = workloads.get("ordered", {})
            label = "普通版" if name == case else "golden 版"
            lines.append(f"| {label} {mapping} 网表 vs 对应 RTL | "
                         f"{simulation(test.get('comparison', {}))} | "
                         f"{formal.get(f'{name}.{mapping}', '未运行')} |")
    domain = {label: outcome for label, outcome in formal.items() if label.endswith(".nonzero")}
    if domain:
        lines += ["", "除数非零时的补充 SAT 检查。", ""]
        lines += [f"- `{label.removesuffix('.nonzero')}` 为 `{outcome}`。"
                  for label, outcome in domain.items()]
    if rtl_sim.get("first_difference"):
        index = int(rtl_sim["first_difference"][0])
        trace = evaluation["rtl"][case]["ordered"]["trace"]
        inputs = read(folder / trace.replace(".sim.log", ".vectors.hex")).splitlines()
        if index < len(inputs):
            lines += ["", f"首个 RTL 仿真差异使用输入向量 `0x{inputs[index]}`（按测试台的端口拼接顺序）。"]
    lines += ["", f"上游 Formality 为**{fm_label}**。{rtl_evidence(fm_category, rtl_formal, rtl_sim)}。",
              "", "## PPA 对照", "",
              "各项均为普通版 → golden 版。DC 原报告延时为各路径组中最大的 Critical Path Length，按原有精度折算为 ps。",
              "", "| 来源与条件 | 单元数 | 面积（µm²） | 延时（ps） | 最差裕量（ps） | 功耗（µW） |",
              "|---|---:|---:|---:|---:|---:|"]
    rows = [("上游 Yosys", upstream_yosys), ("本地 Yosys", local_yosys),
            ("上游 DC", original), ("本地重数 DC 存档网表", archive)]
    for mapping, stats in (("yosys", local_yosys), ("dc", archive)):
        for activity in evaluation["rtl"][case]:
            measurements = []
            for name, counters in zip(designs, stats):
                test = evaluation["mappings"][name][mapping]["workloads"].get(activity, {})
                timing = local_sta(folder, f"{name}.{mapping}.{activity}", test.get("sta"),
                                   test.get("simulation", {}).get("status"))
                measurements.append({**counters, **timing})
            rows.append((f"本地 OpenSTA · {mapping} · {activity}", measurements))
    for label, items in rows:
        precision = 0 if label == "上游 DC" else 3
        lines.append(f"| {label} | {pair(items, 'cells', 0)} | {pair(items, 'area', 6)} | "
                     f"{pair(items, 'delay', precision)} | {pair(items, 'slack', precision)} | "
                     f"{pair(items, 'power', 4)} |")

    ready_rows = {label: items for label, items in rows}
    dc_local = ready_rows["本地 OpenSTA · dc · ordered"]
    yosys_local = ready_rows["本地 OpenSTA · yosys · ordered"]
    lines += [
        "", "| 方向对照 | 面积 | 延时 | 功耗 |",
        "|---|---|---|---|",
    ]
    for label, items in (("上游 DC", original), ("本地重评 DC", dc_local),
                         ("本地 Yosys / OpenSTA", yosys_local)):
        signs = " | ".join(direction(items, field) for field in ("area", "delay", "power"))
        lines.append(f"| {label} | {signs} |")
    cell_equal = all(a.get("cells") == b.get("cells") and a.get("cells") is not None
                     for a, b in zip(original, archive))
    area_delta = [b["area"] - a["area"] if a.get("area") is not None and b.get("area") is not None
                  else None for a, b in zip(original, archive)]
    lines += [
        "", f"- Yosys 对上游报告的比对结果为普通版**{yosys_matches[0]}**，golden 版**{yosys_matches[1]}**。",
        f"- DC 存档网表的单元数{'两版均与上游一致' if cell_equal else '有差异或结果缺失'}。"
        f"面积差（本地减上游）为 {'、'.join(format_value(item, 6) for item in area_delta)} µm²。",
        f"- 本地 Yosys 综合状态为普通版 `{synthesis[case]}`，golden 版 `{synthesis[designs[1]]}`。",
        "- OpenSTA 时序和功耗使用统一的本地约束及输入波形。上游 DC 的时序和功耗来自 DC 原报告。",
        "", "## 记录", "",
    ]
    for label, items in rows[4:]:
        lines.append(f"- {label} 的 VCD 标注引脚数为 {pair(items, 'vcd', 0)}，"
                     f"未标注引脚数为 {pair(items, 'unannotated', 0)}。")

    if case == "mux_dead":
        lines.append("- DC 的 golden 存档含 24 个可识别标准单元和 1 个未附定义的 adder 实例，"
                     "与原报告的 25 个实例相符。该实例仅连接两个 RTL 输入端口，"
                     "局部分析副本省略此实例。时序、功耗与功能检查使用这份副本。")
    if case == "mux_encode":
        lines.extend(["- RTL 仿真直接使用上游原始 SystemVerilog。"
                      "Yosys 适配把 unpacked 数组转换成 packed 总线，DC 存档网表按其数组打包顺序接线。"])
        if rtl_sim.get("first_difference") == ["5", "00000001", "00000000"]:
            lines.append("- 例中 `sel=0` 且 `data[0]=1` 时，普通版按下标选中该字节。"
                         "golden 逐位检查 `sel`，输出保持为 0。")
    if any("ABC -fast" in status for status in synthesis.values()):
        lines.append("- 快速映射与默认 ABC 的优化步骤不同。两份网表仍用同一组本地条件评估时序和功耗。")
    if "transitions" in evaluation["rtl"][case]:
        for name in designs:
            for mapping, record in evaluation["mappings"][name].items():
                test = record["workloads"].get("transitions", {})
                lines.append(f"- `{name}` 的 {mapping} 转换扫掠仿真为"
                             f"{simulation(test.get('comparison', {}))}。")
    lines.extend(["", f"[本地命令和原始输出](../{case}/) · "
                  f"[上游 RTL]({UPSTREAM / 'benchmark' / case}) · "
                  f"[上游 DC 报告]({UPSTREAM / 'Results/RTL-OPT_DC' / case / 'report'})", ""])
    (reports / f"{case}.md").write_text("\n".join(lines))
    return {
        "case": case, "workload": workload, "sequential": clocked, "rtl_sim": rtl_sim.get("status", "unavailable"),
        "rtl_formal": rtl_formal, "fm": fm_category, "yosys_match": yosys_matches,
        "yosys_synthesis": [synthesis[name] for name in designs],
        "dc_cells_equal": cell_equal, "dc_area_delta": area_delta, "rows": ready_rows,
        "formal": formal, "gate_sim": [simulation(workload.get("comparison", {}))
                                      for mapping in evaluation["mappings"].values()
                                      for result in mapping.values()
                                      for workload in result["workloads"].values()],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT / "build/rtl-opt-suite")
    args = parser.parse_args()
    output = args.output.resolve()
    reports = output / "cases"
    reports.mkdir(parents=True, exist_ok=True)
    cases = sorted(path.name for path in (UPSTREAM / "benchmark").iterdir()
                   if path.is_dir() and not path.name.endswith("_ref"))
    results = [report_case(case, output, reports) for case in cases
               if (output / case / "evaluation.json").is_file()]
    (output / "results.json").write_text(json.dumps(results, indent=2, default=str) + "\n")
    if results:
        write_comparison(output, results)
    formal_counts = Counter(row["rtl_formal"] for row in results)
    matches = Counter(match for row in results for match in row["yosys_match"])
    sha = json.loads((output / "provenance.json").read_text())["upstream"]
    flows = {
        "上游 DC": "上游 DC",
        "本地 DC 存档网表 / OpenSTA": "本地 OpenSTA · dc · ordered",
        "本地 Yosys / OpenSTA": "本地 OpenSTA · yosys · ordered",
    }
    lines = [
        "# RTL-OPT 本地复现实验", "",
        f"已生成 **{len(results)} / {len(cases)}** 个案例报告。上游提交为 `{sha}`。"
        "每个案例页记录了测试条件、功能检查、普通版 → golden 版的指标和上游对照。",
        "", f"- RTL 对 RTL 的 SAT 结果为 {dict(formal_counts)}。",
        f"- 逐设计 Yosys 报告对照为 {dict(matches)}。",
        f"- DC 网表两版的单元数都与原报告一致的案例为 **{sum(row['dc_cells_equal'] for row in results)}** 个。",
        "- DC 与 Formality 的复测以存档网表或报告为起点。当前环境缺少可执行的 `dc_shell` 和 `fm_shell`。",
        "", "SAT 的 `proved` 表示组合检查证明，`bounded-pass (8 steps)` 表示时序检查在指定步数内通过，"
        "`counterexample` 表示有反例，`timeout` 表示求解未结束。", "",
        "[方法和复现命令](../../experiments/rtl-opt-suite/README.md) · [逐案对照及通过子集](comparison.md) · "
        "[数据表](ppa.csv) · [工具版本和工艺库](provenance.json)",
        "", "## PPA 汇总", "",
        "同时比较面积、延时和功耗，三项均不变差且至少一项改善的一版记为占优。"
        "PPA 计数包含发现功能差异的案例。功能结论见下方和逐案例页。", "",
        "| 数据来源 | golden 占优 | 普通版占优 | 三项持平 | 各有升降 | 缺数据 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for label, source in flows.items():
        winners = Counter(ppa_winner(row["rows"][source]) for row in results)
        counts = " | ".join(str(winners[key]) for key in
                            ("golden 占优", "普通版占优", "三项持平", "各有升降", "缺数据"))
        lines.append(f"| {label} | {counts} |")
    lines.extend([
        "", "## 逐案例结果", "",
        "| 案例 | 输入数 | RTL 仿真 | RTL SAT | 上游 Formality | Yosys 对照（普通 / golden） |",
        "|---|---:|---|---|---|---|",
    ])
    for row in results:
        name = row["case"]
        lines.append(f"| [{name}](cases/{name}.md) | {row['workload']} | {row['rtl_sim']} | "
                     f"{row['rtl_formal']} | {formality(name)[0]} | {' / '.join(row['yosys_match'])} |")
    (output / "README.md").write_text("\n".join(lines) + "\n")

    keys = ["cells", "area", "delay", "slack", "power", "vcd", "unannotated"]
    with (output / "ppa.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["case", "source", "version", "cells", "area_um2", "delay_ps",
                         "slack_ps", "power_uW", "vcd_pins", "unannotated_pins"])
        for row in results:
            for source, items in row["rows"].items():
                for version, item in zip(("baseline", "golden"), items):
                    writer.writerow([row["case"], source, version, *(item.get(key) for key in keys)])
    print(f"{len(results)}/{len(cases)} case reports in {reports}")


if __name__ == "__main__":
    main()

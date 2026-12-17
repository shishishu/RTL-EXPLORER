# RTL-OPT 40 案例本地复现

用 RTL-OPT 的普通版和 golden 版依次重新运行综合与验证，并与同一个上游提交里的原始报告对照。默认读取同层目录 `RTL-OPT`，复现实验使用上游提交 `25e4bbe052f02fde7f34eb8c3e37a7656e7dce20`。

## 运行

本次使用 YoWASP Yosys 0.52（附带 ABC）综合、原生 Yosys 0.33 做 SAT 与网表重数、Icarus Verilog 12.0 做仿真，以及 OpenSTA 3.2.0 做时序和功耗估算。脚本记录实际工具版本和 Nangate45 工艺库 SHA-256。

```sh
python3 experiments/rtl-opt-suite/reproduce.py
python3 experiments/rtl-opt-suite/summarize.py
```

可用 `RTL_OPT_DIR` 指定上游目录，使用 `YOSYS` 或 `STA` 指定综合与静态分析程序。两个命令支持 `--output`。复现命令接受案例名，支持 `--phase synth`、`--phase evaluate` 和 `--phase formal` 独立重试已运行的阶段。只补跑缺失或中断的网表仿真与 PPA 时，可搭配 `--phase evaluate --resume`。

默认输出至 `build/rtl-opt-suite/`。入口是该目录的 `README.md`，逐案例页在 `cases/`，`comparison.md` 和 `comparison.csv` 汇总各案例的原报告对照及功能通过子集。PPA 原值和其他结构化结果见 `ppa.csv` 和 `results.json`。案例目录保存综合脚本、SAT 脚本、仿真输入与输出轨迹、波形及工具日志。

## 方法和比较边界

- **综合。** 使用上游的 `proc; fsm; opt; memory; opt; techmap; opt; dfflibmap; abc` 流程与 Nangate45 Liberty。Yosys 原报告保留时，先比对报告字节，再按全设计单元数、类型分布及面积比较。层次化设计采用报告末尾的全设计统计。默认 ABC 映射超过 300 秒时，用同一工艺库尝试 `abc -fast`，并在该案例标明快速映射。DC 单元数和面积由存档网表和同一 Liberty 重新计算，并将原报告数值与本地差值写入案例页。面积最后几位可受工具浮点精度影响。
- **功能。** 对普通版与 golden 版做 Icarus 仿真对照。两套门级网表分别和各自的 RTL 比较。最多 8 个输入位的组合电路逐组穷举，更宽的电路使用全 0、全 1、逐位设 1、逐位清 0，以及种子为 42 的 128 组伪随机输入。时序模型按周期采样，并在有复位端口的案例首周期施加复位。MAC 保持复位四个周期，让内部流水线先得到已知值。单独统计包含 X/Z 的样本和确定值不一致的样本。
- **SAT。** 组合电路尝试证明全部二值输入上的等价性。时序电路做 8 步有界检查，允许首步建立状态，并在适用时加入首步复位。SAT 求解时限为每项 18 秒，进程总时限为 26 秒。超时、反例与工具故障单独记录。除法器和取模案例另尝试检查除数非零时的等价性。短时有界通过只覆盖指定深度，且可能受初始化模型影响。上游 Formality 存档按通过点、失败点和匹配状态记录，比较点可能包含内部状态。
- **时序。** OpenSTA 对两组映射统一使用 0.1 ns 时钟周期或输入到输出限值、50 ps 数据输入转换时间与 1 fF 输出负载。时序案例另外约束输入到寄存器及寄存器到输出。报告显示各路径组中采集到的最大到达时间，以及全设计最差裕量。上游 DC 对照取 `qor.rpt` 中最长 Critical Path Length 和最差 Critical Path Slack。工具的路径分组、边界条件和数字精度存在差异。
- **功耗。** OpenSTA 使用零延时门级仿真的 VCD 标注活动。组合电路每组输入保持 1 ns，时序电路每组保持一个 2 ns 仿真周期。时序报告先使用 0.1 ns 约束，功耗估算的时钟周期按 VCD 改为 2 ns。额外对 2 位比较器走遍 256 种有向输入转换。案例页记录未标注的引脚数量。功耗值反映给定输入活动和标准单元库的综合后估算。
- **专有工具。** 开发机当前缺少可执行的 `dc_shell` 和 `fm_shell`。本地从 DC 存档网表重数单元、验证功能和重算 PPA，并逐案例对照存档的 Formality 比较点。上游 DC 的绝对时序与功耗数值保留在原报告列。

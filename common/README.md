# 公共工具与环境

[项目首页](../README.md)列出了各环节的工具和用途。新 IP 先使用自己的测试与约束，有多个模块需要同一段逻辑时再移到这里。

## 环境准备

已有脚本在 Linux 下运行。Icarus Verilog 提供 `iverilog` 和 `vvp`；原生 Yosys 用于形式验证，YoWASP Yosys 提供本项目校准过的综合版本及 ABC。请将可执行程序加入 PATH。

- Ubuntu 上可用 `sudo apt-get install iverilog yosys python3` 安装基础工具，具体版本取决于发行版。
- 已安装 uv 时，可用 `uv tool install yowasp-yosys==0.52.0.0.post894` 安装示例使用的综合版本。
- 静态时序和功耗分析使用 [OpenSTA 3.2.0 对应源码](https://github.com/parallaxsw/OpenSTA/tree/28d7a0b5123d59cbff8c1def4e3830c840fe5d50)，按上游说明安装，确认 `sta -version` 可用。

## 工艺库

仅做 RTL 级仿真或纯 RTL 的 SAT 检查不需要工艺库。已有综合脚本从同层的外部仓库读取 `Results/RTL-OPT_Yosys/nangate45.lib`。如已检出该仓库，无需重复下载。新环境可在本项目根目录执行以下命令，遵循上游的许可条款。

```bash
git clone https://github.com/hkust-zhiyao/RTL-OPT.git ../RTL-OPT
git -C ../RTL-OPT checkout --detach 25e4bbe052f02fde7f34eb8c3e37a7656e7dce20
./common/check-tools.sh
```

已有其他存放位置时，在运行检查和实验前执行 `export RTL_OPT_DIR=/path/to/RTL-OPT`，指向外部仓库根目录。

[check-tools.sh](check-tools.sh) 打印各工具的实际版本，并核对 Liberty 文件的 SHA-256。版本号供人工对照，工具缺失、版本命令失败或库文件缺失、哈希不符时退出码非零。要验证工具能否协同工作，可运行[独立小实验](../experiments/registered-adder/README.md)。

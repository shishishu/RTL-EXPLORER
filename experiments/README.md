# 公共实验与基准评测

单个模块的学习实验随 [IP 专题](../ip/README.md)维护。这里保留跨模块的对照实验、第三方基准和早期的独立实验，供按需复现。

| 用途 | 入口 |
|---|---|
| 外部基准 | [RTL-OPT 批量复现](rtl-opt-suite/README.md) · [与 DC 存档校准](rtl-opt-suite/CALIBRATION.md) |
| 基准中的单例 | [两位比较器](rtl-opt-comparator-2bit/README.md) · [加减器候选评测](rtl-opt-suite/ADD_SUB_LAB.md) |
| 早期独立实验 | [带输出寄存器的一位加法器](registered-adder/README.md) · [离线教程](registered-adder/lesson.html) |

工具准备见[公共环境说明](../common/README.md)。本地运行产物写入 `build/`，不会随 Git 提交。

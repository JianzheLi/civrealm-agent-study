# TD-AFlow 工作流执行验收与规划消融

基于主线 `0621512`。四份候选来自同一个父节点，control 使用常规反馈，evidence 额外收到执行证据，每组独立生成两份。本目录只增加实验脚本和精简表格，不修改搜索树或共享算子。

## 直接复核

在仓库根目录使用 Python 3 运行以下命令。只需标准库，保留默认的断言检查。

```bash
python experiments/td_analysis/verify_results.py
```

脚本检查 36 对地图组合、按任务留一地图选择、分候选胜局和 9 对复测记录。每次仅使用该候选同任务的其他地图，优先胜局多的条件，再比较总成本。无参考图或完全相同时保留规划。

| 条件 | 运输 | 外交 | 古代战斗 | 合计 |
|---|---:|---:|---:|---:|
| 保留规划 | 13/20 | 10/12 | 0/4 | 23/36 |
| 关闭规划 | 18/20 | 12/12 | 0/4 | 30/36 |
| 留图选择，离线回放 | 20/20 | 12/12 | 0/4 | 32/36 |

四份候选共用九张图。保留组外交 91 有一次 IndexError，按失败计入，单独复测两侧均赢。事后选择运输 386、859 复测，保留、关闭和按首轮选择分别为 3/8、5/8、3/8。首轮选择优势未稳定复现。五任务汇总复用此前未触发规划的建城和守城记录。

## 代码与输入

- `repair_loop.py` 用模拟回复检查攻击、移动、运输和外交分支。第三次修复明确提示通过 warnings 传递计划。两阶段汇总见 evidence_summary.csv 和 repair_summary.csv，送达只表示计划进入当步请求。
- `ablate.py` 在单局进程内观测规划请求与送达。pruned 模式返回空字符串，跳过规划请求。
- `run_evidence.py` 使用主线 runner，按相同种子与 150 步上限运行。`--online --prune-pair` 跑 72 局，`--online --prune-repeat` 跑 16 局运输复测。外交复测用 `--prune-repeat --episode evidence1/default diplomacy_trade_tech 91` 和对应的 `evidence1/pruned`。
- `prune_report.py` 读取原始日志，重新生成三张 prune 表。该脚本针对本次归档，包括指定异常和复测，需完整输入。

为便于共享，脚本直接引用主线 src，移除了本地 Windows 适配层。完整实验需 Linux、仓库依赖、PYTHONPATH=src 和本地 runs 输入。在线评测另需 CivRealm、主线配置的游戏服务和环境变量 DEEPSEEK_API_KEY。propose 和在线评测会产生费用。

原始工作流分别放在 `runs/td_evidence/<arm>/candidate.py`，arm 为 control1、control2、evidence1、evidence2。先执行 `repair_loop.py verify`，再按需执行 `propose`，人工审阅生成的 Python 后再 verify。合格版本写入 td_repaired。配对与复测分别使用 td_prune_pair、td_prune_repeat。生成代码、逐步轨迹和 API 日志保留在本地，单凭本分支可复核汇总，无法原样重跑在线对局。

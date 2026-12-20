# TD-AFlow 工作流执行验收与规划消融

**在六张新地图上，关闭规划和保留规划均赢了 22/48 局。** 关闭后估算成本下降 14.1%，其中 93.4% 的节省来自古代战斗。此前验证集上的胜率提升未稳定复现。按旧图成绩提前固定的选择规则在新图回放多赢一局，证据仍不足以支持永久剪枝。

基于主线 `0621512`。四份候选来自同一个本地父节点，control 使用常规反馈，evidence 额外收到执行证据，每组独立生成两份。实验没有改写主线搜索树或共享算子。

[汇报逐页索引与离线重建](../td_archive/README.md) · [修复前候选](../td_archive/workflows/td_evidence) · [各轮修复与验收](../td_archive/workflows/td_repaired)

## 实验索引

| 阶段 | 实测局数 | 结果与记录 |
|---|---:|---|
| 早期两份工作流三组消融 | 45 | [关闭、默认、强制送达](planner_episodes.csv)分别赢 10、9、13 局，各 15 局 |
| 四份子工作流 | 60 | [181 次请求，179 次解析，0 次送达](evidence_episodes.csv)，52 胜 |
| 引导修复 | 60 | [212 次规划全部送达](repair_episodes.csv)，49 胜 |
| 修复后开关配对 | 72 | [36 对验证结果](prune_pairs.csv) |
| 针对性复测 | 18 | [8 对运输、1 对外交](prune_repeats.csv) |
| 冻结规则跨图复测 | 96 | [48 对逐局数据](holdout_pairs.csv) · [分任务与分轮汇总](holdout_summary.csv) |

共 351 局，含重复地图和重复运行。离线选择只是读取实测配对的一侧，没有重复计入局数。

## 新地图结果

按[任务清单](../../configs/five_task_rsi_manifest.json)的 test_ids 顺序取运输 197、814，外交 55、541，古战 605、20。这六张图没有参与个人规则选择。每个候选、地图、条件各跑两轮。用全部旧图的首轮配对成绩按候选和任务[提前固定开关](holdout_policy.csv)，先比胜局，平局比总成本，仍相同则保留。

| 条件 | 第一轮 | 第二轮 | 运输 | 外交 | 古战 | 估算美元 |
|---|---:|---:|---:|---:|---:|---:|
| 保留 | 12/24 | 10/24 | 10/16 | 12/16 | 0/16 | 2.136512 |
| 关闭 | 10/24 | 12/24 | 10/16 | 12/16 | 0/16 | 1.834732 |
| 冻结选择回放 | 10/24 | 13/24 | 11/16 | 12/16 | 0/16 | 1.961818 |

关闭后 6 对转胜、6 对转负，36 对不变。古战 17 局达到 150 步上限，另 15 局游戏内失败。去掉古战后成本降幅约 4.9%。每组只有六张不同地图，无法据此确认两种策略等效。

新图运行于 2026-12-20，日志记录 deepseek-flash，5014 次调用合计估算 3.971244 美元。保留组 441 次规划中 440 次通过文本匹配。第二轮 control2 古战 605 第 57 步，算子将 439 字符截到 400，候选去掉末尾空格后只剩 399，原文匹配失败。保留原记录，不能据此断定该计划完全漏传。

## 直接复核

在仓库根目录使用 Python 3 运行以下命令。只需标准库，保留默认的断言检查。

```bash
python experiments/td_analysis/verify_results.py
```

脚本核对六阶段的精简记录、配对与汇总，重算新图的 36 行分组统计。`run=0` 表示合并两轮。请从仓库完整检出，脚本会读取任务清单。

## 原验证地图结果

这里采用留一地图回放。每次仅使用该候选同任务的其他地图，优先胜局多的条件，再比较总成本。无参考图或完全相同时保留规划。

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

配对和新图入口直接使用 [frozen](frozen) 中四份修复后候选。历史版本保留了当时的实现局限，包括 control1 的缓存异常回退和 evidence2 的备用解析分支。以下命令从仓库根目录执行，前两条会付费调用 API，已存在的对局目录不会覆盖。

```bash
export PYTHONPATH=src
python experiments/td_analysis/run_evidence.py --online --holdout 1
python experiments/td_analysis/run_evidence.py --online --holdout 2
python experiments/td_analysis/holdout_report.py
```

最后一条从 runs/td_holdout_1 和 runs/td_holdout_2 读取日志，会重写本地新图配对和汇总表。新运行可能受模型版本及采样影响。修复前的候选和中间版本已收录于 [workflows](../td_archive/workflows)。如需另做修复实验，在独立工作副本中将其中的 td_evidence 复制到 runs/td_evidence。先执行 `repair_loop.py verify`，再按需执行 `propose`，人工审阅生成的 Python 后再 verify。原始轨迹和 API 日志未上传。

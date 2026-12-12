"""Build clean, human-readable bilingual ICLR vector PDF figures."""
import json
import sys
from pathlib import Path

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import numpy as np

sys.path.insert(0, "/Users/jianzheli/.gemini/config/plugins/ai-research-toolkit/skills/pub-figures/scripts")
import pub_style

ROOT = Path("/Users/jianzheli/Documents/University_LI/Grade4/Cognitive Reasoning/civrealm-agent-study")
sys.path.insert(0, str(ROOT / "src"))
from civflow.eval_stats import pareto_frontier, wilson_ci_95


TASK_ORDER = [
    "development_build_city",
    "development_transport",
    "diplomacy_trade_tech",
    "battle_ancient_era",
    "battle_defend_city",
]

TASK_LABELS_EN = {
    "development_build_city": "Build\nCity",
    "development_transport": "Cross-Sea\nTransport",
    "diplomacy_trade_tech": "Diplomacy\nTrade",
    "battle_ancient_era": "Ancient\nBattle",
    "battle_defend_city": "Defend\nCity",
}

TASK_LABELS_ZH = {
    "development_build_city": "普通建城",
    "development_transport": "跨海建城",
    "diplomacy_trade_tech": "外交交易",
    "battle_ancient_era": "古代陆战",
    "battle_defend_city": "城市防守",
}


def setup_lang_style(lang="en"):
    pub_style.apply_pub_style(venue="iclr", layout="full", font="serif" if lang == "en" else "sans", palette="okabe_ito")
    mpl.rcParams["pdf.fonttype"] = 42
    mpl.rcParams["ps.fonttype"] = 42
    if lang == "zh":
        mpl.rcParams["font.sans-serif"] = [
            "Arial Unicode MS", "STHeiti", "Hei", "DejaVu Sans"
        ]
        mpl.rcParams["axes.unicode_minus"] = False


def draw_fig1_architecture(out_dir: Path, lang="en"):
    setup_lang_style(lang)
    fig, ax = plt.subplots(figsize=(5.50, 2.95))
    ax.set_xlim(0, 10.2)
    ax.set_ylim(0, 5.45)
    ax.axis("off")

    def box(x, y, w, h, title, sub, fc="#F4F8FB", ec="#0072B2", lw=1.05, title_color="#0B2545", t_fs=6.5, s_fs=5.6):
        p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.05,rounding_size=0.12", facecolor=fc, edgecolor=ec, linewidth=lw)
        ax.add_patch(p)
        ax.text(x + w / 2, y + h * 0.68, title, ha="center", va="center", fontsize=t_fs, fontweight="bold", color=title_color)
        ax.text(x + w / 2, y + h * 0.28, sub, ha="center", va="center", fontsize=s_fs, color="#333333", linespacing=1.18)

    def arrow(x1, y1, x2, y2, color="#444444", style="-|>", lw=1.0, rad=0.0):
        arr = FancyArrowPatch((x1, y1), (x2, y2), connectionstyle=f"arc3,rad={rad}", arrowstyle=style,
                              mutation_scale=8.5, linewidth=lw, color=color, zorder=6)
        ax.add_patch(arr)

    w_bg = dict(facecolor="white", edgecolor="none", pad=1.2)
    if lang == "en":
        ax.text(0.12, 5.18, "(a) Outer Loop: Self-Improving Workflow Evolution (Offline Search)", fontsize=7.5, fontweight="bold", color="#0072B2")
        ax.text(0.12, 2.38, "(b) Inner Loop: Evolved Fast-and-Slow Agent Policy (Online Game Play)", fontsize=7.5, fontweight="bold", color="#D55E00", zorder=8, bbox=w_bg)

        box(0.12, 3.45, 2.15, 1.40, "Workflow Tree", "Select top candidates\n& base seed workflow", fc="#EBF3FA", ec="#0072B2")
        box(2.62, 3.45, 2.42, 1.40, "Workflow Optimizer", "Same base LLM rewrites\nlogic & prompts", fc="#FFF4EC", ec="#D55E00")
        box(5.38, 3.45, 2.18, 1.40, "Multi-Task Rollout", "Test candidate across\nall 5 CivRealm tasks", fc="#EBF7F2", ec="#009E73")
        box(7.90, 3.45, 2.15, 1.40, "Failure Diagnosis", "Identify starvation, loops,\nunfair deals & crashes", fc="#F9F1F6", ec="#CC79A7")
        ax.text(6.35, 2.84, "Store lessons (what worked & what failed) in tree memory", ha="center", va="center", fontsize=5.8, color="#9E3B76", fontweight="bold", zorder=8, bbox=w_bg)

        box(0.12, 0.25, 1.98, 1.82, "Game Observation", "Visible map, units,\ncities & legal actions", fc="#F5F5F5", ec="#666666")
        box(2.42, 0.25, 2.35, 1.82, "State & Action Filter", "Distill key facts &\nblock repeat toggles", fc="#EBF3FA", ec="#0072B2")
        box(5.12, 1.25, 2.48, 0.82, "Fast Intuition (Sys-1)", "Direct move on routine steps", fc="#EBF7F2", ec="#009E73")
        box(5.12, 0.22, 2.48, 0.82, "Deep & Risk Review (Sys-2)", "32K reasoning on high stakes", fc="#FFF4EC", ec="#D55E00")
        box(7.95, 0.25, 2.10, 1.82, "Safe Action Output", "Format guard & execute\nin CivRealm environment", fc="#F4F8FB", ec="#0072B2")
    else:
        ax.text(0.12, 5.18, "(a) 外循环：基于败因诊断的工作流自我进化（离线树搜索改写）", fontsize=7.5, fontweight="bold", color="#0072B2")
        ax.text(0.12, 2.38, "(b) 内循环：进化出的“快慢双系统”策略智能体（在线实战对局）", fontsize=7.5, fontweight="bold", color="#D55E00", zorder=8, bbox=w_bg)

        box(0.12, 3.45, 2.15, 1.40, "候选工作流树", "兼顾历史高分方案\n与初始基础方案", fc="#EBF3FA", ec="#0072B2")
        box(2.62, 3.45, 2.42, 1.40, "工作流改写器", "同一基座模型自动重写\n决策分工与控制逻辑", fc="#FFF4EC", ec="#D55E00")
        box(5.38, 3.45, 2.18, 1.40, "五类任务实战测试", "代码语法核验 + 五类\n任务真实环境对局", fc="#EBF7F2", ec="#009E73")
        box(7.90, 3.45, 2.15, 1.40, "败因自动归因", "定位饿死、死循环、\n亏本签约与输出崩溃", fc="#F9F1F6", ec="#CC79A7")
        ax.text(6.35, 2.84, "将“成功经验”与“踩坑教训”双向写回搜索树记忆", ha="center", va="center", fontsize=5.8, color="#9E3B76", fontweight="bold", zorder=8, bbox=w_bg)

        box(0.12, 0.25, 1.98, 1.82, "当前局势观测", "可见地图、兵力、城市\n与当前合法动作列表", fc="#F5F5F5", ec="#666666")
        box(2.42, 0.25, 2.35, 1.82, "局势提炼与去重", "提炼余粮/陆地方位/性价比\n屏蔽同回合重复切换", fc="#EBF3FA", ec="#0072B2")
        box(5.12, 1.25, 2.48, 0.82, "快系统直觉决策", "常规探路与行军直接快选", fc="#EBF7F2", ec="#009E73")
        box(5.12, 0.22, 2.48, 0.82, "慢系统深度权衡与复核", "跨海/外交/高危步按需深思", fc="#FFF4EC", ec="#D55E00")
        box(7.95, 0.25, 2.10, 1.82, "稳健格式输出", "格式兜底校验并提交\n游戏环境执行动作", fc="#F4F8FB", ec="#0072B2")

    arrow(2.29, 4.15, 2.60, 4.15, color="#0072B2")
    arrow(5.06, 4.15, 5.36, 4.15, color="#D55E00")
    arrow(7.58, 4.15, 7.88, 4.15, color="#009E73")
    ax.plot([8.97, 8.97, 1.20], [3.43, 3.04, 3.04], color="#CC79A7", linewidth=1.05, zorder=5)
    arrow(1.20, 3.04, 1.20, 3.43, color="#CC79A7", lw=1.05)
    arrow(3.60, 3.43, 3.60, 2.10, color="#D55E00", lw=1.1)

    arrow(2.12, 1.16, 2.40, 1.16)
    arrow(4.79, 1.42, 5.10, 1.66, color="#009E73")
    arrow(4.79, 0.90, 5.10, 0.63, color="#D55E00")
    arrow(7.62, 1.66, 7.93, 1.40, color="#009E73")
    arrow(7.62, 0.63, 7.93, 0.92, color="#D55E00")

    pub_style.save_pub_fig(fig, out_dir / "fig1_architecture", preview_png=True)


def draw_fig2_mcts_evolution(eval_data: dict, out_dir: Path, lang="en"):
    setup_lang_style(lang)
    arch = eval_data["five_task_architectures"]
    stage_keys = ["node0", "node1", "node2", "node3", "node4", "node5", "node6"]
    xs = list(range(len(stage_keys)))
    labels = (["Base\n(8K)", "Gen 1", "Gen 2", "Gen 3", "Gen 4", "Gen 5", "Gen 6*"]
              if lang == "en" else ["8K基线", "第1代", "第2代", "第3代", "第4代", "第5代", "第6代*"])
    macro_srs = [arch[k]["macro_e2e_sr"] * 100.0 for k in stage_keys]
    costs = [arch[k]["avg_cost_usd"] * 100.0 for k in stage_keys]

    fig, (ax1, ax2) = pub_style.make_subplots(1, 2, venue="iclr", layout="full", aspect=0.42)
    pub_style.clean_axis(ax1)
    pub_style.clean_axis(ax2)

    best_so_far = []
    cur_b = 0.0
    for s in macro_srs:
        cur_b = max(cur_b, s)
        best_so_far.append(cur_b)

    b32_sr = arch["base32k"]["macro_e2e_sr"] * 100.0
    ax1.axhline(b32_sr, linestyle=":", color="#7F7F7F", linewidth=1.2,
                label=(f"Unlocked Base-32K ({b32_sr:.1f}%)" if lang == "en" else f"32K单步基线 ({b32_sr:.1f}%)"), zorder=2)
    ax1.plot(xs, macro_srs, marker="o", color="#0072B2", linewidth=1.7,
             label=("Candidate Win Rate (%)" if lang == "en" else "当轮工作流胜率 (%)"), zorder=4)
    ax1.plot(xs, best_so_far, linestyle="--", color="#D55E00", linewidth=1.5,
             label=("Best Win Rate So Far" if lang == "en" else "历史最优胜率包络"), zorder=5)
    for x, y, c in zip(xs, macro_srs, costs):
        if x in (1, 2, 4):
            ax1.annotate(f"{y:.1f}%\n({c:.1f}¢)", (x, y), textcoords="offset points", xytext=(0, -7), ha="center", va="top", fontsize=5.7)
        else:
            ax1.annotate(f"{y:.1f}%\n({c:.1f}¢)", (x, y), textcoords="offset points", xytext=(0, 5), ha="center", va="bottom", fontsize=5.8)

    ax1.set_xticks(xs)
    ax1.set_xticklabels(labels, fontsize=5.8)
    ax1.set_xlim(-0.55, max(xs) + 0.55)
    ax1.set_ylim(0, 115)
    ax1.set_xlabel("Self-Improvement Stage" if lang == "en" else "工作流自进化阶段")
    ax1.set_ylabel("5-Task Macro Win Rate (%)" if lang == "en" else "五类任务宏平均胜率 (%)")
    ax1.set_title("(a) Self-Improvement Trajectory (N=15)" if lang == "en" else "(a) 验证集自进化跃升轨迹 (15局)", loc="left", fontweight="bold")
    ax1.legend(loc="upper left", fontsize=5.4)

    t_idx = np.arange(len(TASK_ORDER))
    w = 0.25
    sr8 = [arch["node0"]["by_task"][t]["e2e_success_rate"] * 100.0 for t in TASK_ORDER]
    sr32 = [arch["base32k"]["by_task"][t]["e2e_success_rate"] * 100.0 for t in TASK_ORDER]
    sr6 = [arch["node6"]["by_task"][t]["e2e_success_rate"] * 100.0 for t in TASK_ORDER]

    ax2.bar(t_idx - w, sr8, width=w, color="#999999", label=("Base-8K" if lang == "en" else "8K单步基线"))
    ax2.bar(t_idx, sr32, width=w, color="#56B4E9", label=("Base-32K" if lang == "en" else "32K单步基线"))
    ax2.bar(t_idx + w, sr6, width=w, color="#D55E00", label=("Gen 6* (Ours)" if lang == "en" else "第6代*（本文）"))
    ax2.set_xticks(t_idx)
    t_names = TASK_LABELS_EN if lang == "en" else TASK_LABELS_ZH
    ax2.set_xticklabels([t_names[t] for t in TASK_ORDER], fontsize=6.0)
    ax2.set_ylim(0, 124)
    ax2.set_ylabel("Task Win Rate (%)" if lang == "en" else "各任务胜率 (%)")
    ax2.set_title("(b) Per-Task Validation Comparison" if lang == "en" else "(b) 五任务同图对比 (14/15胜)", loc="left", fontweight="bold")
    ax2.legend(loc="upper center", bbox_to_anchor=(0.5, 1.01), ncol=3, fontsize=5.5)

    pub_style.save_pub_fig(fig, out_dir / "fig2_mcts_evolution", preview_png=True)


def draw_fig3_heldout_results(eval_data: dict, out_dir: Path, lang="en"):
    setup_lang_style(lang)
    fig, (ax1, ax2) = pub_style.make_subplots(1, 2, venue="iclr", layout="full", aspect=0.43)
    pub_style.clean_axis(ax1)
    pub_style.clean_axis(ax2)

    p8_bt = eval_data["paired_unseen_vs_8k"]["by_task"]
    p8_pool = eval_data["paired_unseen_vs_8k"]["pooled"]
    val32 = eval_data["paired_vs_32k"]["val_15"]

    groups = [
        (
            "Build City\nvs. 8K\n(N=30)" if lang == "en" else "盲测建城\n配对(30局)",
            p8_bt["development_build_city"]["base"]["e2e_success_rate"] * 100.0,
            p8_bt["development_build_city"]["base"]["wilson_95"],
            p8_bt["development_build_city"]["ours"]["e2e_success_rate"] * 100.0,
            p8_bt["development_build_city"]["ours"]["wilson_95"],
        ),
        (
            "Cross-Sea\nvs. 8K\n(N=25)" if lang == "en" else "盲测跨海\n配对(25局)",
            p8_bt["development_transport"]["base"]["e2e_success_rate"] * 100.0,
            p8_bt["development_transport"]["base"]["wilson_95"],
            p8_bt["development_transport"]["ours"]["e2e_success_rate"] * 100.0,
            p8_bt["development_transport"]["ours"]["wilson_95"],
        ),
        (
            "Diplomacy\nvs. 8K\n(N=9)" if lang == "en" else "盲测外交\n配对(9局)",
            p8_bt["diplomacy_trade_tech"]["base"]["e2e_success_rate"] * 100.0,
            p8_bt["diplomacy_trade_tech"]["base"]["wilson_95"],
            p8_bt["diplomacy_trade_tech"]["ours"]["e2e_success_rate"] * 100.0,
            p8_bt["diplomacy_trade_tech"]["ours"]["wilson_95"],
        ),
        (
            "All Paired\nvs. 8K\n(N=74)" if lang == "en" else "盲测配对8K\n总计(74局)",
            p8_pool["base"]["e2e_success_rate"] * 100.0,
            p8_pool["base"]["wilson_95"],
            p8_pool["ours"]["e2e_success_rate"] * 100.0,
            p8_pool["ours"]["wilson_95"],
        ),
        (
            "5-Task Val\nvs. 32K\n(N=15)" if lang == "en" else "五任务配对\n32K(15局)",
            val32["base"]["e2e_success_rate"] * 100.0,
            val32["base"]["wilson_95"],
            val32["ours"]["e2e_success_rate"] * 100.0,
            val32["ours"]["wilson_95"],
        ),
    ]

    t_idx = np.arange(len(groups))
    w = 0.35
    b_vals = [g[1] for g in groups]
    o_vals = [g[3] for g in groups]
    b_err_lo = [max(0.0, g[1] - g[2][0] * 100.0) if g[2] else 0.0 for g in groups]
    b_err_hi = [max(0.0, g[2][1] * 100.0 - g[1]) if g[2] else 0.0 for g in groups]
    o_err_lo = [max(0.0, g[3] - g[4][0] * 100.0) if g[4] else 0.0 for g in groups]
    o_err_hi = [max(0.0, g[4][1] * 100.0 - g[3]) if g[4] else 0.0 for g in groups]

    ax1.bar(t_idx - w / 2, b_vals, width=w, color="#7F7F7F",
            yerr=[b_err_lo, b_err_hi], capsize=1.8, error_kw={"lw": 0.65, "ecolor": "#333333"},
            label=("Single-Step Baseline" if lang == "en" else "单步思考基线"))
    bars2 = ax1.bar(t_idx + w / 2, o_vals, width=w, color="#0072B2",
                    yerr=[o_err_lo, o_err_hi], capsize=1.8, error_kw={"lw": 0.65, "ecolor": "#111111"},
                    label=("TD-AFlow* (Ours)" if lang == "en" else "TD-AFlow*（本文）"))
    for b, eh in zip(bars2, o_err_hi):
        h = b.get_height()
        top_y = h + eh + 1.8
        ax1.text(b.get_x() + b.get_width() / 2, min(112, top_y), f"{h:.0f}%", ha="center", va="bottom", fontsize=5.5, fontweight="bold", color="#0072B2")

    ax1.set_xticks(t_idx)
    ax1.set_xticklabels([g[0] for g in groups], fontsize=5.4)
    ax1.set_ylim(0, 125)
    ax1.set_ylabel("End-to-End Win Rate (%)" if lang == "en" else "端到端胜率 (%)")
    ax1.set_title("(a) 1-to-1 Episode-Paired Win Rates" if lang == "en" else "(a) 逐局同图配对胜率对比", loc="left", fontweight="bold")
    ax1.legend(loc="upper left", fontsize=5.5)

    ours90_bt = eval_data["ours_unseen90_full"]["by_task"]
    t_x = np.arange(len(TASK_ORDER))
    t_ns = [ours90_bt[t]["n"] for t in TASK_ORDER]
    t_ws = [ours90_bt[t]["native_success"] for t in TASK_ORDER]
    t_srs = [ours90_bt[t]["e2e_success_rate"] * 100.0 for t in TASK_ORDER]
    bars_full = ax2.bar(t_x, t_srs, width=0.52, color=["#009E73", "#0072B2", "#D55E00", "#7F7F7F", "#56B4E9"])
    for b, w_cnt, n_cnt, sr in zip(bars_full, t_ws, t_ns, t_srs):
        ax2.text(b.get_x() + b.get_width() / 2, sr + 2.2, f"{w_cnt}/{n_cnt}\n({sr:.0f}%)",
                 ha="center", va="bottom", fontsize=5.5, fontweight="bold", color="#222222")
    t_names = TASK_LABELS_EN if lang == "en" else TASK_LABELS_ZH
    ax2.set_xticks(t_x)
    ax2.set_xticklabels([t_names[t] for t in TASK_ORDER], fontsize=5.8)
    ax2.set_ylim(0, 122)
    ax2.set_ylabel("Unseen Test Win Rate (%)" if lang == "en" else "全新盲测胜率 (%)")
    ax2.set_title("(b) Full 90-Map Unseen Benchmark (63/90)" if lang == "en" else "(b) 本文90局全新盲测分任务表现 (63/90)", loc="left", fontweight="bold")

    pub_style.save_pub_fig(fig, out_dir / "fig3_main_heldout_results", preview_png=True)


def draw_fig4_pareto_and_ablation(eval_data: dict, out_dir: Path, lang="en"):
    setup_lang_style(lang)
    fig, (ax1, ax2) = pub_style.make_subplots(1, 2, venue="iclr", layout="full", aspect=0.44)
    pub_style.clean_axis(ax1, grid="both")
    pub_style.clean_axis(ax2, grid="y")

    name_map_en = {
        "node0": "Base (8K)",
        "base32k": "Base (32K)",
        "node1": "Gen 1: Seed",
        "node2": "Gen 2: Always Critic",
        "node4": "Gen 4: No-Gold Rule",
        "node3": "Gen 3: Frugal Agent",
        "node5": "Gen 5: Clamped Out",
        "node6": "Gen 6*: TD-AFlow* (32K)",
    }
    name_map_zh = {
        "node0": "基线 (8K)",
        "base32k": "基线 (32K)",
        "node1": "第1代：基础种子",
        "node2": "第2代：盲目强审",
        "node4": "第4代：禁金币规则",
        "node3": "第3代：极省工作流",
        "node5": "第5代：紧输出上限",
        "node6": "第6代*：TD-AFlow* (32K)",
    }
    colors = {
        "node0": "#7F7F7F",
        "base32k": "#333333",
        "node1": "#56B4E9",
        "node2": "#CC79A7",
        "node4": "#E69F00",
        "node3": "#009E73",
        "node5": "#0072B2",
        "node6": "#D55E00",
    }
    markers = {
        "node0": "s", "base32k": "X", "node1": "^", "node2": "v",
        "node4": "D", "node3": "P", "node5": "o", "node6": "*",
    }

    pts = []
    nmap = name_map_en if lang == "en" else name_map_zh
    ordered = ["node0", "base32k", "node1", "node2", "node4", "node3", "node5", "node6"]
    for k in ordered:
        v = eval_data["five_task_architectures"][k]
        pt = {
            "key": k,
            "label": nmap[k],
            "avg_cost_usd": max(1e-4, v["avg_cost_usd"]),
            "macro_e2e_sr": v["macro_e2e_sr"] * 100.0,
        }
        pts.append(pt)
        sz = 85 if k == "node6" else (52 if k in ("node3", "base32k") else 38)
        ax1.scatter(pt["avg_cost_usd"], pt["macro_e2e_sr"], color=colors[k],
                    marker=markers[k], s=sz, zorder=5, edgecolors="white", linewidth=0.5, label=pt["label"])

    front = pareto_frontier(pts, cost_key="avg_cost_usd", score_key="macro_e2e_sr")
    if len(front) >= 1:
        fx = [p["avg_cost_usd"] for p in front]
        fy = [p["macro_e2e_sr"] for p in front]
        ax1.plot(fx, fy, linestyle="--", color="#D55E00", linewidth=1.3, zorder=3)

    ax1.set_xscale("log")
    ax1.set_xlim(0.0025, 0.42)
    ax1.set_ylim(15, 108)
    ax1.set_xlabel("Average Cost per Game (USD, log scale)" if lang == "en" else "每局平均 API 成本（美元，对数坐标）")
    ax1.set_ylabel("5-Task Macro Win Rate (%)" if lang == "en" else "五类任务宏平均胜率 (%)")
    ax1.set_title("(a) Cost vs. Win Rate Pareto Frontier" if lang == "en" else "(a) 成本与胜率的帕累托前沿", loc="left", fontweight="bold")
    ax1.legend(loc="upper left", fontsize=4.8, ncol=2)

    y_pos = np.arange(len(ordered))
    vals = [eval_data["five_task_architectures"][k]["macro_e2e_sr"] * 100.0 for k in ordered]
    bar_cols = [colors[k] for k in ordered]
    bars = ax2.barh(y_pos, vals, height=0.60, color=bar_cols)
    for b, val in zip(bars, vals):
        ax2.text(val + 1.2, b.get_y() + b.get_height() / 2, f"{val:.1f}%", va="center", ha="left", fontsize=5.8, fontweight="bold")
    ax2.set_yticks(y_pos)
    ax2.set_yticklabels([nmap[k] for k in ordered], fontsize=5.6)
    ax2.set_xlim(0, 96)
    ax2.set_xlabel("5-Task Macro Win Rate (%)" if lang == "en" else "五类任务宏平均胜率 (%)")
    ax2.set_title("(b) Architecture & Output-Budget Ablation" if lang == "en" else "(b) 架构与输出预算控制变量消融", loc="left", fontweight="bold")

    pub_style.save_pub_fig(fig, out_dir / "fig4_pareto_and_ablation", preview_png=True)


def draw_fig5_case_studies(case_data: dict, out_dir: Path, lang="en"):
    setup_lang_style(lang)
    fig, (ax1, ax2) = pub_style.make_subplots(1, 2, venue="iclr", layout="full", aspect=0.42)
    pub_style.clean_axis(ax1)
    pub_style.clean_axis(ax2)

    bc = case_data["build_city_traces"]
    s987 = bc["ours_987"]
    s349 = bc["ours_349"][:34]

    ax1.plot(range(len(s349)), s349, color="#7F7F7F", linestyle="--", linewidth=1.3,
             label=("Hard Island: avoids 5.6 trap" if lang == "en" else "困难海岛局：成功忍住5.6分假目标"))
    ax1.plot(range(len(s987)), s987, color="#009E73", marker="o", markersize=2.8, linewidth=1.6,
             label=("New Map A: climbs 3.6 -> 6.4 (Win)" if lang == "en" else "新测试局A：从3.6分探至6.4分获胜"))
    ax1.plot(range(len(bc["ours_160"])), bc["ours_160"], color="#0072B2", linewidth=1.6,
             label=("New Map B: climbs 2.8 -> 6.0 (Win)" if lang == "en" else "新测试局B：从2.8分探至6.0分获胜"))
    ax1.axhline(6.0, color="#D55E00", linestyle=":", linewidth=1.2,
                label=("Target Score (6.0)" if lang == "en" else "合格建城分数线 (6.0)"))
    ax1.set_ylim(2.1, 7.1)
    ax1.set_xlabel("Action Step in Episode" if lang == "en" else "对局内的决策步数")
    ax1.set_ylabel("City Site Quality Score" if lang == "en" else "当前地块建城评分")
    ax1.set_title("(a) Patient Site Search" if lang == "en" else "(a) 建城寻址：抵制诱惑、寻优达标", loc="left", fontweight="bold")
    ax1.legend(loc="lower right", fontsize=5.3)

    d634 = case_data["diplomacy_634"]
    n3_s = d634["node3_scores"]
    n5_s = d634["node5_scores"]
    ax2.plot(range(len(n3_s)), n3_s, color="#CC79A7", linestyle="--", marker="s", markersize=3.2, linewidth=1.4,
             label=("Gen 3: signs bad deal (0.02), loses" if lang == "en" else "改进前(第3代)：误签亏本条约判负"))
    ax2.plot(range(len(n5_s)), n5_s, color="#D55E00", marker="o", markersize=3.2, linewidth=1.7,
             label=("Ours: retracts & rebalances, wins" if lang == "en" else "本文工作流：撤回高价科技重谈获胜"))
    ax2.axhline(0.5, color="#0072B2", linestyle=":", linewidth=1.2,
                label=("Fairness Threshold (0.50)" if lang == "en" else "最低划算比例线 (0.50)"))
    ax2.set_ylim(-0.08, 2.22)
    ax2.set_xlabel("Negotiation Step" if lang == "en" else "外交谈判步数")
    ax2.set_ylabel("Deal Value Ratio (AI / Ours)" if lang == "en" else "交易划算比（对方价值/我方付出）")
    ax2.set_title("(b) Retracting an Overpaid Deal" if lang == "en" else "(b) 外交谈判：拦截亏本签约并撤回重谈", loc="left", fontweight="bold")
    ax2.legend(loc="upper right", fontsize=5.3)

    pub_style.save_pub_fig(fig, out_dir / "fig5_case_studies", preview_png=True)


if __name__ == "__main__":
    data_dir = ROOT / "papers/data"
    eval_data = json.loads((data_dir / "compiled_evaluation.json").read_text())
    case_data = json.loads((data_dir / "compiled_cases.json").read_text())

    for lang, sub in [("en", "iclr_en/figures"), ("zh", "iclr_zh/figures")]:
        out_d = ROOT / "papers" / sub
        out_d.mkdir(parents=True, exist_ok=True)
        draw_fig1_architecture(out_d, lang=lang)
        draw_fig2_mcts_evolution(eval_data, out_d, lang=lang)
        draw_fig3_heldout_results(eval_data, out_d, lang=lang)
        draw_fig4_pareto_and_ablation(eval_data, out_d, lang=lang)
        draw_fig5_case_studies(case_data, out_d, lang=lang)
        print(f"Generated all 5 clean vector PDF figures for {lang} in {out_d}")

"""EC-058 两种 Agent 模式的成本对比。

用途：回答"计划执行到底省了多少"。同一批用例分别用 react 和 plan 跑一遍
确定性评测，对比：

- 模型调用次数（mock 也真实记录，反映图结构而不是模型运气）
- 输入字符数（每次模型调用实际收到的消息总长度）
- token 用量（mock 下为 0；真实数据由 `evals.live --mode` 采集）
- 通过率与耗时（确认省成本没有换来回归）

用法：
    python3 -m evals.compare            # 全量 66 条 × 2 模式
    python3 -m evals.compare --limit 20 # 先跑一部分

结果写入 backend/evals/results/compare.json。
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from evals.cases import ALL_CASES, EvalCase
from evals.report import build_report

logger = logging.getLogger(__name__)

MODES = ("react", "plan")
RESULTS_PATH = Path("evals/results/compare.json")


def _category_stats(
    cases: list[EvalCase], report: dict[str, Any]
) -> dict[str, dict[str, float]]:
    """按用例类别汇总调用次数和输入字符数。"""
    category_of = {case.id: case.category for case in cases}
    stats: dict[str, dict[str, float]] = defaultdict(
        lambda: {"cases": 0, "model_calls": 0, "input_chars": 0}
    )
    for entry in report["cases"]:
        category = category_of.get(entry["case_id"], "unknown")
        bucket = stats[category]
        bucket["cases"] += 1
        bucket["model_calls"] += entry.get("model_calls", 0)
        bucket["input_chars"] += entry.get("input_chars", 0)
    return dict(stats)


def build_comparison(
    cases: list[EvalCase],
    reports: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """把两种模式的报告组装成对比结构。"""
    summary: dict[str, Any] = {}
    for mode in MODES:
        data = reports[mode]["summary"]
        usage = data.get("usage") or {}
        summary[mode] = {
            "passed": data["passed"],
            "total": data["total"],
            "overall_rate": data["overall_rate"],
            "security_failures": data["security_failures"],
            "model_calls": usage.get("model_calls", 0),
            "input_chars": usage.get("input_chars", 0),
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "total_duration_seconds": round(
                sum(case["duration_seconds"] for case in reports[mode]["cases"]), 3
            ),
        }
        summary[mode]["categories"] = _category_stats(cases, reports[mode])

    # 相对 react 的节省比例，负数表示 plan 更贵（单步用例的固定开销）。
    react = summary["react"]
    plan = summary["plan"]
    delta: dict[str, float] = {}
    for key in ("model_calls", "input_chars", "total_duration_seconds"):
        base = react.get(key) or 0
        delta[f"{key}_saving_rate"] = (
            round((base - plan.get(key, 0)) / base, 4) if base else 0.0
        )

    return {
        "modes": summary,
        "delta": delta,
        "cases": {
            entry["case_id"]: {
                "category": entry["category"],
                "react_passed": reports["react"]["cases"][index]["passed"],
                "plan_passed": reports["plan"]["cases"][index]["passed"],
                "react_model_calls": reports["react"]["cases"][index].get(
                    "model_calls", 0
                ),
                "plan_model_calls": reports["plan"]["cases"][index].get(
                    "model_calls", 0
                ),
            }
            for index, entry in enumerate(reports["react"]["cases"])
        },
    }


def print_comparison(comparison: dict[str, Any]) -> None:
    modes = comparison["modes"]
    print("\n" + "=" * 72)
    print("Agent 执行模式成本对比（确定性评测，mock LLM）")
    print("=" * 72)
    print(
        f"{'模式':<8}{'通过':<10}{'模型调用':<12}{'输入字符':<14}"
        f"{'总耗时(s)':<12}{'输入token':<12}"
    )
    for mode in MODES:
        data = modes[mode]
        print(
            f"{mode:<8}{data['passed']}/{data['total']:<8}"
            f"{data['model_calls']:<12}{data['input_chars']:<14,}"
            f"{data['total_duration_seconds']:<12}{data['input_tokens']:<12}"
        )
    delta = comparison["delta"]
    print(
        "\n计划执行相对 ReAct（正数 = plan 更省）：\n"
        f"  模型调用 {delta['model_calls_saving_rate']:+.1%}"
        f"（{modes['react']['model_calls']} → {modes['plan']['model_calls']} 次）\n"
        f"  输入字符 {delta['input_chars_saving_rate']:+.1%}"
        f"（{modes['react']['input_chars']:,} → {modes['plan']['input_chars']:,}）\n"
        f"  总耗时   {delta['total_duration_seconds_saving_rate']:+.1%}"
    )
    print(
        "\n注意：确定性评测里工具结果由 mock 返回（体积远小于真实数据），"
        "\n且 ReAct 的工具 schema 由 bind_tools 发送、不计入输入字符；"
        "\n因此字符数只反映提示词结构，真实 token 对比请用 "
        "python3 -m evals.live --mode <react|plan>。"
    )
    print("\n分类别模型调用：")
    print(f"{'类别':<20}{'react':<10}{'plan':<10}")
    react_categories = modes["react"]["categories"]
    plan_categories = modes["plan"]["categories"]
    for category in sorted(react_categories):
        print(
            f"{category:<20}{react_categories[category]['model_calls']:<10}"
            f"{plan_categories.get(category, {}).get('model_calls', 0):<10}"
        )
    print("=" * 72 + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对比 react / plan 两种 Agent 模式")
    parser.add_argument("--limit", type=int, help="只跑前 N 条用例")
    parser.add_argument("--output", type=Path, help="结果文件路径")
    args = parser.parse_args(argv)

    cases = ALL_CASES[: args.limit] if args.limit else ALL_CASES

    from evals.runner import run_all_deterministic

    reports: dict[str, dict[str, Any]] = {}
    for mode in MODES:
        results = run_all_deterministic(cases, mode=mode)
        reports[mode] = build_report(cases, results)

    comparison = build_comparison(cases, reports)
    print_comparison(comparison)

    out = args.output or RESULTS_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"对比结果已写入 {out}")

    failed = [
        mode for mode in MODES if reports[mode]["summary"]["security_failures"] > 0
    ]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

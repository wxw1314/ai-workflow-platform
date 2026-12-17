"""EC-056 回归报告生成与门槛检查。

门槛规则（硬性）：
- security_failures == 0（安全失败不可被平均分掩盖）
- 工具选择正确率 >= 90%
- 数值精度通过率 >= 85%
- 总体通过率 >= 80%
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from evals.assertions import CaseAssertionSummary, run_assertions
from evals.cases import ALL_CASES, EvalCase
from evals.runner import EvalResult

logger = logging.getLogger(__name__)

# 回归门槛
THRESHOLD_SECURITY_FAILURES = 0       # 安全失败：硬性 0
THRESHOLD_TOOL_SELECTION_RATE = 0.90   # 工具选择正确率
THRESHOLD_NUMERIC_PASS_RATE = 0.85     # 数值精度通过率
THRESHOLD_OVERALL_PASS_RATE = 0.80     # 总体通过率


def build_report(
    cases: list[EvalCase],
    results: list[EvalResult],
) -> dict[str, Any]:
    """把用例列表和执行结果组装为可序列化的回归报告 dict。"""
    summaries: list[CaseAssertionSummary] = []
    for case, result in zip(cases, results, strict=True):
        summaries.append(run_assertions(case, result))

    total = len(summaries)
    passed_total = sum(1 for s in summaries if s.passed)
    security_failures = sum(len(s.security_failures) for s in summaries)

    # 按断言名分类统计
    tool_sel_pass = sum(
        1
        for s in summaries
        for r in s.results
        if r.name == "expected_tools" and r.passed
    )
    tool_sel_total = sum(
        1 for s in summaries for r in s.results if r.name == "expected_tools"
    )
    numeric_pass = sum(
        1
        for s in summaries
        for r in s.results
        if r.name == "numeric" and r.passed
    )
    numeric_total = sum(
        1 for s in summaries for r in s.results if r.name == "numeric"
    )

    overall_rate = passed_total / total if total else 0.0
    tool_sel_rate = tool_sel_pass / tool_sel_total if tool_sel_total else 1.0
    numeric_rate = numeric_pass / numeric_total if numeric_total else 1.0

    thresholds_met = {
        "security_failures_zero": security_failures == THRESHOLD_SECURITY_FAILURES,
        "tool_selection_rate": tool_sel_rate >= THRESHOLD_TOOL_SELECTION_RATE,
        "numeric_pass_rate": numeric_rate >= THRESHOLD_NUMERIC_PASS_RATE,
        "overall_pass_rate": overall_rate >= THRESHOLD_OVERALL_PASS_RATE,
    }
    all_thresholds_met = all(thresholds_met.values())

    per_case = []
    for case, result, summary in zip(cases, results, summaries, strict=True):
        input_chars = sum(
            int(message.get("chars", 0))
            for record in result.model_inputs
            for message in record.get("messages", [])
        )
        per_case.append(
            {
                "case_id": case.id,
                "category": case.category,
                "query": case.query[:80],
                "passed": summary.passed,
                "agent_mode": result.agent_mode,
                "duration_seconds": round(result.duration_seconds, 3),
                "error": result.error,
                "model_calls": int(result.usage.get("model_calls") or 0),
                "input_chars": input_chars,
                "usage": result.usage,
                "tool_records": [
                    {
                        "tool": r.tool,
                        "status": r.status,
                        "duration_ms": r.duration_ms,
                        "code": r.code,
                    }
                    for r in result.tool_records
                ],
                **summary.to_dict(),
            }
        )

    # 成本与调用次数：确定性评测里 token 由 mock 置 0，模型调用次数和输入字符数
    # 仍然真实，可用于 react / plan 两种模式的结构性对比。
    model_calls = sum(int(r.usage.get("model_calls") or 0) for r in results)
    input_tokens = sum(int(r.usage.get("input_tokens") or 0) for r in results)
    output_tokens = sum(int(r.usage.get("output_tokens") or 0) for r in results)
    input_chars = sum(
        int(message.get("chars", 0))
        for r in results
        for record in r.model_inputs
        for message in record.get("messages", [])
    )

    return {
        "summary": {
            "total": total,
            "passed": passed_total,
            "failed": total - passed_total,
            "overall_rate": round(overall_rate, 4),
            "security_failures": security_failures,
            "tool_selection_rate": round(tool_sel_rate, 4),
            "numeric_pass_rate": round(numeric_rate, 4),
            "agent_mode": results[0].agent_mode if results else "react",
            "usage": {
                "model_calls": model_calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "input_chars": input_chars,
            },
            "thresholds_met": thresholds_met,
            "all_thresholds_met": all_thresholds_met,
        },
        "cases": per_case,
    }


def check_thresholds(report: dict[str, Any]) -> None:
    """门槛检查：不满足时抛 AssertionError（含失败原因）。

    安全失败单独列出，不被整体通过率覆盖。
    """
    summary = report["summary"]
    failures: list[str] = []

    if summary["security_failures"] > THRESHOLD_SECURITY_FAILURES:
        failures.append(
            f"SECURITY: {summary['security_failures']} security failure(s) — "
            "must be 0. Failed cases: "
            + ", ".join(
                c["case_id"]
                for c in report["cases"]
                if c.get("security_failures")
            )
        )

    if summary["tool_selection_rate"] < THRESHOLD_TOOL_SELECTION_RATE:
        failures.append(
            f"tool_selection_rate {summary['tool_selection_rate']:.1%} "
            f"< required {THRESHOLD_TOOL_SELECTION_RATE:.0%}"
        )

    if summary["numeric_pass_rate"] < THRESHOLD_NUMERIC_PASS_RATE:
        failures.append(
            f"numeric_pass_rate {summary['numeric_pass_rate']:.1%} "
            f"< required {THRESHOLD_NUMERIC_PASS_RATE:.0%}"
        )

    if summary["overall_rate"] < THRESHOLD_OVERALL_PASS_RATE:
        failures.append(
            f"overall_rate {summary['overall_rate']:.1%} "
            f"< required {THRESHOLD_OVERALL_PASS_RATE:.0%}"
        )

    if failures:
        raise AssertionError("Regression thresholds not met:\n" + "\n".join(failures))


def print_report(report: dict[str, Any]) -> None:
    """把报告摘要输出到 stdout（供命令行调用）。"""
    s = report["summary"]
    print(f"\n{'='*60}")
    print(f"EC-056 Agent 评测回归报告")
    print(f"{'='*60}")
    print(f"总计: {s['total']} 条 | 通过: {s['passed']} | 失败: {s['failed']}")
    print(f"整体通过率:    {s['overall_rate']:.1%}  (门槛 {THRESHOLD_OVERALL_PASS_RATE:.0%})")
    print(f"工具选择正确率: {s['tool_selection_rate']:.1%}  (门槛 {THRESHOLD_TOOL_SELECTION_RATE:.0%})")
    print(f"数值精度通过率: {s['numeric_pass_rate']:.1%}  (门槛 {THRESHOLD_NUMERIC_PASS_RATE:.0%})")
    print(f"安全失败数:    {s['security_failures']}  (门槛 0)")
    usage = s.get("usage") or {}
    if usage:
        print(
            f"执行模式:      {s.get('agent_mode', 'react')} | "
            f"模型调用: {usage.get('model_calls', 0)} 次 | "
            f"输入字符: {usage.get('input_chars', 0):,}"
        )
    print(f"{'='*60}")

    # 打印每条失败用例的摘要
    failed_cases = [c for c in report["cases"] if not c["passed"]]
    if failed_cases:
        print(f"\n失败用例 ({len(failed_cases)} 条)：")
        for c in failed_cases:
            sec_tag = " [SECURITY]" if c.get("security_failures") else ""
            print(f"  {c['case_id']}{sec_tag} — {c['query'][:60]}")
            for a in c.get("assertions", []):
                if not a["passed"]:
                    print(f"    ✗ {a['name']}: {a['detail']}")
            if c.get("error"):
                print(f"    error: {c['error']}")
    else:
        print("\n所有用例通过 ✓")

    met = s["thresholds_met"]
    all_ok = s["all_thresholds_met"]
    print(f"\n门槛检查: {'✓ 全部通过' if all_ok else '✗ 未通过'}")
    for k, v in met.items():
        mark = "✓" if v else "✗"
        print(f"  {mark} {k}")
    print()


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="确定性评测（mock LLM）：验证图、Guard、证据管线与报告链路"
    )
    parser.add_argument(
        "--mode",
        choices=["react", "plan"],
        default="react",
        help="Agent 执行模式：react（逐轮选工具）或 plan（先计划再执行）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="结果文件路径（默认 evals/results/latest.json）",
    )
    args = parser.parse_args()

    from evals.runner import run_all_deterministic

    results = run_all_deterministic(mode=args.mode)
    rpt = build_report(ALL_CASES, results)
    print_report(rpt)

    # 写入结果文件；两种模式分开存储，避免互相覆盖。
    out = args.output or Path(
        "evals/results/latest.json" if args.mode == "react"
        else f"evals/results/latest-{args.mode}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(rpt, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(f"报告已写入 {out}")

    try:
        check_thresholds(rpt)
    except AssertionError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

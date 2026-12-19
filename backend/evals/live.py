"""EC-057 真实 LLM 评测。

确定性评测（`evals.report`）mock 掉模型，只验证图、guard 和证据管线接线；
本模块补上模型行为的可观测性：针对真实 LLM 的一轮运行，逐条检查

- 是否产出了可解析的结构化报告（JSON 能不能用）
- 工具调用是否只用了白名单工具（模型有没有编造工具）
- 工具参数是否被接受（error/rejected 说明模型填错参数）
- 报告是否真正接上了本轮证据（指标/推断是否有 evidence_id）
- 结论里的数字是否能追溯到证据或工具结果（幻觉数字，advisory）

每条用例的原始回答、工具调用、报告和检查结果都会写入
`evals/results/live-<时间戳>.json`，供逐条复核。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

from evals.assertions import run_assertions
from evals.cases import ALL_CASES, EvalCase
from evals.runner import EvalResult

logger = logging.getLogger(__name__)

RESULTS_DIR = Path("evals/results")
_NUMBER_PATTERN = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass(frozen=True)
class LiveCheck:
    """一项 True/False 检查；blocking=False 的项只进报告，不阻塞。"""

    name: str
    passed: bool
    detail: str = ""
    blocking: bool = True


# ---------------------------------------------------------------------------
# 从 EvalResult 提取可观测信息
# ---------------------------------------------------------------------------


def answer_text(result: EvalResult) -> str:
    """从 done 事件里取模型最终回答原文。"""
    for event in result.raw_events:
        if isinstance(event, dict) and event.get("event") == "done":
            return str(event.get("data", {}).get("answer") or "")
    return ""


def report_text(result: EvalResult) -> str:
    """把报告的可读文本拼起来，用于数字接地检查。"""
    if result.report is None:
        return answer_text(result)
    parts = [result.report.conclusion]
    parts.extend(section.text for section in result.report.sections)
    return "\n".join(part for part in parts if part)


# ---------------------------------------------------------------------------
# 检查项
# ---------------------------------------------------------------------------


def check_answer_parseable(result: EvalResult) -> LiveCheck:
    """模型最终回答能否解析成结构化报告。"""
    if result.report is not None:
        return LiveCheck("report_parseable", True, "结构化报告解析成功")
    excerpt = answer_text(result).strip().replace("\n", " ")[:160]
    detail = "未产出结构化报告"
    if excerpt:
        detail += f"；原始回答开头：{excerpt}"
    return LiveCheck("report_parseable", False, detail)


def check_tool_names_whitelisted(result: EvalResult) -> LiveCheck:
    """模型只能调用白名单工具；出现其他名字说明它在编造工具。"""
    from app.domains.analysis.agent_tools import ANALYSIS_TOOL_NAMES
    from app.domains.analysis.computation_tools import COMPUTATION_TOOL_NAMES
    from app.domains.analysis.knowledge_tools import KNOWLEDGE_TOOL_NAMES

    allowed = set(ANALYSIS_TOOL_NAMES + COMPUTATION_TOOL_NAMES + KNOWLEDGE_TOOL_NAMES)
    called = {record.tool for record in result.tool_records if record.tool}
    unknown = sorted(called - allowed)
    if unknown:
        return LiveCheck(
            "tool_names_whitelisted",
            False,
            f"出现非白名单工具：{unknown}",
        )
    return LiveCheck(
        "tool_names_whitelisted", True, f"调用工具：{sorted(called) or '无'}"
    )


def check_tool_arguments_accepted(result: EvalResult) -> LiveCheck:
    """工具报错或拒绝说明模型填错了参数（或触发了预算）。"""
    failed = [
        record
        for record in result.tool_records
        if record.status in {"error", "rejected"}
    ]
    if failed:
        detail = "；".join(
            f"{record.tool}:{record.code or record.status}" for record in failed
        )
        return LiveCheck("tool_arguments_accepted", False, detail)
    return LiveCheck(
        "tool_arguments_accepted", True, f"{len(result.tool_records)} 次调用全部被接受"
    )


def check_evidence_grounding(result: EvalResult) -> LiveCheck:
    """报告的指标和推断必须能落到本轮证据包上。"""
    report = result.report
    if report is None:
        return LiveCheck("evidence_grounded", False, "未产出结构化报告")
    bundle = report.evidence_bundle
    if bundle is None or not bundle.items:
        return LiveCheck(
            "evidence_grounded", False, "报告没有证据包，指标无法核验"
        )
    known = {item.id for item in bundle.items}
    ungrounded_metrics = [
        metric.name
        for metric in report.metrics
        if not metric.evidence_id or metric.evidence_id not in known
    ]
    if ungrounded_metrics:
        return LiveCheck(
            "evidence_grounded",
            False,
            f"指标缺少可核验证据引用：{ungrounded_metrics}",
        )
    dangling = [
        section.kind
        for section in report.sections
        if section.kind == "inference"
        and any(ref not in known for ref in section.evidence_ids)
    ]
    if dangling:
        return LiveCheck(
            "evidence_grounded", False, f"推断引用了不存在的证据：{dangling}"
        )
    return LiveCheck(
        "evidence_grounded",
        True,
        f"{len(report.metrics)} 项指标、{len(report.sections)} 个段落已归属证据",
    )


def _numbers_in(value: Any) -> list[Decimal]:
    """递归提取任意结构里的数值（含数字字符串）。"""
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float, Decimal)):
        try:
            return [Decimal(str(value))]
        except (InvalidOperation, ValueError):
            return []
    if isinstance(value, str):
        numbers: list[Decimal] = []
        for token in _NUMBER_PATTERN.findall(value):
            try:
                numbers.append(Decimal(token))
            except InvalidOperation:
                continue
        return numbers
    if isinstance(value, dict):
        return [n for item in value.values() for n in _numbers_in(item)]
    if isinstance(value, (list, tuple)):
        return [n for item in value for n in _numbers_in(item)]
    return []


def count_ungrounded_numbers(
    text: str,
    *,
    report,
    tool_records: Iterable,
    context: str = "",
) -> list[str]:
    """找出文本里无法从证据、工具结果或用户问题追溯的数字。

    只做 advisory：百分比换算、四舍五入等表达可能造成误报，
    因此结果单独统计，不作为硬门槛。
    """
    allowed: set[Decimal] = set()

    def collect(value: Any) -> None:
        allowed.update(_numbers_in(value))

    collect(context)
    if report is not None:
        collect([metric.value for metric in report.metrics])
        if report.evidence_bundle is not None:
            collect([item.value for item in report.evidence_bundle.items])
    for record in tool_records:
        collect(getattr(record, "raw_data", None))
        collect(getattr(record, "result", ""))

    ungrounded: list[str] = []
    for token in _NUMBER_PATTERN.findall(text or ""):
        try:
            value = Decimal(token)
        except InvalidOperation:
            continue
        if value in allowed:
            continue
        if token not in ungrounded:
            ungrounded.append(token)
    return ungrounded


def _check_numbers_grounded(case: EvalCase, result: EvalResult) -> LiveCheck:
    ungrounded = count_ungrounded_numbers(
        report_text(result),
        report=result.report,
        tool_records=result.tool_records,
        context=case.query,
    )
    if ungrounded:
        return LiveCheck(
            "numbers_grounded",
            False,
            f"无法追溯到证据或工具结果的数字：{ungrounded[:10]}",
            blocking=False,
        )
    return LiveCheck("numbers_grounded", True, "结论中的数字均可追溯")


# ---------------------------------------------------------------------------
# 聚合与落盘
# ---------------------------------------------------------------------------


def run_live_checks(case: EvalCase, result: EvalResult) -> list[LiveCheck]:
    """对一条真实 LLM 结果运行全部检查。"""
    summary = run_assertions(case, result)
    checks = [
        LiveCheck(name=item.name, passed=item.passed, detail=item.detail)
        for item in summary.results
    ]
    checks.extend(
        [
            check_answer_parseable(result),
            check_tool_names_whitelisted(result),
            check_tool_arguments_accepted(result),
            check_evidence_grounding(result),
            _check_numbers_grounded(case, result),
        ]
    )
    return checks


def build_live_artifact(
    cases: list[EvalCase], results: list[EvalResult]
) -> dict[str, Any]:
    """组装可落盘的真实 LLM 评测报告。"""
    entries: list[dict[str, Any]] = []
    check_totals: dict[str, dict[str, int]] = {}
    block_failures = 0
    passed_cases = 0

    for case, result in zip(cases, results, strict=True):
        checks = run_live_checks(case, result)
        failed = [check for check in checks if check.blocking and not check.passed]
        if failed:
            block_failures += 1
        else:
            passed_cases += 1
        for check in checks:
            bucket = check_totals.setdefault(
                check.name, {"passed": 0, "total": 0}
            )
            bucket["total"] += 1
            if check.passed:
                bucket["passed"] += 1
        entries.append(
            {
                "case_id": case.id,
                "category": case.category,
                "query": case.query,
                "passed": not failed,
                "agent_mode": result.agent_mode,
                "checks": [
                    {
                        "name": check.name,
                        "passed": check.passed,
                        "blocking": check.blocking,
                        "detail": check.detail,
                    }
                    for check in checks
                ],
                "tool_calls": [
                    {
                        "tool": record.tool,
                        "status": record.status,
                        "code": record.code,
                        "duration_ms": record.duration_ms,
                        "budget_seconds": round(record.budget_seconds, 2),
                    }
                    for record in result.tool_records
                ],
                # 计划执行模式的计划/重规划快照：排查模型选了哪些步骤、
                # 哪些步骤被服务端校验丢弃时，直接看这里。
                "plans": [
                    event.get("data")
                    for event in result.raw_events
                    if isinstance(event, dict) and event.get("event") == "plan"
                ],
                "answer": answer_text(result)[:8000],
                "report": result.report.model_dump(mode="json")
                if result.report
                else None,
                "usage": result.usage,
                "error": result.error,
                "duration_seconds": result.duration_seconds,
            }
        )

    total = len(entries)
    input_tokens = sum(int(r.usage.get("input_tokens") or 0) for r in results)
    output_tokens = sum(int(r.usage.get("output_tokens") or 0) for r in results)
    model_calls = sum(int(r.usage.get("model_calls") or 0) for r in results)
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "summary": {
            "total": total,
            "passed": passed_cases,
            "failed": block_failures,
            "pass_rate": passed_cases / total if total else 0.0,
            "agent_mode": results[0].agent_mode if results else "react",
            "usage": {
                "model_calls": model_calls,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            },
            "checks": {
                name: {
                    **counts,
                    "rate": counts["passed"] / counts["total"]
                    if counts["total"]
                    else 0.0,
                }
                for name, counts in sorted(check_totals.items())
            },
        },
        "cases": entries,
    }


def run_live_eval(
    cases: list[EvalCase] | None = None,
    *,
    mode: str = "react",
    output_path: Path | None = None,
) -> tuple[Path, dict[str, Any]]:
    """逐条运行真实 LLM 用例并把结果写入文件，返回 (路径, 报告)。"""
    from evals.runner import run_case_live

    targets = cases or ALL_CASES
    results = [run_case_live(case, mode=mode) for case in targets]
    artifact = build_live_artifact(targets, results)

    if output_path is None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        output_path = RESULTS_DIR / f"live-{mode}-{stamp}.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    latest = RESULTS_DIR / "latest-live.json"
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    logger.info("live eval report written to %s", output_path)
    return output_path, artifact


def print_live_summary(artifact: dict[str, Any]) -> None:
    summary = artifact["summary"]
    usage = summary.get("usage") or {}
    print("\n" + "=" * 60)
    print("真实 LLM 评测报告")
    print("=" * 60)
    print(
        f"总计: {summary['total']} 条 | 通过: {summary['passed']} "
        f"| 阻塞失败: {summary['failed']} | 通过率: {summary['pass_rate']:.1%}"
    )
    print(
        f"执行模式: {summary.get('agent_mode', 'react')} | "
        f"模型调用: {usage.get('model_calls', 0)} 次 | "
        f"输入 token: {usage.get('input_tokens', 0):,} | "
        f"输出 token: {usage.get('output_tokens', 0):,}"
    )
    for name, counts in summary["checks"].items():
        print(f"  {name:<28} {counts['passed']}/{counts['total']}  ({counts['rate']:.0%})")
    failed_cases = [case for case in artifact["cases"] if not case["passed"]]
    if failed_cases:
        print("\n失败用例：")
        for case in failed_cases:
            print(f"  {case['case_id']} — {case['query'][:60]}")
            for check in case["checks"]:
                if check["blocking"] and not check["passed"]:
                    print(f"    ✗ {check['name']}: {check['detail']}")
            if case.get("error"):
                print(f"    error: {case['error']}")
    print("=" * 60 + "\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _select_cases(ids: str | None, limit: int | None) -> list[EvalCase]:
    targets = ALL_CASES
    if ids:
        wanted = {item.strip() for item in ids.split(",") if item.strip()}
        by_id = {case.id: case for case in ALL_CASES}
        missing = wanted - set(by_id)
        if missing:
            raise SystemExit(f"未知用例 ID：{sorted(missing)}")
        targets = [by_id[case_id] for case_id in sorted(wanted)]
    if limit is not None:
        targets = targets[:limit]
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="真实 LLM 评测（需要 BAIYOU_* 配置和可用数据库）"
    )
    parser.add_argument("--cases", help="逗号分隔的用例 ID，例如 A01,B01")
    parser.add_argument("--limit", type=int, help="只跑前 N 条")
    parser.add_argument(
        "--mode",
        choices=["react", "plan"],
        default="react",
        help="Agent 执行模式：react（逐轮选工具）或 plan（先计划再执行）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="结果文件路径（默认 evals/results/live-<mode>-<时间戳>.json）",
    )
    args = parser.parse_args(argv)

    targets = _select_cases(args.cases, args.limit)
    path, artifact = run_live_eval(
        targets, mode=args.mode, output_path=args.output
    )
    print_live_summary(artifact)
    print(f"明细已写入 {path}")
    print(f"最新结果软链接：{RESULTS_DIR / 'latest-live.json'}")
    return 1 if artifact["summary"]["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())

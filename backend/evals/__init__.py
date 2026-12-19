"""EC-056 Agent 评测集与自动化回归。

evals/ 目录结构：
- cases.py      50 条版本化 EvalCase 定义
- assertions.py 确定性断言函数（工具选择、数值精度、安全行为）
- runner.py     评测执行器（mock LLM 确定性 + 真实 LLM 可选）
- report.py     回归报告生成与门槛检查
"""

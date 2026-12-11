"""EC-004-C 依赖方向静态检查：防止 services/ 反向引用 app.api，防止电商逻辑写入 crud.py。

这些测试解析 Python 源文件的顶层 import，不执行业务代码，不需要数据库。
"""

import ast
from pathlib import Path

BACKEND = Path(__file__).parents[2] / "app"
SERVICES_DIR = BACKEND / "services"
CRUD_FILE = BACKEND / "crud.py"
DOMAINS_DIR = BACKEND / "domains"


def _collect_imports(path: Path) -> list[str]:
    """返回文件中所有顶层 import 的模块名列表。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                modules.append(node.module)
    return modules


def test_services_do_not_import_api_layer() -> None:
    """services/ 中任何文件都不得 import app.api.*（防止 Service 反依赖 Router）。"""
    violations: list[str] = []
    for py_file in SERVICES_DIR.glob("*.py"):
        for mod in _collect_imports(py_file):
            if mod.startswith("app.api"):
                violations.append(f"{py_file.name}: imports {mod}")
    assert not violations, "Services 反向依赖 Router:\n" + "\n".join(violations)


def test_crud_py_has_no_ecommerce_writes() -> None:
    """crud.py 不得定义针对电商表的写函数（防止新电商逻辑回流）。

    策略：crud.py 中不得出现电商核心表名作为直接操作对象。
    电商 ORM 类由 models_ecommerce 定义；crud.py 只服务知识库/用户/Item。
    """
    source = CRUD_FILE.read_text(encoding="utf-8")
    ecommerce_models = [
        "Product", "Order", "OrderItem", "Promotion", "PromotionProduct",
        "Competitor", "CompetitorProduct", "CompetitorSnapshot",
        "CollectionRun", "ProductCost", "ProductDailyMetric", "InventorySnapshot",
    ]
    violations = [m for m in ecommerce_models if m in source]
    assert not violations, "crud.py 包含电商模型引用:\n" + "\n".join(violations)


def test_domains_dir_exists() -> None:
    """app/domains/ 包目录存在，确保新电商逻辑有合法落地位置。"""
    assert DOMAINS_DIR.is_dir(), "app/domains/ 目录不存在"
    assert (DOMAINS_DIR / "__init__.py").is_file(), "app/domains/__init__.py 不存在"

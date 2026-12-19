# 与应用一致，先初始化主模型，避免现有分文件模型的循环导入。
import app.models  # noqa: F401

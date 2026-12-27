# tests/test_backend_purity.py
"""
后端纯净性校验（W0 关键约束）

目的：保证 `services/` + `calculators/` + `notch/` + `models/` + `utils/` 这条
**后端会用到的导入链**不依赖 PyQt5 / matplotlib。做法是在 `sys.meta_path` 上
安装拦截器，任何 PyQt5 / matplotlib 导入直接抛错，再逐个 import 目标模块。

一旦有人不小心在计算模块里 `from PyQt5... import ...`，本测试立刻失败。
运行: python tests/test_backend_purity.py
"""
import os
import sys
import importlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

BLOCKED = ("PyQt5", "matplotlib")


class _Blocker:
    def find_module(self, name, path=None):  # py<3.12 兼容
        return self if name.split(".")[0] in BLOCKED else None

    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"[纯净性校验] 后端不应依赖 {name}")
        return None


sys.meta_path.insert(0, _Blocker())

BACKEND_MODULES = [
    # 领域模型
    "models.load_model",
    # 计算模块（后端全部要用）
    "calculators.force_calculator",
    "calculators.shaft_calculator",
    "calculators.stress_calculator",
    "calculators.deflection_calculator",
    "calculators.bending_calculator",
    "calculators.bearing_calculator",
    "calculators.axial_force_calculator",
    "calculators.bending_moments",
    "notch.notch_and_concentration_calculator",
    # 工具
    "utils.material_data",
    "utils.numeric",
    "utils.notify",
    "services.diagrams",
    # 服务层
    "services.params",
    "services.notch_setup",
    "services.safety",
    "services.pipeline",
]



def main():
    fails = []
    print("检查后端导入链是否零 Qt/matplotlib 依赖：")
    for m in BACKEND_MODULES:
        try:
            importlib.import_module(m)
            print(f"  ✅ {m}")
        except Exception as e:  # noqa: BLE001
            print(f"  ❌ {m}: {type(e).__name__}: {e}")
            fails.append(m)

    print("\n反向验证拦截器有效（PyQt5 / matplotlib 必须被拦住）：")
    for m in BLOCKED:
        try:
            importlib.import_module(m)
            print(f"  ❌ {m} 竟然导入成功 —— 拦截器失效")
            fails.append(m + " (拦截器失效)")
        except ImportError as e:
            print(f"  ✅ {m} 被正确拦截: {e}")

    print()
    if fails:
        print(f"❌ 失败 {len(fails)} 项: {fails}")
        return 1
    print(f"✅ 后端 {len(BACKEND_MODULES)} 个模块全部零 GUI 依赖；拦截器工作正常")
    return 0


# ---------------------------------------------------------------------------
# 函数级 import 扫描（W3 新增）
#
# 起因：函数体内也有 import（逃过上面的模块级拦截），一旦在那里导入 Qt/matplotlib，
# ImportError 会被 except 吞掉 → 结果静默出错。
#
# 扫描范围 = **后端实际导入到的模块**（sys.modules 中位于本项目内的），
# 它们才是后端运行时真会执行的代码。
# ---------------------------------------------------------------------------
import ast

FORBIDDEN_PREFIXES = ("PyQt5", "matplotlib")


def _backend_source_files():
    root = os.path.dirname(HERE)
    files = set()
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if not path or not path.endswith(".py"):
            continue
        path = os.path.abspath(path)
        if path.startswith(root + os.sep) and os.sep + "tests" + os.sep not in path:
            files.add(path)
    return sorted(files)


def check_function_level_imports():
    files = _backend_source_files()
    bad = []
    for path in files:
        tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for n in names:
                if n.startswith(FORBIDDEN_PREFIXES):
                    bad.append(f"{os.path.relpath(path, os.path.dirname(HERE))}:"
                               f"{node.lineno} -> {n}")
    print(f"\n函数级 import 扫描：后端导入链 {len(files)} 个模块（含函数体内 import）")
    for b in bad:
        print(f"  [X] {b}")
    if not bad:
        print("  [OK] 无 PyQt5 / matplotlib 引用")
    return not bad


if __name__ == "__main__":
    _rc = main()
    if not check_function_level_imports():
        _rc = 1
    sys.exit(_rc)

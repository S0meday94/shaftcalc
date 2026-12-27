# tests/check_env.py —— 数值验收环境自检（SC-013）
"""把「代码回归失败」和「运行环境不一致」分开。

退出码（**约定，测试脚本据此区分**）：
    0  环境与指纹一致
    2  环境不一致（Python 版本 / 依赖版本 / 指纹哈希对不上）—— **不是代码回归**
    1  指纹文件缺失或格式坏了（需要先 `--update` 生成）

用法:
    python tests/check_env.py             # 校验当前环境
    python tests/check_env.py --update     # 重新生成 tests/env_fingerprint.json
    python tests/check_env.py --fingerprint PATH --json   # 指定指纹 / 输出机器可读结果

指纹内容（tests/env_fingerprint.json）：
    python          完整版本（如 "3.12.3"）
    baseline_python 验收基线（与 .python-version 同源）
    pins            从 API 环境的两份清单（requirements / requirements-dev）抓到的 `==` 钉版本
    installed       当前环境里实际装到的版本（仅 pins 里的包）
    absent          pins 里有、当前环境没装 —— 只记录，不算不一致
    sha256          对 "name==version" 排序拼接后的哈希（换机器/换版本必变）

说明：requirements-viz.txt 属于**独立 venv**（PyVista 依赖 numpy 2.5.x，与后端 venv 数值栈
隔离安装，见该文件头部），它的钉版本不是 API 环境的期望值，因此不进指纹；
它是否全部 `==` 由 test_numeric_env.py 单独校验。
"""
import hashlib
import importlib.metadata as im
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
FP = os.path.join(HERE, "env_fingerprint.json")
REQ_FILES = ("backend/requirements.txt", "backend/requirements-dev.txt")


def declared_pins():
    pins = {}
    for rel in REQ_FILES:
        path = os.path.join(PROJ, rel)
        if not os.path.isfile(path):
            continue
        for line in open(path, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if not line or "==" not in line:
                continue
            name, ver = line.split("==", 1)
            name = name.strip().split("[")[0]
            pins[name] = ver.strip()
    return pins


def collect():
    pins = declared_pins()
    installed, absent = {}, []
    for name, ver in sorted(pins.items()):
        try:
            got = im.version(name)
        except im.PackageNotFoundError:
            absent.append(name)
            continue
        installed[name] = got
    core = [f"{k}=={v}" for k, v in sorted(installed.items())]
    sha = hashlib.sha256("\n".join(core).encode()).hexdigest()
    baseline = "3.12.3"
    pv = os.path.join(PROJ, ".python-version")
    if os.path.isfile(pv):
        baseline = open(pv, encoding="utf-8").read().strip()
    return {
        "python": "%d.%d.%d" % sys.version_info[:3],
        "baseline_python": baseline,
        "pins": pins,
        "installed": installed,
        "absent": absent,
        "sha256": sha,
    }


def verify(fp_path=FP):
    """返回 (code, problems)。code 与模块 docstring 的约定一致。"""
    if not os.path.isfile(fp_path):
        return 1, [f"指纹文件不存在: {fp_path}（先跑 python tests/check_env.py --update）"]
    try:
        ref = json.load(open(fp_path, encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return 1, [f"指纹文件读不动: {e}"]
    cur = collect()
    problems = []
    if cur["baseline_python"] != ref.get("baseline_python"):
        problems.append(f".python-version 基线变了: {ref.get('baseline_python')} → {cur['baseline_python']}")
    if cur["python"] != ref.get("python"):
        problems.append(f"Python 版本不一致: 期望 {ref.get('python')}，实际 {cur['python']}")
    for name, ver in sorted((ref.get("installed") or {}).items()):
        got = cur["installed"].get(name)
        if got is None:
            problems.append(f"依赖缺失: {name}=={ver}")
        elif got != ver:
            problems.append(f"依赖版本不一致: {name} 期望 {ver}，实际 {got}")
    for name in sorted(cur["installed"]):
        if name not in (ref.get("installed") or {}):
            problems.append(f"多出依赖: {name}=={cur['installed'][name]}（未在指纹里）")
    if cur["sha256"] != ref.get("sha256"):
        problems.append(f"依赖指纹哈希不一致: 期望 {ref.get('sha256')[:12]}…，实际 {cur['sha256'][:12]}…")
    return (2 if problems else 0), problems


def main(argv):
    fp_path = FP
    as_json = "--json" in argv
    if "--fingerprint" in argv:
        fp_path = argv[argv.index("--fingerprint") + 1]
    if "--update" in argv:
        cur = collect()
        open(FP, "w", encoding="utf-8").write(json.dumps(cur, ensure_ascii=False, indent=2) + "\n")
        print(f"已写入 {FP}（Python {cur['python']}，{len(cur['installed'])} 个钉版本依赖，sha256={cur['sha256'][:12]}…）")
        return 0
    code, problems = verify(fp_path)
    if as_json:
        print(json.dumps({"code": code, "problems": problems}, ensure_ascii=False))
        return code
    if code == 0:
        cur = collect()
        print(f"✅ 环境一致：Python {cur['python']}，{len(cur['installed'])} 个钉版本依赖，"
              f"sha256={cur['sha256'][:12]}…")
    elif code == 2:
        print("❌ 运行环境与验收基线不一致（**不是**代码回归，请先修正环境再判断回归）：")
        for p in problems:
            print(f"   - {p}")
    else:
        print("❌ 环境指纹不可用：")
        for p in problems:
            print(f"   - {p}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

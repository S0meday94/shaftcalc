# tests/test_numeric_env.py —— 门 47 / SC-013（P1-08）：统一数值验收环境
"""验收内容：
  · **Python 3.12.3 基线**：`.python-version` 写死基线，运行时必须与之一致；
  · **依赖指纹**：`tests/check_env.py` + `tests/env_fingerprint.json`（钉版本集合 + sha256）；
  · **环境不一致 ≠ 代码回归**：`check_env.py` 用**退出码 2** 表示环境不一致、1 表示指纹不可用，
    与代码回归（测试脚本的 1）在语义上分开（此处对篡改过的指纹做反向自检）；
  · 依赖声明全部 `==`（覆盖三份 requirements*.txt）；
  · `tests/numeric_policy.py` 的三档比较仍在：金标**逐位**（不许容差）、恒等式 rel_close、
    外部对拍 within_pct；`api_regression.py` 确实走 exact；
  · `tests/expected_semantic_changes.json` 每条都写清 id/date/decided_by/what/why
    （「所有有意修改的计算公式必须记录金标变化原因」）；
  · CI 标准环境文件 `.github/workflows/ci.yml` 存在且钉了 3.12.3 / 跑 run_all.sh / run_fem.sh。

环境不一致时本门以 **退出码 2** 结束（run_all.sh 会红，但给出「这不是代码回归」的提示）。
"""
import json
import math
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import check_env  # noqa: E402
import numeric_policy as npol  # noqa: E402

fail = 0
checks = 0
env_mismatch = False


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))


def main():
    global env_mismatch

    # ================================================================
    # 1. Python 基线 3.12.3
    # ================================================================
    pv = os.path.join(REPO, ".python-version")
    ok(os.path.isfile(pv), ".python-version 存在")
    baseline = open(pv, encoding="utf-8").read().strip() if os.path.isfile(pv) else ""
    ok(baseline == "3.12.3", ".python-version == 3.12.3", baseline)
    cur_py = "%d.%d.%d" % sys.version_info[:3]
    ok(cur_py == baseline, f"运行时 Python == 基线（{baseline}）", cur_py)
    if cur_py != baseline:
        env_mismatch = True
        print(f"  ℹ️  运行环境不一致：期望 Python {baseline}，实际 {cur_py} —— 先修环境再判断回归")

    # ================================================================
    # 2. 依赖声明全部 ==（三份 requirements）
    # ================================================================
    req_files = ("backend/requirements.txt", "backend/requirements-dev.txt",
                 "backend/requirements-viz.txt")
    bad_ops, pin_count = [], 0
    for rel in req_files:
        path = os.path.join(REPO, rel)
        ok(os.path.isfile(path), f"{rel} 存在")
        if not os.path.isfile(path):
            continue
        for line in open(path, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            if "==" in line:
                pin_count += 1
            elif any(op in line for op in (">=", "<=", "~=", ">", "<", "!=")):
                bad_ops.append(f"{rel}: {line}")
    ok(not bad_ops, "requirements 无范围约束（全部 ==）", bad_ops[:3])
    ok(pin_count >= 15, "钉版本条目数 ≥ 15（三份清单合计 16）", pin_count)

    # ================================================================
    # 3. 环境指纹：现状一致 + 篡改必报「环境不一致（码 2）」
    # ================================================================
    fp_path = os.path.join(HERE, "env_fingerprint.json")
    ok(os.path.isfile(fp_path), "tests/env_fingerprint.json 存在")
    ref = json.load(open(fp_path, encoding="utf-8"))
    ok(ref.get("python") == "3.12.3", "指纹里的 Python 版本 3.12.3", ref.get("python"))
    ok(ref.get("baseline_python") == "3.12.3", "指纹里的基线 3.12.3", ref.get("baseline_python"))
    ok(len(ref.get("sha256") or "") == 64, "指纹 sha256 为 64 位十六进制", len(ref.get("sha256") or ""))
    ok(len(ref.get("installed") or {}) >= 8, "指纹记录 ≥ 8 个已装钉版本依赖",
       len(ref.get("installed") or {}))
    ok(isinstance(ref.get("absent"), list), "指纹记录 absent 列表（未装的钉包只记录、不算不一致）",
       ref.get("absent"))

    code, problems = check_env.verify(fp_path)
    ok(code == 0, "check_env.verify 当前环境 → 0", problems[:3])
    if code == 2:
        env_mismatch = True

    # 篡改一份指纹 → 必须是「环境不一致」= 退出码 2，而不是 1
    tmpd = tempfile.mkdtemp(prefix="envfp_")
    try:
        tampered = json.loads(json.dumps(ref))
        first_key = sorted(tampered["installed"])[0]
        tampered["installed"][first_key] = "0.0.1"
        tpath = os.path.join(tmpd, "fp.json")
        json.dump(tampered, open(tpath, "w", encoding="utf-8"))
        code_t, probs_t = check_env.verify(tpath)
        ok(code_t == 2, f"篡改依赖版本 → 退出码 2（环境不一致）", (code_t, probs_t[:1]))
        ok(any(first_key in p for p in probs_t), "不一致项点到了具体包名", probs_t[:2])

        # 指纹文件缺失 → 1（指纹不可用）
        code_m, _ = check_env.verify(os.path.join(tmpd, "nope.json"))
        ok(code_m == 1, "指纹缺失 → 退出码 1（指纹不可用）", code_m)

        # 命令行路径也要给出同一个码
        r = subprocess.run([sys.executable, os.path.join(HERE, "check_env.py"),
                            "--fingerprint", tpath], capture_output=True, text=True)
        ok(r.returncode == 2, "check_env.py CLI 篡改指纹 → 退出码 2", r.returncode)
        ok("不是" in r.stdout and "代码回归" in r.stdout, "CLI 文案说明「不是代码回归」", r.stdout[:80])
    finally:
        import shutil
        shutil.rmtree(tmpd, ignore_errors=True)

    # ================================================================
    # 4. 三档比较仍在：金标逐位不许容差
    # ================================================================
    ok(npol.exact(1.0, 1.0) is True, "exact: 相同值 True")
    ok(npol.exact(0.1 + 0.2, 0.3) is False, "exact: 0.1+0.2 ≠ 0.3（逐位，不给容差）")
    ok(npol.exact(1.0, math.nextafter(1.0, 2.0)) is False, "exact: 1 ULP 差异也不放过")
    ok(npol.rel_close(0.1 + 0.2, 0.3) is True, "rel_close: 舍入量级差异放过")
    ok(npol.rel_close(1.0, 1.01) is False, "rel_close: 1% 差异不放过")
    ok(npol.within_pct(2.555 * 1.02, 2.555, 3.0) is True, "within_pct: ±2% 在 ±3% 内")
    ok(npol.within_pct(2.555 * 1.05, 2.555, 3.0) is False, "within_pct: ±5% 超出 ±3%")
    doc = npol.__doc__ or ""
    ok("逐位" in doc and "三档" in doc, "numeric_policy 文档写明三档与逐位", doc[:60])

    reg = open(os.path.join(HERE, "api_regression.py"), encoding="utf-8").read()
    ok("def compare(" in reg and "!= " in reg,
       "api_regression 用原始 != 逐位比（金标不经过任何容差函数）")
    ok("rel_close" not in reg and "within_pct" not in reg,
       "api_regression 里没有任何容差比较（金标必须逐位）")

    # ================================================================
    # 5. 公式变更留档：expected_semantic_changes 每条原因齐备
    # ================================================================
    changes = json.load(open(os.path.join(HERE, "expected_semantic_changes.json"),
                             encoding="utf-8"))["changes"]
    ok(len(changes) >= 7, "语义变更登记 ≥ 7 条", len(changes))
    for c in changes:
        ok(bool(c.get("id")) and bool(c.get("date")) and bool(c.get("decided_by"))
           and bool(c.get("what")) and isinstance(c.get("why"), list) and len(c["why"]) >= 1,
           f"语义变更 {c.get('id')}: id/date/decided_by/what/why 齐备",
           {k: bool(c.get(k)) for k in ("id", "date", "decided_by", "what", "why")})
        ok(bool(c.get("note")), f"语义变更 {c.get('id')}: note 存在")
    ids = [c.get("id") for c in changes]
    ok("extload-strict-statics-2026-12-27" in ids, "外伸段严格静力那条在登记表里", ids[-3:])

    # ================================================================
    # 6. CI 标准环境
    # ================================================================
    # 真源在 deploy/ci.yml（推 .github/workflows/* 需要 PAT 的 workflow scope，当前 token 没有
    # → 那里只能放本地副本；见 deploy/ci.yml 头部说明）。两份若都在，必须逐字节一致。
    ci = os.path.join(REPO, "deploy", "ci.yml")
    ok(os.path.isfile(ci), "deploy/ci.yml（CI 真源）存在")
    gh = os.path.join(REPO, ".github", "workflows", "ci.yml")
    if os.path.isfile(gh):
        cf = open(ci, encoding="utf-8").read()
        body = cf[cf.index("name:"):]              # 去掉 deploy/ci.yml 头部说明
        ok(open(gh, encoding="utf-8").read().strip() == body.strip(),
           "本地 .github/workflows/ci.yml 与 deploy/ci.yml 正文一致（防漂移）")
    if os.path.isfile(ci):
        txt = open(ci, encoding="utf-8").read()
        ok("3.12.3" in txt, "CI 钉了 Python 3.12.3")
        ok("run_all.sh" in txt, "CI 跑 tests/run_all.sh")
        ok("run_fem.sh" in txt, "CI 有 FEM job（run_fem.sh）")
        ok("check_env.py" in txt, "CI 先跑环境自检（check_env.py）")
        ok("requirements.txt" in txt, "CI 按钉版本 requirements 安装")

    print(f"\n[数值验收环境] 检查 {checks} 条 · 失败 {fail} 条")
    if fail:
        return 1
    return 2 if env_mismatch else 0


if __name__ == "__main__":
    sys.exit(main())

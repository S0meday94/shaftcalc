# tests/fem_mesh_convergence.py
"""SC-012（P1-07）：FEM 网格收敛性验证

口径（**先定标准，再看结果**，不按结果回头放宽）：
  · 几何 = 金标算例：S1 undercut_2 的肩部（d55→45，r=1.6，t=5.3），轴向拉伸工况；
  · 三档网格：粗 div=3 / 中 div=5 / 细 div=7（lc_in = rf/div，layers = 8 固定，
    lc_far = max(4.0, 0.22·2R) 固定）—— 只改缺口附近单元尺寸，其余不变；
  · 收敛判据：|Kt(中) − Kt(细)| / Kt(细) ≤ 3%  且  |Kt(粗) − Kt(中)| / Kt(中) ≤ 6%
    （与 test_fem_local 的 ±3% 金标容差同量级，不额外放宽）；
  · 任一档失败/不收敛 → 明确报出（非 0 退出），不静默跳过。

输出一张表（网格级别 / 节点数 / 单元数 / Kt / 相对变化），可直接贴进
docs/FEM环境与验证算例.md。

用法: /home/ubuntu/shaftcalc/venv/bin/python tests/fem_mesh_convergence.py
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "backend"))
sys.path.insert(0, REPO)

from app import fem_local as FL  # noqa: E402

R, T, RF = 27.5, 5.3, 1.6      # 金标算例几何（与 test_fem_local.test_golden_shoulder_axial 同）
CASE = "axial"
KT_GOLDEN = 2.555

LEVELS = (("粗", 3.0), ("中", 5.0), ("细", 7.0))


def run_level(div, keep=None):
    d = tempfile.mkdtemp(prefix="femconv_")
    try:
        msh = os.path.join(d, "m.msh")
        lc_far = max(4.0, 0.22 * 2.0 * R)
        n_tags = FL.build_mesh(msh, "shoulder", R, T, RF, 3.0 * 2.0 * R,
                               lc_in=RF / div, lc_far=lc_far, layers=8)
        nodes, tets, tris = FL.read_msh(msh)
        inp = os.path.join(d, CASE + ".inp")
        st = FL.write_inp(inp, nodes, tets, tris, CASE, R, R - T)
        rc, out = FL.run_ccx(inp, timeout=600)
        if rc != 0:
            return {"ok": False, "error": f"ccx rc={rc}: {str(out)[-200:]}",
                    "nodes": len(nodes), "tets": len(tets)}
        ev = FL.evaluate(inp, os.path.join(d, CASE + ".dat"), CASE, st["nom"],
                         max(2 * RF, 1.5), os.path.join(d, CASE + ".frd"))
        return {"ok": True, "kt": float(ev["kt"]), "nodes": len(nodes), "tets": len(tets),
                "max_stress": ev.get("max_stress")}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    rows = []
    bad = 0
    for label, div in LEVELS:
        r = run_level(div)
        rows.append((label, div, r))
        if not r.get("ok"):
            print(f"❌ 网格「{label}」(lc_in=r/{div:g}) 计算失败：{r.get('error')}")
            bad += 1
            continue
        print(f"网格「{label}」lc_in=r/{div:g}: 节点 {r['nodes']:>6} · 四面体 {r['tets']:>6} "
              f"· Kt = {r['kt']:.4f}")
    if bad:
        print(f"❌ {bad} 档网格失败 → FEM 网格收敛验证未通过")
        return 1

    kt = {label: r["kt"] for label, _, r in rows}
    rel_cm = abs(kt["粗"] - kt["中"]) / kt["中"]
    rel_mf = abs(kt["中"] - kt["细"]) / kt["细"]
    print()
    print("| 网格 | lc_in | 节点数 | 四面体数 | Kt | 相对上一档变化 |")
    print("|:--|:--|--:|--:|--:|--:|")
    prev = None
    for label, div, r in rows:
        chg = "—" if prev is None else f"{abs(r['kt'] - prev) / r['kt'] * 100:.2f}%"
        print(f"| {label} | r/{div:g} | {r['nodes']} | {r['tets']} | {r['kt']:.4f} | {chg} |")
        prev = r["kt"]
    print(f"\n粗→中相对变化 {rel_cm * 100:.2f}%（判据 ≤ 6%）")
    print(f"中→细相对变化 {rel_mf * 100:.2f}%（判据 ≤ 3%）")
    print(f"细网格 vs 金标 {KT_GOLDEN}: 偏差 {abs(kt['细'] - KT_GOLDEN) / KT_GOLDEN * 100:.2f}%")

    ok = True
    if rel_cm > 0.06:
        print("❌ 粗→中变化 > 6% → 网格未收敛")
        ok = False
    if rel_mf > 0.03:
        print("❌ 中→细变化 > 3% → 网格未收敛（应力提取位置/奇点需复查）")
        ok = False
    if (kt["细"] > kt["中"] > kt["粗"]) is False and (kt["细"] < kt["中"] < kt["粗"]) is False:
        # 单调性不是硬性要求（圆角处应力随网格加密可能上下波动），仅提示
        print("ℹ️  Kt 随网格加密非单调（圆角应力常见），以中→细变化率为准")
    print("🎉 FEM 网格收敛验证通过" if ok else "❌ FEM 网格收敛验证失败")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

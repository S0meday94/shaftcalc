"""FEM 局部截面校核回归（需 gmsh + calculix-ccx）。

golden（2026-12-18 v2 几何对齐 DIN α 口径后实测）：
  S1 undercut_2 几何 d55→45, r1.6, t1=0.3 → t=step/2+t1=5.3, d_notch=44.4
  轴向 Kt = 2.555（lc_in=r/5, layers=8, .frd 节点外推应力）→ 断言 ±3%
小台阶几何（旧版做不出）：
  d55→52, step=3 → step/2=1.5 < r=1.6，但总深度 t=1.5+0.3=1.8 > r
  → DIN α 几何成立，FEM 必须能建圆角并给出 Kt（轴向 ≈ 2.08）

运行：/home/ubuntu/shaftcalc/venv/bin/python -m pytest app/tests/test_fem_local.py -q
（约 20 s，需要 2 核机器上单独跑，别与其他 FEM 任务并发）
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "backend"))
sys.path.insert(0, REPO)

from app import fem_local as FL  # noqa: E402


def _kt(R, t, rf, case, div=5.0, layers=8):
    d = tempfile.mkdtemp(prefix="femtest_")
    try:
        msh = os.path.join(d, "m.msh")
        lc_far = max(4.0, 0.22 * 2.0 * R)
        FL.build_mesh(msh, "shoulder", R, t, rf, 3.0 * 2.0 * R, lc_in=rf / div, lc_far=lc_far, layers=layers)
        nodes, tets, tris = FL.read_msh(msh)
        inp = os.path.join(d, case + ".inp")
        st = FL.write_inp(inp, nodes, tets, tris, case, R, R - t)
        rc, out = FL.run_ccx(inp, timeout=300)
        assert rc == 0, out
        ev = FL.evaluate(inp, os.path.join(d, case + ".dat"), case, st["nom"], max(2 * rf, 1.5),
                         os.path.join(d, case + ".frd"))
        return float(ev["kt"])
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)   # 每次测试不留临时目录


def test_golden_shoulder_axial():
    kt = _kt(27.5, 5.3, 1.6, "axial")
    assert abs(kt - 2.555) / 2.555 < 0.03, kt


def test_small_step_half_step_less_than_radius():
    # step/2=1.5 < r=1.6 < t=1.8：旧版（深度=step/2）无法建圆角 → 必须能算
    kt = _kt(27.5, 1.8, 1.6, "axial")
    assert 1.9 < kt < 2.3, kt




def test_r_greater_than_t_not_skipped():
    # D72→D70: step/2=1.0, t1=0.3 → t=1.3 < r=1.6（圆角放不进深度）
    # 槽底仍按 t，圆弧在肩面外缘收口 → 必须能算，Kt 与 DIN α(2.03/1.84/1.39) 同量级
    kt = _kt(36.0, 1.3, 1.6, "axial")
    assert 1.8 < kt < 2.1, kt

if __name__ == "__main__":
    ok = True
    for fn in (test_golden_shoulder_axial, test_small_step_half_step_less_than_radius,
               test_r_greater_than_t_not_skipped):
        try:
            fn()
            print("✅", fn.__name__)
        except AssertionError as exc:
            ok = False
            print("❌", fn.__name__, exc)
    raise SystemExit(0 if ok else 1)

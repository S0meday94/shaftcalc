# backend/app/fem_service.py
"""局部截面 FEM 校核的编排层（v2：DIN 509 退刀槽轮廓 + 应力云图/沿轮廓分布）。

输入 = 与 /api/calculate 相同的 CalculateRequest。
流程：
  1. 先跑一次标准计算 → 得到 safety_factors（含 DIN α 与几何参数）
  2. 抽取「回转对称缺口」：
     - 退刀槽(undercut_*) → 台阶圆角（shoulder）模型，深度取 DIN 口径总深度
       t=step/2+t1、圆角 r、名义应力取净截面 d_notch=d_small-2t1（与 DIN α 同源）
     - U 形环槽(u_notch) → 环槽(groove) 模型
     - 标准 "-"（r=0/t1=0）→ 进 skipped；r≥t（圆角放不进缺口深度）→ 槽底仍按 t，圆弧在肩面外缘收口
  3. 每个缺口建 180° 半周局部 3D 模型，三工况（轴向/弯曲/扭转）→ Kt_FEM
  4. 出图：Kt_FEM vs α_DIN 柱状对比 + 每个工况的中截面应力云图与沿缺口轮廓分布（base64 PNG）
非轴对称缺口（平键/花键/横向销孔/V 槽/矩形槽）不进 FEM 档，返回在 skipped 里。
"""
from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import shutil
import tempfile
import time

import numpy as np

from . import fem_local as FL

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.fem_service")

FEM_VERSION = "v3.3-din509-nett-pv"
MAX_SECTIONS = 4
MESH_LC_IN_DIV = 5.0     # lc_in = rf / 5.0；layers=8（与 div=6.5/layers=8 对拍 ~0.1-3%）
# SC-015/SC-017：缓存目录可用环境变量指定（端到端测试要一个「冷缓存」目录，
# 否则命中缓存时看不到 running 阶段，FEM 任务状态链就测不了）
CACHE_DIR = os.environ.get("SHAFTCALC_FEM_CACHE_DIR") or os.path.expanduser("~/.cache/shaftcalc_fem")


def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager as fm
    fp = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"
    if os.path.exists(fp):
        try:
            fm.fontManager.addfont(fp)
        except Exception:  # noqa: BLE001
            pass
        plt.rcParams["font.family"] = "WenQuanYi Zen Hei"
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _buf_to_uri(buf) -> str:
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _mf_image(section: dict):
    """Kt_FEM vs α_DIN 对比柱状图 → data URI。"""
    try:
        plt = _plt()
        labels = ["轴向 σ_zd", "弯曲 σ_b", "扭转 τ"]
        fem = [section["kt_fem"]["axial"], section["kt_fem"]["bending"], section["kt_fem"]["torsion"]]
        din = [section["alpha_din"]["sigma_zd"], section["alpha_din"]["sigma_b"], section["alpha_din"]["tau"]]
        x = np.arange(3)
        w = 0.36
        fig, ax = plt.subplots(figsize=(5.2, 2.9), dpi=110)
        b1 = ax.bar(x - w / 2, fem, w, label="FEM Kt", color="#3b82f6")
        b2 = ax.bar(x + w / 2, din, w, label="DIN 743 α", color="#9ca3af")
        for bars in (b1, b2):
            for b in bars:
                h = b.get_height()
                if h is not None and h == h:
                    ax.text(b.get_x() + b.get_width() / 2, h, "%.2f" % h, ha="center", va="bottom", fontsize=8)
        ax.set_xticks(x)
        ax.set_xticklabels(labels, fontsize=9)
        ax.set_ylabel("应力集中系数", fontsize=9)
        ax.set_title("%s @ %.1f mm  Kt(FEM) vs DIN α" % (section["label"], section["position"]), fontsize=9.5)
        ax.legend(fontsize=8, frameon=False)
        ax.grid(axis="y", alpha=0.25, linewidth=0.6)
        ax.set_axisbelow(True)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight")
        plt.close(fig)
        return _buf_to_uri(buf)
    except Exception as exc:  # noqa: BLE001
        log.debug("fem image fail: %s", exc)
        return None


# --------------------------------------------------------------------------
# 缺口轮廓路径（用于「沿轮廓应力分布」曲线）
# --------------------------------------------------------------------------
def profile_path(sec: dict):
    """返回 (x, z) 轮廓采样点（从大端肩面 → 圆角 → 槽底 → 斜坡 → 小端）。"""
    R, rf, t = sec["R"], sec["rf"], sec["t_mesh"]
    pts = []
    if sec["kind"] == "shoulder":
        Rs = R - t
        if rf >= t - 1e-12:
            # r≥t：圆弧与槽底相切、在肩面外缘 (R,0) 收口（不与肩面相切）
            h = math.sqrt(max(0.0, rf * rf - (rf - t) ** 2))
            cx, cz = Rs + rf, -h
            a0 = math.atan2(h, t - rf)                        # 指向 (R,0)
            for a in np.linspace(a0, math.pi, 60):
                pts.append((cx + rf * math.cos(a), cz + rf * math.sin(a)))
            for f in np.linspace(0.0, 1.0, 10):
                pts.append((Rs, -h - 1.2 * rf * f))           # 小端
        else:
            for f in np.linspace(0.0, 1.0, 10):
                pts.append((R + (Rs + rf - R) * f, 0.0))      # 肩面 z=0
            cx, cz = Rs + rf, -rf
            for a in np.linspace(math.pi / 2, math.pi, 48):    # 圆角 90°→180°
                pts.append((cx + rf * math.cos(a), cz + rf * math.sin(a)))
            for f in np.linspace(0.0, 1.0, 10):
                pts.append((Rs, -rf - 1.2 * rf * f))          # 小端
    else:  # groove (U 形环槽)
        Rs = R - t
        w = rf if t >= rf else math.sqrt(max(0.0, 2 * rf * t - t * t))
        rc = R - t + rf
        for f in np.linspace(0.0, 1.0, 8):
            pts.append((R, w + 1.2 * rf - 1.2 * rf * f))
        phi = math.atan2(w, (R - rc))
        for a in np.linspace(phi, 2 * math.pi - phi, 80):
            pts.append((rc + rf * math.cos(a), rf * math.sin(a)))
        for f in np.linspace(0.0, 1.0, 8):
            pts.append((R, -w - 1.2 * rf * f))
    arr = np.asarray(pts, dtype=float)
    ds = np.hypot(np.diff(arr[:, 0]), np.diff(arr[:, 1]))
    s = np.concatenate([[0.0], np.cumsum(ds)])
    return arr, s


# --------------------------------------------------------------------------
# 云图 / 沿轮廓曲线（节点外推应力 .frd）
# --------------------------------------------------------------------------
def _node_values(frd: str, case: str):
    """节点应力指标：轴向/弯曲=|σ_zz|，扭转=√(τ_xz²+τ_yz²)。"""
    S = FL.parse_frd_stress(frd)
    return {nid: (math.hypot(s[5], s[4]) if case == "torsion" else abs(s[2])) for nid, s in S.items()}


PVPY = os.environ.get("SHAFTCALC_PVPY", "/home/ubuntu/.hermes/venvs/pyvista/bin/python")
PV_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pv_field_worker.py")


def run_pv_jobs(jobs, timeout: int = 240):
    """批量调 PyVista worker（pyvista venv + xvfb，离屏渲染）出 PNG；jobs 就地写 out 文件。"""
    import json as _json
    import subprocess
    if not jobs:
        return
    # SC-015：不再用 tempfile.mktemp()（竞态/可预测路径）；改用 TemporaryDirectory 托管
    with tempfile.TemporaryDirectory(prefix="shaftpv_") as tmpdir:
        jf = os.path.join(tmpdir, "jobs.json")
        try:
            with open(jf, "w", encoding="utf-8") as f:
                _json.dump(jobs, f, ensure_ascii=False)
            r = subprocess.run(
                ["xvfb-run", "-a", "-s", "-screen 0 900x700x24", PVPY, PV_WORKER, "--jobs", jf],
                capture_output=True, text=True, timeout=timeout, start_new_session=True)
            if r.returncode != 0:
                log.warning("pv worker fail: %s", (r.stderr or r.stdout or "")[-400:])
        except Exception as exc:  # noqa: BLE001
            log.warning("pv worker exc: %s", exc)


def _stack_images(imgs, gap: int = 12, header: str = None) -> bytes:
    """水平拼接 PIL 图（等高缩放），可加顶部标题条 → PNG bytes。"""
    from PIL import Image as _Img, ImageDraw, ImageFont
    H = max(im.height for im in imgs)
    scaled = []
    for im in imgs:
        if im.height != H:
            im = im.resize((max(1, int(round(im.width * H / im.height))), H), _Img.LANCZOS)
        scaled.append(im.convert("RGB"))
    Wt = sum(im.width for im in scaled) + gap * (len(scaled) - 1)
    hd = 26 if header else 0
    canvas = _Img.new("RGB", (Wt, H + hd), "white")
    x = 0
    for im in scaled:
        canvas.paste(im, (x, hd))
        x += im.width + gap
    if header:
        d = ImageDraw.Draw(canvas)
        fp = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"
        f = ImageFont.truetype(fp, 15) if os.path.exists(fp) else ImageFont.load_default()
        bb = d.textbbox((0, 0), header, font=f)
        d.text(((Wt - (bb[2] - bb[0])) / 2, 5), header, font=f, fill="black")
    buf = io.BytesIO()
    canvas.save(buf, "PNG")
    return buf.getvalue()


def _field_image(sec: dict, case: str, nodes, tris, frd: str, nom: float, label: str, kt: float):
    """中截面云图（左，PyVista）+ 沿缺口轮廓分布（右，matplotlib 折线）→ data URI。"""
    tmpdir = None
    try:
        from scipy.spatial import cKDTree

        if not nom:
            return None
        rf = sec["rf"]
        nv = _node_values(frd, case)
        if not nv:
            return None
        ids = [k for k in nodes if k in nv]
        coords = np.array([nodes[k] for k in ids])
        vals = np.array([nv[k] for k in ids])
        tree = cKDTree(coords)

        # 中截面三角面（y=0 且 x>=0）
        plane_nodes = {}
        tri_idx = []
        for e in tris:
            ids3 = e[:3]
            p = [nodes[k] for k in ids3]
            if all(abs(q[1]) < 1e-5 for q in p) and np.mean([q[0] for q in p]) >= -1e-6:
                loc = []
                for k in ids3:
                    if k not in plane_nodes:
                        plane_nodes[k] = len(plane_nodes)
                    loc.append(plane_nodes[k])
                tri_idx.append(loc)
        if not tri_idx:
            return None
        pn = sorted(plane_nodes, key=lambda k: plane_nodes[k])
        xy = np.array([[nodes[k][2], nodes[k][0]] for k in pn])   # 横轴 z(轴向)、纵轴 x(径向)
        pval_n = np.array([nv.get(k, np.nan) for k in pn], dtype=float) / nom
        if np.isnan(pval_n).any():
            bad_i = np.where(np.isnan(pval_n))[0]
            for i in bad_i:
                q = nodes[pn[i]]
                pval_n[i] = vals[tree.query([q[0], 0.0, q[2]])[1]] / nom
        tris_arr = np.asarray(tri_idx)
        imax = int(np.argmax(pval_n))

        arr, s = profile_path(sec)
        qs = np.column_stack([arr[:, 0], np.zeros(len(arr)), arr[:, 1]])
        d2, idx2 = tree.query(qs)
        pval = vals[idx2] / nom

        # ---- 左：PyVista 中截面云图 ----
        tmpdir = tempfile.mkdtemp(prefix="pvfield_")
        npz = os.path.join(tmpdir, "c.npz")
        png = os.path.join(tmpdir, "c.png")
        vmax = max(kt * 1.02, 1.0)
        np.savez(npz, pts=xy, tris=tris_arr, vals=pval_n, clim=np.array([0.0, vmax]))
        win = max(8.0 * float(rf), 2.5 * float(sec["t_mesh"]))
        run_pv_jobs([dict(kind="contour", npz=npz, out=png,
                          title="%s 中截面云图（截断到 Kt）" % label,
                          xlabel="z 轴向 (mm)", ylabel="x 径向 (mm)",
                          clabel="σ/σ_nom（净截面）", cmap="jet", clim=[0.0, vmax],
                          mark=[float(xy[imax, 0]), float(xy[imax, 1])],
                          xlim=[-win, win],
                          w=560, h=420, tick_fmt="%g")])
        if not os.path.exists(png):
            return None
        from PIL import Image as _PILImage
        left = _PILImage.open(png)

        # ---- 右：沿缺口轮廓分布（折线，保留 matplotlib）----
        plt = _plt()
        fig, ax2 = plt.subplots(figsize=(4.9, 3.1), dpi=104)
        ax2.plot(s, pval, color="#2563eb", lw=1.3)
        ks = int(np.argmax(pval))
        ax2.plot([s[ks]], [pval[ks]], "ro", ms=4)
        ax2.annotate("max %.2f" % pval[ks], xy=(s[ks], pval[ks]), xytext=(4, 4),
                     textcoords="offset points", fontsize=8)
        ax2.set_xlabel("沿缺口轮廓弧长 s (mm)", fontsize=8.5)
        ax2.set_ylabel("σ/σ_nom（Kt 分布）", fontsize=8.5)
        ax2.set_title("沿缺口轮廓分布（峰值≈Kt）", fontsize=9)
        ax2.grid(alpha=0.25, lw=0.6)
        ax2.tick_params(labelsize=7.5)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight")
        plt.close(fig)
        buf.seek(0)
        right = _PILImage.open(buf)
        raw = _stack_images([left, right], gap=14,
                            header="%s @ %.1f mm · %s · Kt %.2f"
                                   % (sec["label"], sec["position"], label, kt))
        return "data:image/png;base64," + base64.b64encode(raw).decode()
    except Exception as exc:  # noqa: BLE001
        log.debug("fem field image fail: %s", exc)
        return None
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)   # 临时目录不留在 /tmp


def _run_section(sec: dict, tmp_root: str) -> dict:
    R, rs_nom, rf = sec["R"], sec["rs_nom"], sec["rf"]
    t_mesh = sec["t_mesh"]
    Lz = 3.0 * (2.0 * R)                     # 3d 远场
    d = tempfile.mkdtemp(dir=tmp_root)
    msh = os.path.join(d, "m.msh")
    lc_in = max(0.12, rf / MESH_LC_IN_DIV)
    lc_far = max(4.0, 0.22 * (2.0 * R))
    n_nodes = FL.build_mesh(msh, sec["kind"], R, t_mesh, rf, Lz, lc_in=lc_in, lc_far=lc_far, layers=8)
    nodes, tets, tris = FL.read_msh(msh)
    notch_half = max(2.0 * rf, 1.5)
    res = {"key": sec["key"], "label": sec["label"], "kind": sec["kind"],
           "position": sec["position"], "d_large": sec["d_large"], "d_small": sec["d_small"],
           "r": sec["rf"], "t": sec["t_mesh"], "t1": sec.get("t1", 0.0),
           "d_notch": round(2.0 * rs_nom, 3), "t_mesh": sec["t_mesh"],
           "mesh": {"nodes": n_nodes, "tets": len(tets)},
           "kt_fem": {}, "alpha_din": sec["alpha"], "nom": {}, "alpha_over_kt": {},
           "fields": [], "node_info": sec.get("node_info"), "arc_cut": sec.get("arc_cut")}
    case_labels = {"axial": "轴向 σ_zz", "bending": "弯曲 σ_zz", "torsion": "扭转 τ"}
    for case in ("axial", "bending", "torsion"):
        inp = os.path.join(d, "m_%s.inp" % case)
        st = FL.write_inp(inp, nodes, tets, tris, case, R, rs_nom)
        rc, out = FL.run_ccx(inp, timeout=600)
        if rc != 0:
            res["kt_fem"][case] = None
            res["error"] = "ccx rc=%d %s" % (rc, out[-120:])
            continue
        dat = os.path.join(d, "m_%s.dat" % case)
        frd = os.path.join(d, "m_%s.frd" % case)
        ev = FL.evaluate(inp, dat, case, st["nom"], notch_half, frd)
        res["kt_fem"][case] = round(float(ev["kt"]), 3) if ev and ev["kt"] else None
        res["nom"][case] = round(st["nom"], 3)
        fimg = _field_image(sec, case, nodes, tris, frd, st["nom"], case_labels[case],
                            float(ev["kt"]) if ev and ev["kt"] else 1.0)
        if fimg:
            res["fields"].append({"case": case, "label": case_labels[case], "image": fimg})
    a = res["alpha_din"]
    k = res["kt_fem"]
    for nm, av, kv in (("sigma_zd", a["sigma_zd"], k.get("axial")), ("sigma_b", a["sigma_b"], k.get("bending")),
                       ("tau", a["tau"], k.get("torsion"))):
        res["alpha_over_kt"][nm] = round(av / kv, 3) if kv and av else None
    res["image"] = _mf_image(res)
    return res


def _run_child(cmd, raw: str, timeout: float, task=None, cwd=None):
    """跑 FEM 子进程：**独立进程组 + 轮询超时/取消**（SC-015）。

    返回 (rc, stdout, stderr, reason)：reason ∈ {None, "timeout", "cancelled"}。
    超时 / 取消时**杀整个进程组**（gmsh / ccx 是孙进程，只杀父进程会留孤儿继续吃 CPU）。
    subprocess.run(timeout=) 在超时时只 kill 直接子进程，做不到这一点。
    """
    import subprocess as _sp
    import threading
    proc = _sp.Popen(cmd, stdin=_sp.PIPE, stdout=_sp.PIPE, stderr=_sp.PIPE,
                     text=True, cwd=cwd, start_new_session=True)
    if task is not None:
        from app import fem_tasks
        fem_tasks.set_proc(task, proc)
    box = {}

    def _worker():
        try:
            box["out"], box["err"] = proc.communicate(input=raw)
        except Exception as exc:  # noqa: BLE001
            box["err"] = "%s: %s" % (type(exc).__name__, exc)

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    deadline = time.time() + timeout
    reason = None
    while True:
        # 先判取消/超时再判线程存活：set_proc() 里 cancel 会立刻杀进程，
        # 线程可能在下一轮 join 之间就结束 —— 早先写成 `while th.is_alive()` 时
        # 这一瞬间会让 reason 变成 None（取消被记成"正常结束"，2026-12-27 实锤 flaky）
        if task is not None and task.cancel.is_set():
            reason = "cancelled"
            break
        if time.time() > deadline:
            reason = "timeout"
            break
        if not th.is_alive():
            break
        th.join(0.25)
    if reason is not None:
        try:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        th.join(5.0)
    if task is not None:
        from app import fem_tasks
        fem_tasks.set_proc(task, None)
    return proc.returncode, (box.get("out") or ""), (box.get("err") or ""), reason


def run(req) -> dict:
    """入口：在子进程里跑 FEM（gmsh 只能在主线程初始化，FastAPI 同步端点在 threadpool 线程）。

    SC-015（2026-12-27）：
      · 任务登记（`app.fem_tasks`）：queued → running → done/failed/cancelled；
      · 同时运行数上限（信号量，默认 1）+ 全局文件锁（跨进程）；
      · 超时 / 取消 → 杀进程组；失败返回结构化 errors，**失败结果不进缓存**；
      · 子进程 stderr/stdout 摘要写 `shaftcalc.fem` 日志（单独管理）。
    相同请求命中磁盘缓存直接返回。
    """
    import json as _json
    import sys as _sys
    from app import fem_tasks
    from app.logging_setup import get_fem_logger

    flog = get_fem_logger()
    t0 = time.time()
    raw = req.model_dump_json()
    task = fem_tasks.new_task("fem")
    try:
        h = hashlib.sha256((FEM_VERSION + "|" + raw).encode()).hexdigest()[:24]
        cp = os.path.join(CACHE_DIR, h + ".json")
    except Exception:  # noqa: BLE001
        cp = None

    def _cached() -> dict | None:
        if not (cp and os.path.exists(cp)):
            return None
        try:
            with open(cp, encoding="utf-8") as f:
                cached = _json.load(f)
        except Exception:  # noqa: BLE001
            return None
        cached["cached"] = True
        cached["elapsed_s"] = 0.0
        cached["task_id"] = task.id
        return cached

    hit = _cached()
    if hit is not None:
        fem_tasks.finish(task, "done")
        hit["task"] = task.as_dict()
        return hit

    if not fem_tasks.acquire(task):
        cancelled = task.cancel.is_set()
        fem_tasks.finish(task, "cancelled" if cancelled else "failed",
                         "FEM 排队超时或被取消")
        msg = ("FEM 任务被取消" if cancelled
               else "FEM 排队超时（已有任务占用，等待上限 %.0fs）" % fem_tasks.WAIT_MAX_S)
        flog.warning("fem %s: %s", task.id, msg)
        return {"ok": False, "task_id": task.id, "task": task.as_dict(),
                "errors": [{"field": None,
                            "code": "fem_cancelled" if cancelled else "fem_busy",
                            "message": msg}]}
    try:
        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        from app.fem_lock import single_solver
        with single_solver():                  # 全局串行：同一时刻只跑 1 个 gmsh+ccx
            cached = _cached()                 # 排队期间可能已有同类请求写入缓存
            if cached is not None:
                fem_tasks.finish(task, "done")
                cached["task"] = task.as_dict()
                return cached
            rc, so, se, reason = _run_child(
                [_sys.executable, "-m", "app.fem_worker"], raw, timeout=900.0,
                task=task, cwd=backend_dir)

        if reason == "timeout":
            fem_tasks.finish(task, "failed", "FEM 计算超时(>900s)")
            flog.error("fem %s timeout (>900s) rc=%s", task.id, rc)
            return {"ok": False, "task_id": task.id, "task": task.as_dict(),
                    "errors": [{"field": None, "code": "fem_timeout",
                                "message": "FEM 计算超时(>900s)"}]}
        if reason == "cancelled":
            fem_tasks.finish(task, "cancelled", "用户取消")
            flog.warning("fem %s cancelled by user", task.id)
            return {"ok": False, "task_id": task.id, "task": task.as_dict(),
                    "errors": [{"field": None, "code": "fem_cancelled",
                                "message": "FEM 任务被取消（进程组已终止）"}]}

        for line in reversed(so.splitlines()):
            if line.startswith("@@FEM_JSON@@"):
                out = _json.loads(line[len("@@FEM_JSON@@"):])
                out["elapsed_s"] = round(time.time() - t0, 1)
                out["task_id"] = task.id
                if se.strip():
                    flog.info("fem %s child stderr (tail): %s", task.id, se.strip()[-800:])
                if out.get("ok"):
                    try:
                        if cp:
                            os.makedirs(CACHE_DIR, exist_ok=True)
                            with open(cp, "w", encoding="utf-8") as f:
                                _json.dump(out, f, ensure_ascii=False)
                    except Exception:  # noqa: BLE001
                        pass
                    fem_tasks.finish(task, "done")
                else:
                    fem_tasks.finish(task, "failed", "; ".join(
                        e.get("message", "") for e in (out.get("errors") or []))[:300])
                out["task"] = task.as_dict()
                return out

        # 子进程退出但没有 @@FEM_JSON@@（崩溃/被 OOM 杀等）：结构化错误 + 日志
        tail = ((se or so) or "")[-400:]
        fem_tasks.finish(task, "failed", "rc=%s" % rc)
        flog.error("fem %s child failed rc=%s: %s", task.id, rc, tail)
        return {"ok": False, "task_id": task.id, "task": task.as_dict(),
                "errors": [{"field": None, "code": "fem_failed",
                            "message": "FEM 子进程失败 rc=%s: %s" % (rc, tail)}]}
    finally:
        fem_tasks.release(task)


def _run_local(req) -> dict:
    """req: CalculateRequest。返回 FEM 档 JSON。"""
    t0 = time.time()
    from app.service import run_calculation
    payload, _w, _el = run_calculation(req)
    sf = payload.get("safety_factors") or {}

    secs = []
    bad = []
    for key, v in sf.items():
        if not isinstance(v, dict):
            continue
        if key.startswith("undercut") and v.get("alpha_sigma_b") and v.get("d_large") and v.get("d_small"):
            r = float(v.get("r") or 0.0)
            d_lg, d_sm = float(v["d_large"]), float(v["d_small"])
            half_step = (d_lg - d_sm) / 2.0
            t_tot = float(v.get("t") or half_step)
            t1 = t_tot - half_step
            if r <= 0.0:
                bad.append({"key": key, "reason": "退刀槽标准 '-'：r=0/t1=0（无退刀槽，DIN α=1）→ 不做 FEM"})
                continue
            # DIN α 的几何口径：台阶圆角，深度 = 总深度 t = step/2 + t1，圆角 r，
            # 净截面按槽底 d_notch = d_small - 2*t1（= 2*(d_large/2 - t)）。
            # FEM 必须用同一个 t（不是只用 step/2），否则 r > step/2 的退刀槽建不出圆角。
            # r ≥ t 时圆角放不进缺口深度：槽底仍按 t，圆弧在肩面外缘收口（不与肩面相切，
            # 见 fem_local.build_mesh 的 r≥t 分支）——不再 skip。
            kind = "shoulder"
            rs_nom = d_lg / 2.0 - t_tot
            cut = (r >= t_tot - 1e-9)
            secs.append({
                "key": key, "label": "退刀槽/台阶圆角", "kind": kind,
                "position": float(v.get("position") or 0.0),
                "d_large": d_lg, "d_small": d_sm,
                "R": d_lg / 2.0, "rs": d_sm / 2.0, "rs_nom": rs_nom,
                "rf": r, "t_mesh": t_tot, "t1": t1,
                "alpha": {"sigma_zd": v.get("alpha_sigma_zd"), "sigma_b": v.get("alpha_sigma_b"),
                          "tau": v.get("alpha_tau")},
                "node_info": "DIN509: r=%.3g, t1=%.3g, t=step/2+t1=%.3g, d_notch=%.3g%s"
                             % (r, t1, t_tot, 2.0 * rs_nom,
                                "；r≥t：圆弧与槽底相切、肩面外缘收口（不与肩面相切）" if cut else ""),
                "arc_cut": bool(cut),
            })
        elif key == "u_notch" and v.get("alpha_sigma_b") and v.get("d_large"):
            d_lg = float(v["d_large"])
            d_sm = float(v["d_small"])
            secs.append({
                "key": key, "label": "U 形环槽", "kind": "groove",
                "position": float(v.get("position") or 0.0),
                "d_large": d_lg, "d_small": d_sm,
                "R": d_lg / 2.0, "rs": d_sm / 2.0, "rs_nom": d_sm / 2.0,
                "rf": float(v["r"]), "t_mesh": float(v["t"]), "t1": 0.0,
                "alpha": {"sigma_zd": v.get("alpha_sigma_zd"), "sigma_b": v.get("alpha_sigma_b"),
                          "tau": v.get("alpha_tau")},
                "node_info": "槽深 t=%.3g, 槽底 r=%.3g" % (float(v["t"]), float(v["r"])),
            })

    skipped = list(bad)
    for key in sf:
        if key in ("u_notch",) or key.startswith("undercut"):
            continue
        skipped.append({"key": key, "reason": "非轴对称缺口（平键/花键/销孔/其他）→ 用 DIN 743 标准公式，未做 FEM"})

    if len(secs) > MAX_SECTIONS:
        skipped.extend({"key": s["key"], "reason": "超过 %d 个缺口上限，未算" % MAX_SECTIONS} for s in secs[MAX_SECTIONS:])
        secs = secs[:MAX_SECTIONS]

    results = []
    with tempfile.TemporaryDirectory(prefix="shaftfem_") as tmp:
        for s in secs:
            try:
                r = _run_section(s, tmp)
                results.append(r)
                log.debug("[fem] %s %.3f Kt=%s" % (r["key"], r["position"], r["kt_fem"]))
            except Exception as exc:  # noqa: BLE001
                log.debug("[fem] section fail %s: %s" % (s.get("key"), exc))
                results.append({"key": s["key"], "label": s["label"], "position": s["position"],
                                "error": "%s: %s" % (type(exc).__name__, exc)})

    # SC-015：任何一个缺口算挂 → ok=False + 结构化 errors（失败任务不许显示完整成功）
    failed = [r for r in results if r.get("error")]
    errors = [{"field": None, "code": "fem_section_failed",
               "message": "%s@%.1fmm: %s" % (r.get("key"), float(r.get("position") or 0.0),
                                             r.get("error"))}
              for r in failed]
    for e in errors:
        log.error("FEM 缺口失败: %s", e["message"])
    return {"ok": not failed, "status": "ok" if not failed else
            ("failed" if len(failed) == len(results) else "partial"),
            "errors": errors,
            "elapsed_s": round(time.time() - t0, 1), "sections": results,
            "skipped": skipped,
            "meta": {"tool": "gmsh + calculix", "version": FEM_VERSION,
                     "model": "半周(180°)回转局部 3D 模型，C3D10；退刀槽=台阶圆角，深度取 DIN 口径总深度 t=step/2+t1、圆角 r",
                     "kt_def": "Kt = 缺口根部最大应力 / 净截面(d_notch=d_small−2t1)名义应力",
                     "note": "FEM 与 DIN 743 数值结果并列参考；标准法仍为签核口径；FEM 几何与 DIN α 同源（总深度 t=step/2+t1，圆角 r，r≥t 时圆弧在肩面外缘收口、不与肩面相切），不含退刀槽回程斜坡。"}}

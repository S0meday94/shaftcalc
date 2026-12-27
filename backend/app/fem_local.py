#!/usr/bin/env python3
"""shaftcalc 局部截面 FEM 校核（v1）

轴对称缺口（环形槽 / 台阶圆角）→ 半周(180°) 回转 3D 局部模型
→ gmsh 网格（二阶四面体）→ CalculiX 求解 → Kt（轴向 / 弯曲 / 扭转）。

设计要点
--------
* 只处理回转对称缺口（U 形环槽 / 退刀槽族）。平键、花键、横向销孔等非轴对称
  缺口不在本模块，由标准公式（DIN 743）负责。
* 半周模型 BC：弯曲/拉压取对称面 u_y=0；扭转取反对称面 u_x=u_z=0。
* 端面载荷用一致的线性分布（轴向/弯曲 = a + b·x，扭转 = c·r），**严格平衡**
  （合力与合力矩为零）后再求解 —— 端面面积不等（台阶）时不能简单 put 单位面力。
* Kt 定义：缺口净截面名义应力归一化。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile

import numpy as np

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.fem_local")

E_MOD = 210000.0
NU = 0.3


# --------------------------------------------------------------------------
# 几何
# --------------------------------------------------------------------------
def build_mesh(msh_path: str, kind: str, R: float, t: float, rf: float, Lz: float,
               lc_in: float, lc_far: float, layers: int = 6) -> int:
    """gmsh API 建 2D 剖面 → 绕 z 轴回转 π → 3D 网格（二阶 tet）。

    kind='groove'    : 对称环形槽，轴径 2R，槽深 t，槽底半径 rf（U 形环槽）
    kind='shoulder'  : 台阶轴（大端半径 R，深度 t → 小端 R-t），过渡圆角 rf。
                       退刀槽也走这条：t 传 DIN 口径的总深度 t=step/2+t1，
                       小端半径 R-t 即槽底/净截面 d_notch/2（与 DIN α 同源）
    返回节点数。
    """
    import gmsh
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("local")
        occ = gmsh.model.occ

        def P(x, z):
            return occ.addPoint(x, 0.0, z)

        if kind == "groove":
            ents = []
            if t >= rf:
                w = rf
                rc = R - t + rf
                p1, p2, p3, p4 = P(0, -Lz), P(R, -Lz), P(R, -w), P(rc, -w)
                pc, pm = P(rc, 0.0), P(R - t, 0.0)
                p5, p6, p7, p8 = P(rc, w), P(R, w), P(R, Lz), P(0, Lz)
                ents = [occ.addLine(p1, p2), occ.addLine(p2, p3), occ.addLine(p3, p4),
                        occ.addCircleArc(p4, pc, pm), occ.addCircleArc(pm, pc, p5),
                        occ.addLine(p5, p6), occ.addLine(p6, p7), occ.addLine(p7, p8),
                        occ.addLine(p8, p1)]
            else:
                w = math.sqrt(max(0.0, 2.0 * rf * t - t * t))
                rc = R - t + rf
                p1, p2, p3 = P(0, -Lz), P(R, -Lz), P(R, -w)
                pc, pm = P(rc, 0.0), P(R - t, 0.0)
                p4, p5, p6 = P(R, w), P(R, Lz), P(0, Lz)
                ents = [occ.addLine(p1, p2), occ.addLine(p2, p3),
                        occ.addCircleArc(p3, pc, pm), occ.addCircleArc(pm, pc, p4),
                        occ.addLine(p4, p5), occ.addLine(p5, p6), occ.addLine(p6, p1)]
            arc_c, arc_r = (rc, 0.0), rf
        elif kind == "shoulder":
            Rs = R - t
            if rf >= t - 1e-12:
                # r 放不进缺口深度 t（如 DIN509E 表 r=1.6、台阶总深 t=1.3）：
                # 圆角不能同时与肩面/槽底相切。槽底仍按 t（Rb=R-t），圆弧半径 rf 与
                # 槽底相切、另一端在肩面外缘 (R, 0) 收口（与肩面无相切）。
                h = math.sqrt(max(0.0, rf * rf - (rf - t) ** 2))
                p1, p2 = P(0, -Lz), P(Rs, -Lz)
                p3 = P(Rs, -h)
                pc = P(Rs + rf, -h)
                p4 = P(R, 0.0)
                p5, p6 = P(R, Lz), P(0, Lz)
                ents = [occ.addLine(p1, p2), occ.addLine(p2, p3),
                        occ.addCircleArc(p3, pc, p4), occ.addLine(p4, p5),
                        occ.addLine(p5, p6), occ.addLine(p6, p1)]
                arc_c, arc_r = (Rs + rf, -h), rf
            else:
                p1, p2, p3 = P(0, -Lz), P(Rs, -Lz), P(Rs, -rf)
                pc = P(Rs + rf, -rf)
                p4, p5, p6, p7 = P(Rs + rf, 0.0), P(R, 0.0), P(R, Lz), P(0, Lz)
                ents = [occ.addLine(p1, p2), occ.addLine(p2, p3), occ.addCircleArc(p3, pc, p4),
                        occ.addLine(p4, p5), occ.addLine(p5, p6), occ.addLine(p6, p7),
                        occ.addLine(p7, p1)]
                arc_c, arc_r = (Rs + rf, -rf), rf
        else:
            raise ValueError(kind)

        surf = occ.addPlaneSurface([occ.addCurveLoop(ents)])
        occ.revolve([(2, surf)], 0, 0, 0, 0, 0, 1, math.pi, numElements=[layers])
        occ.synchronize()

        def dist_notch(r, z):
            """到缺口圆弧的径向距离（负/正都取绝对值）——只用于控制网格尺寸。"""
            return abs(math.hypot(r - arc_c[0], z - arc_c[1]) - arc_r)

        for dim, tag in gmsh.model.getEntities(0):
            x, y, z = gmsh.model.getValue(0, tag, [])
            rr = math.hypot(x, y)
            d = dist_notch(rr, z)
            lc = lc_in if d <= 0.6 * rf else min(lc_far, lc_in + (d - 0.6 * rf) * 2.0)
            gmsh.model.mesh.setSize([(0, tag)], lc)

        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.optimize("HighOrder")
        gmsh.write(msh_path)
        n = len(gmsh.model.mesh.getNodes()[0])
    finally:
        try:
            gmsh.finalize()
        except Exception:
            pass
    return n


# --------------------------------------------------------------------------
# msh2 → inp
# --------------------------------------------------------------------------
def read_msh(path: str):
    lines = open(path, encoding="utf-8").read().splitlines()
    nodes, elems = {}, []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s == "$Nodes":
            n = int(lines[i + 1])
            for k in range(n):
                p = lines[i + 2 + k].split()
                nodes[int(p[0])] = (float(p[1]), float(p[2]), float(p[3]))
            i += 2 + n
        elif s == "$Elements":
            n = int(lines[i + 1])
            for k in range(n):
                p = lines[i + 2 + k].split()
                elems.append((int(p[1]), [int(x) for x in p[3 + int(p[2]):]]))
            i += 2 + n
        else:
            i += 1
    # gmsh tet10 中边顺序 [01,12,02,03,23,13] → ccx C3D10 [01,12,02,03,13,23]
    tets = [[e[0], e[1], e[2], e[3], e[4], e[5], e[6], e[7], e[9], e[8]]
            for et, e in elems if et == 11]
    tris = [e for et, e in elems if et == 9]
    return nodes, tets, tris


def _face_geom(nodes, e):
    a, b, c = [np.array(nodes[k]) for k in e[:3]]
    cr = np.cross(b - a, c - a)
    A = 0.5 * float(np.linalg.norm(cr))
    cen = (a + b + c) / 3.0
    return A, cen


def write_inp(inp_path: str, nodes, tets, tris, case: str, R: float, rs: float):
    """写 CalculiX 输入。case ∈ axial / bending / torsion。

    端面载荷严格平衡：轴向=均匀面力、弯曲=线性 σ(x)、扭转=线性 τ(r)。
    """
    zs = [v[2] for v in nodes.values()]
    zmin, zmax = min(zs), max(zs)
    tol = 1e-5 * max(1.0, abs(zmax - zmin))

    def near(v, val):
        return abs(v - val) < tol

    plane = [k for k, v in nodes.items() if abs(v[1]) < 1e-3]
    topf = [e for e in tris if all(near(nodes[k][2], zmax) for k in e)]
    botf = [e for e in tris if all(near(nodes[k][2], zmin) for k in e)]

    def face_stats(faces):
        A = sx = sxx = sr = sr2 = 0.0
        for e in faces:
            Af, cen = _face_geom(nodes, e)
            A += Af; sx += cen[0] * Af; sxx += cen[0] ** 2 * Af
            r = math.hypot(cen[0], cen[1])
            sr += r * Af; sr2 += r * r * Af
        return A, sx, sxx, sr, sr2

    At, sxt, sxxt, srt, sr2t = face_stats(topf)
    Ab, sxb, sxxb, srb, sr2b = face_stats(botf)

    # 端面面力函数（返回作用于 (x,y,z) 的面向量，按面积分）
    if case == "axial":
        F_ax = 1.0 * At
        def tr_top(x, y, z): return np.array([0.0, 0.0, 1.0])
        def tr_bot(x, y, z): return np.array([0.0, 0.0, -F_ax / Ab])
        M_top = 0.0
    elif case == "bending":
        # 顶面 σ_zz = x（弯矩 M_top = ∫x²dA = sxxt）
        M_top = sxxt
        def tr_top(x, y, z): return np.array([0.0, 0.0, x])
        # 底面：a + b·x 使合力=-F_top 且合力矩=-M_top
        # 解 [Ab sxb; sxb sxxb] [a;b] = [-sxt; -sxxt]（注意顶面 σ=x → F_top=sxt, M_top=sxxt）
        A2 = np.array([[Ab, sxb], [sxb, sxxb]])
        rhs = np.array([-sxt, -sxxt])
        a, b = np.linalg.solve(A2, rhs)
        def tr_bot(x, y, z): return np.array([0.0, 0.0, a + b * x])
    elif case == "torsion":
        T_top = srt          # τ=1 时的扭矩 ∫r dA
        c = -T_top / srb
        def tr_top(x, y, z):
            r = math.hypot(x, y)
            return np.array([-y, x, 0.0]) / max(r, 1e-9) * 1.0
        def tr_bot(x, y, z):
            r = math.hypot(x, y)
            return np.array([-y, x, 0.0]) / max(r, 1e-9) * c
        M_top = T_top
    else:
        raise ValueError(case)

    # 累积节点力（仅角点 3 个）
    F = {}
    Ftop = {}
    for fi, (faces, tr) in enumerate(((topf, tr_top), (botf, tr_bot))):
        for e in faces:
            A, cen = _face_geom(nodes, e)
            f = tr(cen[0], cen[1], cen[2]) * (A / 3.0)
            for k in e[:3]:
                F[k] = F.get(k, np.zeros(3)) + f
                if fi == 0:
                    Ftop[k] = Ftop.get(k, np.zeros(3)) + f

    L = ["*HEADING", "shaftcalc local fem"]
    L.append("*NODE")
    for k in sorted(nodes):
        x, y, z = nodes[k]
        L.append("%d, %.5f, %.5f, %.5f" % (k, x, y, z))
    L.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for n, e in enumerate(tets, 1):
        L.append("%d, %s" % (n, ", ".join(str(x) for x in e)))
    for name, ids in (("PLANE", plane),):
        L.append("*NSET, NSET=%s" % name)
        for j in range(0, len(ids), 16):
            L.append(", ".join(str(x) for x in ids[j:j + 16]))
    L.append("*MATERIAL, NAME=STEEL\n*ELASTIC\n%.1f, %.3f\n*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL" % (E_MOD, NU))
    L.append("*STEP\n*STATIC\n*BOUNDARY")
    if case == "torsion":
        L.append("PLANE, 1, 1, 0.\nPLANE, 3, 3, 0.")
    else:
        L.append("PLANE, 2, 2, 0.")
    cand = [k for k in plane if near(nodes[k][2], zmin)]
    edge_node = max(cand, key=lambda k: abs(nodes[k][0])) if cand else None
    axnode = min(nodes, key=lambda k: nodes[k][0] ** 2 + nodes[k][1] ** 2 + (nodes[k][2] - zmin) ** 2)
    if case == "torsion":
        if edge_node:
            L.append("%d, 2, 2, 0." % edge_node)
    else:
        L.append("%d, 1, 1, 0.\n%d, 3, 3, 0." % (axnode, axnode))
        if edge_node:
            L.append("%d, 3, 3, 0." % edge_node)
    L.append("*CLOAD")
    for k in sorted(F):
        v = F[k]
        for d, nm in ((1, v[0]), (2, v[1]), (3, v[2])):
            if abs(nm) > 1e-12:
                L.append("%d, %d, %.6f" % (k, d, nm))
    L.append("*EL PRINT, ELSET=EALL\nS")
    L.append("*NODE FILE\nS")
    L.append("*END STEP")
    open(inp_path, "w", encoding="utf-8").write("\n".join(L) + "\n")

    # 校验：合力、合力矩
    Fsum = np.sum(list(F.values()), axis=0)
    Msum = np.zeros(3)
    for k, v in F.items():
        Msum += np.cross(np.array(nodes[k]), v)
    # 净截面名义应力：由顶面实际施加的合力/矩反推（半模型 → 半截面 → 应力相同）
    Fz0 = sum(v[2] for v in Ftop.values())
    My0 = sum(v[2] * nodes[k][0] for k, v in Ftop.items())
    Tz0 = sum(nodes[k][0] * v[1] - nodes[k][1] * v[0] for k, v in Ftop.items())
    if case == "axial":
        nom = Fz0 / (0.5 * math.pi * rs ** 2)
    elif case == "bending":
        nom = My0 / (math.pi * (2.0 * rs) ** 3 / 64.0)
    else:
        nom = Tz0 / (math.pi * (2.0 * rs) ** 3 / 32.0)
    return {"A_top": At, "A_bot": Ab, "F_res": float(np.linalg.norm(Fsum)),
            "M_res": Msum.tolist(), "M_top": M_top, "nom": nom}


def run_ccx(inp_path: str, timeout: int = 600):
    # cwd 设为 inp 所在临时目录：ccx 会在当前目录写 spooles.out，避免污染仓库工作目录
    r = subprocess.run(["ccx", "-i", inp_path[:-4]], capture_output=True, text=True, timeout=timeout,
                       cwd=os.path.dirname(os.path.abspath(inp_path)))
    return r.returncode, (r.stdout + r.stderr)[-400:]


def parse_dat(dat_path: str):
    txt = open(dat_path, encoding="utf-8", errors="ignore").read().splitlines()
    start = None
    for i, l in enumerate(txt):
        if "stresses" in l.lower() and "sxx" in l:
            start = i
            break
    if start is None:
        return np.zeros((0, 8))
    rows = []
    for l in txt[start + 1:]:
        p = l.split()
        if len(p) == 8:
            try:
                rows.append([float(x) for x in p])
            except ValueError:
                break
        elif rows and not l.strip():
            break
    return np.array(rows)


def parse_frd_stress(frd_path: str):
    """读 CalculiX .frd 的 STRESS 块（节点外推应力）→ {nid: (sxx,syy,szz,sxy,syz,szx)}。"""
    out = {}
    if not os.path.exists(frd_path):
        return out
    lines = open(frd_path, encoding="utf-8", errors="ignore").read().splitlines()
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].startswith(" -4") and "STRESS" in lines[i]:
            i += 1
            while i < n and lines[i].startswith(" -5"):
                i += 1
            while i < n and lines[i].startswith(" -1"):
                l = lines[i]
                try:
                    nid = int(l[3:13])
                    comps = [float(l[13 + 12 * k: 25 + 12 * k]) for k in range(6)]
                    out[nid] = comps
                except Exception:  # noqa: BLE001
                    pass
                i += 1
            continue
        i += 1
    return out


def parse_frd_disp(frd_path: str):
    """读 CalculiX .frd 的 DISP 块（节点位移）→ {nid: (ux,uy,uz)}，单位 mm。"""
    out = {}
    if not os.path.exists(frd_path):
        return out
    lines = open(frd_path, encoding="utf-8", errors="ignore").read().splitlines()
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].startswith(" -4") and "DISP" in lines[i]:
            i += 1
            while i < n and lines[i].startswith(" -5"):
                i += 1
            while i < n and lines[i].startswith(" -1"):
                l = lines[i]
                try:
                    nid = int(l[3:13])
                    comps = [float(l[13 + 12 * k: 25 + 12 * k]) for k in range(3)]
                    out[nid] = comps
                except Exception:  # noqa: BLE001
                    pass
                i += 1
            continue
        i += 1
    return out


def evaluate(inp: str, dat: str, case: str, nom: float, notch_half_len: float, frd: str = None):
    """缺口区最大应力 → Kt（除以净截面名义应力）。

    优先用 .frd 节点外推应力（收敛性好，消除积分点采样的网格散布）；
    没有 .frd 时退回 .dat 积分点应力。"""
    lines = open(inp, encoding="utf-8").read().splitlines()
    nodes = {}
    i = lines.index("*NODE") + 1
    while not lines[i].startswith("*"):
        p = lines[i].split(",")
        nodes[int(p[0])] = np.array([float(p[1]), float(p[2]), float(p[3])])
        i += 1
    if frd and os.path.exists(frd):
        st = parse_frd_stress(frd)
        vals = []
        for nid, s in st.items():
            q = nodes.get(nid)
            if q is None or abs(q[2]) >= notch_half_len:
                continue
            vals.append(math.hypot(s[5], s[4]) if case == "torsion" else abs(s[2]))
        if vals:
            vmax = float(max(vals))
            return {"max": vmax, "nom": nom, "kt": (vmax / nom) if nom else None, "method": "nodal-frd"}
    el = []
    i = lines.index("*ELEMENT, TYPE=C3D10, ELSET=EALL") + 1
    while not lines[i].startswith("*"):
        p = [int(x) for x in lines[i].split(",")]
        el.append(p[1:])
        i += 1
    cen = {n + 1: np.mean([nodes[k] for k in e], axis=0) for n, e in enumerate(el)}
    a = parse_dat(dat)
    if len(a) == 0:
        return None
    cz = np.array([cen[int(e)][2] for e in a[:, 0]])
    sel = np.abs(cz) < notch_half_len
    sig = np.abs(a[:, 4])                                   # σ_zz
    tau = np.sqrt(a[:, 6] ** 2 + a[:, 7] ** 2)              # √(τ_xz²+τ_yz²)
    val = tau if case == "torsion" else sig
    vmax = float(val[sel].max())
    return {"max": vmax, "nom": nom, "kt": (vmax / nom) if nom else None}


if __name__ == "__main__":
    import time
    t0 = time.time()
    R, t, rf, Lz = 27.5, 5.0, 1.6, 165.0
    import atexit, shutil
    d = tempfile.mkdtemp(prefix="femtest_")
    atexit.register(shutil.rmtree, d, True)
    msh = os.path.join(d, "m.msh")
    n = build_mesh(msh, "shoulder", R, t, rf, Lz, lc_in=rf / 4, lc_far=12.0)
    nodes, tets, tris = read_msh(msh)
    log.debug("nodes %s tets %s %.1fs", n, len(tets), time.time() - t0)
    for case in ("axial", "bending", "torsion"):
        inp = os.path.join(d, "m_%s.inp" % case)
        st = write_inp(inp, nodes, tets, tris, case, R, R - t)
        rc, out = run_ccx(inp)
        log.debug("%s rc=%s balance=%s %s %.1fs", case, rc, st["F_res"], st["M_res"], time.time() - t0)

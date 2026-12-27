#!/usr/bin/env python3
"""shaftcalc 整轴 3D FEM（第二档）。

半周 (180°) 整轴模型：剖面 = 各轴段圆柱 + DIN 509 退刀槽槽型
（槽底 d_notch = d_small - 2·t1，圆角 r；r ≥ t 时圆弧在肩面外缘收口，同 2D 局部档）。

载荷分解成两个工况（同一网格、线性叠加）：
  case "sym"  （对称：u_y=0 于 y=0 切面）
      齿轮切向力 F_t 沿 x、齿轮轴向力 F_a 沿 z
  case "anti" （反对称：u_x=u_z=0 于 y=0 切面）
      齿轮径向力 F_r 沿 y、轴向力偏心弯矩 M0 = F_a·dm/2（沿齿轮带线性分布）、
      齿轮带/键带扭矩（周向剪切面力，按扭矩图斜率分布）
边界：轴承带节点径向约束 u_r=0（*TRANSFORM TYPE=C）；DE 轴承带 u_z=0。
结果：两工况应力张量叠加 → von Mises；逐缺口区最大值 + 梁名义对比 + 中截面云图。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import time

import numpy as np

from . import fem_local as FL

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.fem_shaft")

S3D_VERSION = "v1.9-shaft3d-defscale"
E_MOD = 206000.0
NU = 0.3
LAYERS = 8
LC_DIV = 4.0
CACHE_DIR = os.environ.get("SHAFTCALC_FEM3D_CACHE_DIR") or os.path.expanduser("~/.cache/shaftcalc_fem3d")
SCENE_DIR = os.path.expanduser("~/.cache/shaftcalc_fem3d_scene")
MAX_DOF_WARN = 260000


# --------------------------------------------------------------------------
# 剖面（半截面：r(z)）
# --------------------------------------------------------------------------
def _notch_items_large_left(p, R, Rs, r, t1, t):
    """大端在左 (z<p)、小端在右的退刀槽剖面（从 (R,p) 到 (Rs, ·)）。

    返回 (items, z_end, ext)：
      items: [("line", a, b) | ("arc", a, center, b)]，(r,z) 坐标
      z_end : 小端圆柱起点（在 p 右侧）
      ext   : 槽型在 z 方向占到的最大位置 (≥ z_end)
    """
    items = []
    if r <= 1e-12:
        # 标准 "-"：无圆角、无槽
        items.append(("line", (R, p), (Rs, p)))
        return items, p, p
    Rb = R - t                                  # 槽底半径 = Rs - t1
    if r >= t - 1e-12:
        # 圆角放不进缺口深度（DIN509E 表值 r 可能 > t）：槽底仍按 t，
        # 圆弧与槽底相切、在肩面外缘 (R,p) 收口（不与肩面相切）
        h = math.sqrt(max(0.0, r * r - (r - t) ** 2))
        items.append(("arc", (R, p), (Rb + r, p + h), (Rb, p + h)))
    else:
        items.append(("line", (R, p), (Rb + r, p)))
        items.append(("arc", (Rb + r, p), (Rb + r, p + r), (Rb, p + r)))
        h = r
    z = p + h
    Lflat = max(0.5 * r, 0.3)                   # 槽底平段
    z2 = z + Lflat
    items.append(("line", (Rb, z), (Rb, z2)))
    if t1 > 1e-12:
        rho = t1 / 2.0                           # 槽底回小端的半圆弧（相切两侧）
        items.append(("arc", (Rb, z2), (Rb + rho, z2), (Rb + rho, z2 + rho)))
        items.append(("arc", (Rb + rho, z2 + rho), (Rb + rho, z2), (Rs, z2)))
        ext = z2 + rho
    else:
        ext = z2
    return items, z2, ext


def _it_start(it):
    return it[1]


def _it_end(it):
    return it[2] if it[0] == "line" else it[3]


def build_profile(segments, unders):
    """segments:[{length, diameter}], unders: compute_undercut_geometry 输出（n-1 条）。

    返回 (items, zones)；zones = [(zlo, zhi, rf)]（缺口 z 区间，供网格加密）。
    """
    n = len(segments)
    diams = [float(s["diameter"]) for s in segments]
    lens = [float(s["length"]) for s in segments]
    items, zones = [], []
    cur = (diams[0] / 2.0, 0.0)
    z = 0.0
    for i in range(n):
        p = z + lens[i]
        r_i = diams[i] / 2.0
        if i == n - 1:
            items.append(("line", cur, (r_i, p)))
            cur = (r_i, p)
            break
        u = unders[i]
        R = max(diams[i], diams[i + 1]) / 2.0
        Rs = min(diams[i], diams[i + 1]) / 2.0
        r_f = float(u.get("r") or 0.0)
        t1 = float(u.get("t1") or 0.0)
        tt = float(u.get("t") or (R - Rs + t1))
        if diams[i] > diams[i + 1]:
            # 大端在左 → 槽型在 z>p 侧
            items.append(("line", cur, (R, p)))
            ni, z_end, ext = _notch_items_large_left(p, R, Rs, r_f, t1, tt)
            items += ni
            cur = _it_end(ni[-1])
            zones.append((p, max(ext, p + 1e-6), max(r_f, 0.1)))
        else:
            # 大端在右 → 镜像（槽型在 z<p 侧）
            ni0, _, ext = _notch_items_large_left(0.0, R, Rs, r_f, t1, tt)
            mi = []
            for it in reversed(ni0):
                if it[0] == "line":
                    a, b = it[1], it[2]
                    # 镜像后方向也要反过来：起点=mirror(b)，终点=mirror(a)
                    mi.append(("line", (b[0], p - b[1]), (a[0], p - a[1])))
                else:
                    a, c, b = it[1], it[2], it[3]
                    mi.append(("arc", (b[0], p - b[1]), (c[0], p - c[1]), (a[0], p - a[1])))
            items.append(("line", cur, _it_start(mi[0])))
            items += mi
            cur = _it_end(mi[-1])
            zones.append((p - ext, p, max(r_f, 0.1)))
        z = p
    return items, zones


def build_mesh(msh_path, segments, unders, layers=LAYERS, lc_div=LC_DIV, lc_bulk=None):
    """整轴半周回转网格（二阶 C3D10）。返回 (n_nodes, n_elems, info)。"""
    import gmsh
    items, zones = build_profile(segments, unders)
    L = sum(float(s["length"]) for s in segments)
    Rmax = max(float(s["diameter"]) for s in segments) / 2.0
    if lc_bulk is None:
        lc_bulk = max(5.0, 0.16 * 2.0 * Rmax)   # ≈ 8.8 mm @ d55
    rf_min = min(z[2] for z in zones) if zones else 1.0
    lc_in = max(0.12, rf_min / lc_div)

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("shaft3d")
        occ = gmsh.model.occ

        def P(x, z):
            return occ.addPoint(x, 0.0, z)

        ents = []
        p_axis0 = P(0.0, 0.0)
        p_cur = P(items[0][1][0], items[0][1][1])
        ents.append(occ.addLine(p_axis0, p_cur))
        for it in items:
            if it[0] == "line":
                b = it[2]
                pn = P(b[0], b[1])
                ents.append(occ.addLine(p_cur, pn))
                p_cur = pn
            else:
                c, b = it[2], it[3]
                pc = P(c[0], c[1])
                pb = P(b[0], b[1])
                ents.append(occ.addCircleArc(p_cur, pc, pb))
                p_cur = pb
        p_axisL = P(0.0, L)
        ents.append(occ.addLine(p_cur, p_axisL))
        ents.append(occ.addLine(p_axisL, p_axis0))
        surf = occ.addPlaneSurface([occ.addCurveLoop(ents)])
        occ.revolve([(2, surf)], 0, 0, 0, 0, 0, 1, math.pi, numElements=[layers])
        occ.synchronize()

        # 尺寸场：距缺口（z 落在 zones 内的环形曲线）越近越细
        try:
            curves = [tag for dim, tag in gmsh.model.getEntities(1)]
            sel = []
            for tag in curves:
                xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(1, tag)
                zc = 0.5 * (zmin + zmax)
                if zmax - zmin < 1e-3 and any(zlo - 0.05 <= zc <= zhi + 0.05 for zlo, zhi, _ in zones):
                    sel.append(tag)
            if sel:
                fd = gmsh.model.mesh.field.add("Distance")
                gmsh.model.mesh.field.setNumbers(fd, "CurvesList", sel)
                gmsh.model.mesh.field.setNumber(fd, "Sampling", 80)
                ft = gmsh.model.mesh.field.add("Threshold")
                gmsh.model.mesh.field.setNumber(ft, "InField", fd)
                gmsh.model.mesh.field.setNumber(ft, "SizeMin", lc_in)
                gmsh.model.mesh.field.setNumber(ft, "SizeMax", lc_bulk)
                gmsh.model.mesh.field.setNumber(ft, "DistMin", 0.4 * rf_min)
                gmsh.model.mesh.field.setNumber(ft, "DistMax", 3.0 * rf_min)
                gmsh.model.mesh.field.setNumber(ft, "StopAtDistMax", 0)
                gmsh.model.mesh.field.setAsBackgroundMesh(ft)
                gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
                gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
                gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        except Exception as exc:  # noqa: BLE001
            log.debug("[shaft3d] size field fail: %s", exc)

        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.optimize("HighOrder")
        gmsh.write(msh_path)
        n_nodes = len(gmsh.model.mesh.getNodes()[0])
        _et, _etag, _enodes = gmsh.model.mesh.getElements(3)
        n_el = int(sum(len(a) for a in _etag))
    finally:
        try:
            gmsh.finalize()
        except Exception:  # noqa: BLE001
            pass
    info = {"lc_in": round(lc_in, 3), "lc_bulk": round(lc_bulk, 2), "layers": layers, "zones": zones}
    return n_nodes, n_el, info


# --------------------------------------------------------------------------
# 载荷 / 边界
# --------------------------------------------------------------------------
def _seg_radius(segments, z):
    """z 所在轴段的半径（用于找表面三角形）。"""
    acc = 0.0
    for s in segments:
        acc += float(s["length"])
        if z <= acc + 1e-9:
            return float(s["diameter"]) / 2.0
    return float(segments[-1]["diameter"]) / 2.0


def _band_tris(nodes, tris, zlo, zhi, segments):
    out = []
    for e in tris:
        p = [nodes[k] for k in e[:3]]
        zc = sum(q[2] for q in p) / 3.0
        if not (zlo <= zc <= zhi):
            continue
        rr = _seg_radius(segments, zc)
        if all(abs(math.hypot(q[0], q[1]) - rr) < 1e-2 for q in p):
            out.append(e)
    return out


def _tri_area_cen(nodes, e):
    a, b, c = [np.asarray(nodes[k]) for k in e[:3]]
    cr = np.cross(b - a, c - a)
    A = 0.5 * float(np.linalg.norm(cr))
    return A, (a + b + c) / 3.0


def _add_face_forces(F, nodes, faces, fn):
    """fn(cen, A) -> 面力向量（总力）；按 1/3 分配到三节点。"""
    for e in faces:
        A, cen = _tri_area_cen(nodes, e)
        f = fn(cen, A) * (A if False else 1.0)
        for k in e[:3]:
            F[k] = F.get(k, np.zeros(3)) + f / 3.0


def _make_loads(nodes, tris, segments, gears, td, res, bears):
    """返回 (F_sym, F_anti)：{nid: np.array(3)}。

    齿轮带：横向力（sym: F_t 沿 x / anti: F_r 沿 y + 偏心弯矩）、
    轴向力（sym: 沿 z）、扭矩（anti：按扭矩图 dT/dz 的周向剪切面力）。
    """
    F_sym, F_anti = {}, {}

    # ---- 齿轮带 ----
    for g in gears:
        zg = float(g["position"])
        b = float(g.get("b") or 0.0)
        zlo, zhi = zg - b / 2.0, zg + b / 2.0
        if b <= 1e-9:
            zlo, zhi = zg - 0.5, zg + 0.5
        faces = _band_tris(nodes, tris, zlo, zhi, segments)
        if not faces:
            continue
        areas = [_tri_area_cen(nodes, e)[0] for e in faces]
        Atot = sum(areas) or 1.0
        Ft = float(g.get("force_tangential") or 0.0)
        Fr = float(g.get("force_radial") or 0.0)
        Fa = float(g.get("force_axial") or 0.0)
        dm = float(g.get("dm") or 0.0)
        M0 = Fa * dm / 2.0   # 轴向力在分度圆上产生的弯矩（绕 x）

        if abs(Ft) > 1e-9:        # sym: 沿 x 均布
            for e, A in zip(faces, areas):
                f = np.array([Ft * A / Atot, 0.0, 0.0])
                for k in e[:3]:
                    F_sym[k] = F_sym.get(k, np.zeros(3)) + f / 3.0
        if abs(Fa) > 1e-9:        # sym: 沿 z 均布（轴向剪切面力）
            for e, A in zip(faces, areas):
                f = np.array([0.0, 0.0, Fa * A / Atot])
                for k in e[:3]:
                    F_sym[k] = F_sym.get(k, np.zeros(3)) + f / 3.0
        if abs(Fr) > 1e-9 or abs(M0) > 1e-9:
            # anti: 沿 y 的分布 —— 合力 Fr + 绕 x 弯矩 M0（关于 z=zg 对称的带）
            # 用 Σ Fy = Fr, Σ(-z Fy) = M0 解 a,b：Fy(z)=a + b(z-zg)
            # ΣA(z-zg) = 0 (对称带)；Σ(z-zg)^2 A = S2
            S1 = S2 = 0.0
            c2 = []
            for e, A in zip(faces, areas):
                _, cen = _tri_area_cen(nodes, e)
                d = cen[2] - zg
                c2.append(d)
                S1 += A * d
                S2 += A * d * d
            # 解 a,b：ΣFy = Fr；Σ(z-zg)·Fy = -M0（弯矩必须相对齿轮位置 zg；
            # 旧版写 −M0−zg·Fr 相当于把 M0 当成相对原点 → 多出 zg·Fr 的巨大弯矩，已修）
            # ΣFy = a*Atot + b*S1 ; Σ dz Fy = a*S1 + b*S2 = -M0
            T2 = -M0
            det = Atot * S2 - S1 * S1
            if det > 1e-9:
                a = (Fr * S2 - T2 * S1) / det
                bcoef = (Atot * T2 - Fr * S1) / det
            else:
                a, bcoef = Fr / Atot, 0.0
            for e, A, dz in zip(faces, areas, c2):
                fy = (a + bcoef * dz) * A
                f = np.array([0.0, fy, 0.0])
                for k in e[:3]:
                    F_anti[k] = F_anti.get(k, np.zeros(3)) + f / 3.0

    # ---- 扭矩（anti）：沿外表面按扭矩图斜率 dT/dz 施加周向剪切面力 ----
    tx = np.asarray(td.get("x") or [], dtype=float)
    ty = np.asarray(td.get("y") or [], dtype=float) * 1000.0   # 图单位 N·m → N·mm
    if len(tx) > 1:
        F_tq = {1: {}, -1: {}}
        for e in tris:
            p = [nodes[k] for k in e[:3]]
            z = sum(q[2] for q in p) / 3.0
            rr = _seg_radius(segments, z)
            # 角点都在外圆表面才选中（质心半径因弦高略小于 R，不能用质心判）
            if not all(abs(math.hypot(q[0], q[1]) - rr) < 1e-2 for q in p):
                continue
            dTdz = (float(np.interp(z + 0.5, tx, ty)) - float(np.interp(z - 0.5, tx, ty))) / 1.0
            if abs(dTdz) < 1e-6:
                continue
            A, cen = _tri_area_cen(nodes, e)
            tau = dTdz / (2.0 * math.pi * rr * rr)   # 面力 (N/mm²)
            that = np.array([-cen[1], cen[0], 0.0]) / max(rr, 1e-9)   # 切向 ẑ×r̂
            f = tau * that * A
            tgt = F_tq[1 if dTdz > 0 else -1]
            for k in e[:3]:
                tgt[k] = tgt.get(k, np.zeros(3)) + f / 3.0

        def _mz(F):
            return sum(float(nodes[k][0] * v[1] - nodes[k][1] * v[0]) for k, v in F.items())

        a1, a2 = _mz(F_tq[1]), _mz(F_tq[-1])
        if abs(a1) > 1e-6 and abs(a2) > 1e-6:
            Tt = 0.5 * (abs(a1) + abs(a2))      # 目标扭矩大小
            # 两带各自归一到 ±Tt，净扭矩严格为 0
            s1, s2 = Tt / a1, -Tt / a2
            for Fb, sc in ((F_tq[1], s1), (F_tq[-1], s2)):
                for k, v in Fb.items():
                    F_anti[k] = F_anti.get(k, np.zeros(3)) + v * sc
            # 总 Mz 残差校正：弯矩类载荷在半模型离散 ∫x·Fy 不完全为 0，把残差并入 band2
            mz_tot = sum(float(nodes[k][0] * v[1] - nodes[k][1] * v[0]) for k, v in F_anti.items())
            mz2 = s2 * a2
            if abs(mz2) > 1e-9 and abs(mz_tot) > 1e-6:
                fac = (mz2 - mz_tot) / mz2
                for k, v in F_tq[-1].items():
                    F_anti[k] = F_anti.get(k, np.zeros(3)) + v * s2 * (fac - 1.0)
        else:
            for Fb in F_tq.values():
                for k, v in Fb.items():
                    F_anti[k] = F_anti.get(k, np.zeros(3)) + v
    return F_sym, F_anti


def _bearing_sets(nodes, tris, bears, segments, ring=True):
    """按轴承带选外表面节点：返回 [{"name","nodes"}]。

    ring=True：在压力中心两侧取一圈薄环（|z−pos| ≤ 1 mm，找不到则放宽 2/4 mm）做径向约束
    ≈ 梁模型的点支承。整带宽 T（26 mm）会把轴箍住 → 弯曲近似固支、挠度明显偏小。
    """
    out = []
    for nm, pos, T in bears:
        zlo, zhi = pos - T / 2.0, pos + T / 2.0
        faces = _band_tris(nodes, tris, zlo, zhi, segments)
        if ring and faces:
            pick = []
            for tol in (1.0, 2.0, 4.0, T / 2.0):
                pick = [e for e in faces if abs(_tri_area_cen(nodes, e)[1][2] - pos) <= tol]
                if pick:
                    zlo, zhi = pos - tol, pos + tol
                    break
            faces = pick or faces
        ids = sorted({k for e in faces for k in e})
        out.append({"name": nm, "nodes": ids, "zlo": zlo, "zhi": zhi})
    return out


def _write_inp(path, nodes, tets, tris, case, plane, bears, F):
    """写 CalculiX .inp（两工况共用）。case ∈ {'sym','anti'}。"""
    lines = ["*HEADING", "shaftcalc 3D shaft (%s)" % case, "*NODE"]
    for k in sorted(nodes):
        x, y, z = nodes[k]
        lines.append("%d, %.5f, %.5f, %.5f" % (k, x, y, z))
    lines.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for n, e in enumerate(tets, 1):
        lines.append("%d, %s" % (n, ", ".join(str(x) for x in e)))

    def nset(name, ids):
        lines.append("*NSET, NSET=%s" % name)
        for j in range(0, len(ids), 16):
            lines.append(", ".join(str(x) for x in ids[j:j + 16]))

    nset("PLANE", plane)
    for b in bears:
        nset(b["name"], b["nodes"])
    # 圆柱局部坐标（type C：1=径向, 2=周向, 3=轴向）→ 只约束径向自由度
    for b in bears:
        lines.append("*TRANSFORM, NSET=%s, TYPE=C" % b["name"])
        lines.append("0., 0., 0., 0., 0., 1.")
    lines.append("*MATERIAL, NAME=STEEL\n*ELASTIC\n%.1f, %.3f\n*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL" % (E_MOD, NU))
    lines.append("*STEP\n*STATIC\n*BOUNDARY")
    if case == "sym":
        lines.append("PLANE, 2, 2, 0.")
        for b in bears:
            lines.append("%s, 1, 1, 0." % b["name"])
        # 轴向（F_a）支承：取 DE 压力中心处轴线上的一个节点 u_z=0。
        # 旧版对整个 DE 环带约束 u_z=0 → 顺带把截面转动 u_z=θ·x 掐死、等效固支
        # （x 向弯曲的悬臂端挠度被算小 ~7 倍，见挠度对拍）。
        zc = 0.5 * (bears[0]["zlo"] + bears[0]["zhi"])
        axc = [k for k, q in nodes.items() if math.hypot(q[0], q[1]) < 1e-6]
        if axc:
            k0 = min(axc, key=lambda k: abs(nodes[k][2] - zc))
            lines.append("%d, 3, 3, 0." % k0)
    else:
        lines.append("PLANE, 1, 1, 0.")
        lines.append("PLANE, 3, 3, 0.")
        for b in bears:
            lines.append("%s, 1, 1, 0." % b["name"])
        # 阻断绕 z 刚体转动：在轴承带中心处的切面节点固定 u_y（梁挠度在该处≈0，
        # 点约束不产生反力伪峰；放 z=0 自由端会把真实挠度顶住造出假应力）
        zc = 0.5 * (bears[0]["zlo"] + bears[0]["zhi"])
        cands = [k for k in plane if abs(nodes[k][1]) < 1e-4 and nodes[k][0] > 0]
        if cands:
            k0 = min(cands, key=lambda k: (abs(nodes[k][2] - zc), -nodes[k][0]))
            lines.append("%d, 2, 2, 0." % k0)
    lines.append("*CLOAD")
    for k in sorted(F):
        v = F[k]
        for d, nm in ((1, v[0]), (2, v[1]), (3, v[2])):
            if abs(nm) > 1e-12:
                lines.append("%d, %d, %.6f" % (k, d, nm))
    lines.append("*NODE FILE\nU, S")
    lines.append("*END STEP")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


# --------------------------------------------------------------------------
# 结果
# --------------------------------------------------------------------------
def _vm(s):
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(max(0.0, sxx * sxx + syy * syy + szz * szz
                         - sxx * syy - syy * szz - szz * sxx
                         + 3.0 * (sxy * sxy + syz * syz + szx * szx)))


def _deflection_image(z, wx, wy, wt, bx, btx, bfx, bfy):
    """挠度图：左 = 3D FEM 总挠度 vs 梁模型；右 = 分量（实线 FEM，虚线 梁）。"""
    try:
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
        fig, axes = plt.subplots(1, 2, figsize=(11.5, 3.3), dpi=105)
        ax = axes[0]
        ax.plot(z, wt, "C3", lw=1.6, label="3D FEM 总挠度")
        ax.plot(bx, btx, "k--", lw=1.1, label="梁模型 总挠度")
        ax.set_title("整轴 3D FEM 挠度 vs 梁模型", fontsize=9.5)
        ax.set_xlabel("z 轴向 (mm)", fontsize=8.5)
        ax.set_ylabel("挠度 (μm)", fontsize=8.5)
        ax.tick_params(labelsize=8)
        ax.grid(alpha=0.25)
        ax.legend(fontsize=8)
        ax = axes[1]
        ax.plot(z, wx, "C0", lw=1.3, label="FEM w_x (F_t 面)")
        ax.plot(bx, bfx, "C0", ls="--", lw=1.0, label="梁 x 向")
        ax.plot(z, wy, "C1", lw=1.3, label="FEM w_y (F_r 面)")
        ax.plot(bx, bfy, "C1", ls="--", lw=1.0, label="梁 y 向")
        ax.set_title("挠度分量（实线 = 3D FEM，虚线 = 梁模型）", fontsize=9.5)
        ax.set_xlabel("z 轴向 (mm)", fontsize=8.5)
        ax.set_ylabel("挠度 (μm)", fontsize=8.5)
        ax.tick_params(labelsize=8)
        ax.grid(alpha=0.25)
        ax.legend(fontsize=7.5)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight")
        plt.close(fig)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception as exc:  # noqa: BLE001
        log.debug("shaft3d deflection image fail: %s", exc)
        return None


def _field_image(nodes, tris, vm, zones, Rmax, L):
    """整轴 3D FEM · 中截面 von Mises 云图（PyVista，z 横轴 / r 纵轴）。"""
    tmp = None
    try:
        from .fem_service import run_pv_jobs
        pn = {}
        tri_idx = []
        for e in tris:
            ids = e[:3]
            p = [nodes[k] for k in ids]
            if all(abs(q[1]) < 1e-4 for q in p):   # 全中截面（两半都画）
                loc = []
                for k in ids:
                    if k not in pn:
                        pn[k] = len(pn)
                    loc.append(pn[k])
                tri_idx.append(loc)
        if not tri_idx:
            return None
        keys = sorted(pn, key=lambda k: pn[k])
        xy = np.array([[nodes[k][2], nodes[k][0]] for k in keys])
        vals = np.array([vm.get(k, 0.0) for k in keys])
        vmax = float(max(vals.max(), 1e-9))
        tmp = tempfile.mkdtemp(prefix="pvshaft_")
        npz = os.path.join(tmp, "s.npz")
        png = os.path.join(tmp, "s.png")
        np.savez(npz, pts=xy, tris=np.asarray(tri_idx), vals=vals, clim=np.array([0.0, vmax]))
        run_pv_jobs([dict(kind="contour", npz=npz, out=png,
                          title="整轴 3D FEM · 中截面 von Mises (MPa)",
                          xlabel="z 轴向 (mm)", ylabel="r 径向 (mm)",
                          clabel="von Mises (MPa)", cmap="jet", clim=[0.0, vmax],
                          equal=False, vlines=[float(z0) for z0, _z1, _r in zones],
                          w=780, h=330, tick_fmt="%.0f")])
        if not os.path.exists(png):
            return None
        with open(png, "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()
    except Exception as exc:  # noqa: BLE001
        log.debug("shaft3d image fail: %s", exc)
        return None
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _surf3d_data(nodes, tris, vm, out_d):
    """整轴 3D 变形表面数据（image / 交互 HTML 共用）。"""
    keys = sorted(nodes.keys())
    idx = {k: i for i, k in enumerate(keys)}
    pts = np.array([nodes[k] for k in keys], dtype=float)
    faces = []
    for e in tris:
        ids = [k for k in e[:3] if k in idx]
        if len(ids) == 3:
            faces.append([idx[k] for k in ids])
    if not faces:
        return None
    vals = np.array([vm.get(k, 0.0) for k in keys], dtype=float)
    z3 = np.zeros(3)
    disp = np.array([np.asarray(out_d["sym"].get(k, z3), float)
                     + np.asarray(out_d["anti"].get(k, z3), float) for k in keys])
    umax = float(np.linalg.norm(disp, axis=1).max())
    L = float(pts[:, 2].max() - pts[:, 2].min())
    scale = 1.0
    if umax > 1e-9 and L > 0:
        raw = 0.06 * L / umax
        e10 = 10 ** math.floor(math.log10(raw))
        scale = min([1, 2, 5, 10], key=lambda m: abs(math.log(m * e10) - math.log(raw))) * e10
    vmax = float(max(vals.max(), 1e-9))
    return dict(pts=pts, faces=np.asarray(faces), vals=vals, disp=disp,
                umax=umax, scale=scale, vmax=vmax)


def _shape3d_job(d, kind: str, out: str) -> dict:
    scale, umax, vmax = d["scale"], d["umax"], d["vmax"]
    title_fmt = "整轴 3D FEM 变形（×{S}）· von Mises (MPa)"
    stats_fmt = "Umax = %.3f mm（变形放大 ×{S} 显示；半周模型镜像成整轴）" % umax
    return dict(kind=kind, out=out,
                title=title_fmt.replace("{S}", "%g" % scale),
                note=stats_fmt.replace("{S}", "%g" % scale),
                title_fmt=title_fmt, stats_fmt=stats_fmt, umax=float(umax),
                clabel="von Mises (MPa)", cmap="jet", clim=[0.0, vmax],
                scale=float(scale), mirror=True, lay_axis=True, zoom=1.35,
                def_scale_ui=(kind == "scene3d"),
                w=900, h=520, bar_fmt="%.0f")


def _shape3d_image(d):
    """整轴 3D 变形 + von Mises 表面云图（PyVista；sym+anti 位移叠加，放大到可见比例）。"""
    tmp = None
    try:
        from .fem_service import run_pv_jobs
        tmp = tempfile.mkdtemp(prefix="pvshape_")
        npz = os.path.join(tmp, "s3.npz")
        png = os.path.join(tmp, "s3.png")
        np.savez(npz, pts=d["pts"], tris=d["faces"], vals=d["vals"], disp=d["disp"],
                 clim=np.array([0.0, d["vmax"]]))
        run_pv_jobs([_shape3d_job(d, "surface3d", png) | {"npz": npz}])
        if not os.path.exists(png):
            return None
        with open(png, "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()
    except Exception as exc:  # noqa: BLE001
        log.debug("shaft3d 3d image fail: %s", exc)
        return None
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _scene3d_html(d, key: str):
    """导出交互 HTML（vtk.js，浏览器本地渲染）→ 返回缓存文件名（失败返回 None）。"""
    tmp = None
    try:
        from .fem_service import run_pv_jobs
        os.makedirs(SCENE_DIR, exist_ok=True)
        html = os.path.join(SCENE_DIR, key + ".html")
        if os.path.exists(html) and os.path.getsize(html) > 10000:
            return key
        tmp = tempfile.mkdtemp(prefix="pvscene_")
        npz = os.path.join(tmp, "s3.npz")
        np.savez(npz, pts=d["pts"], tris=d["faces"], vals=d["vals"], disp=d["disp"],
                 clim=np.array([0.0, d["vmax"]]))
        run_pv_jobs([_shape3d_job(d, "scene3d", html) | {"npz": npz}], timeout=300)
        if not os.path.exists(html) or os.path.getsize(html) < 10000:
            return None
        return key
    except Exception as exc:  # noqa: BLE001
        log.debug("shaft3d scene fail: %s", exc)
        return None
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def scene_path(key: str) -> str:
    """交互 HTML 的磁盘路径（key 只允许 [0-9a-f]，防目录穿越）。"""
    import re as _re
    if not _re.fullmatch(r"[0-9a-f]{8,64}", key or ""):
        return ""
    return os.path.join(SCENE_DIR, key + ".html")


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def _run_local(req) -> dict:
    t0 = time.time()
    from app.service import run_calculation
    payload, _w, _el = run_calculation(req)
    segs = [{"length": float(s.length), "diameter": float(s.diameter)} for s in req.shaft.segments]
    if any(float(getattr(s, "inner", 0) or 0) > 1e-9 for s in req.shaft.segments):
        return {"ok": False, "errors": [{"field": None, "code": "shaft3d_hollow",
                                          "message": "3D 整轴档暂不支持空心轴（inner>0）"}]}
    from notch.notch_and_concentration_calculator import compute_undercut_geometry
    unders = compute_undercut_geometry(segs, req.notch.undercut_standard)
    if any(float(u["d_large"]) == float(u["d_small"]) for u in unders):
        return {"ok": False, "errors": [{"field": None, "code": "shaft3d_geo",
                                          "message": "存在等径相邻轴段，3D 整轴剖面几何不成立"}]}

    res = payload["results"]
    gears = [dict(g) for g in (payload.get("loads", {}).get("gears") or [])]
    if not gears:
        return {"ok": False, "errors": [{"field": None, "code": "shaft3d_nogear",
                                          "message": "3D 整轴档需要至少一个齿轮载荷"}]}

    # 轴承：取压力中心（与梁模型一致）
    def bpos(key, alt):
        v = res.get(key)
        return float(v) if v is not None else float(alt)
    de_pos = bpos("o_DE_bearing_force", req.bearings.DE.position)
    nde_pos = bpos("o_NDE_bearing_force", req.bearings.NDE.position)
    de_T = float(getattr(req.bearings.DE, "T", 26.25) or 26.25)
    nde_T = float(getattr(req.bearings.NDE, "T", 26.25) or 26.25)
    bears_raw = [("BEARDE", de_pos, de_T), ("BEARNDE", nde_pos, nde_T)]

    # TemporaryDirectory：正常 return / 异常退出都会在对象回收时清掉（不再在 /tmp 留 10MB 级目录）
    _tmpdir_handle = tempfile.TemporaryDirectory(prefix="shaft3d_")
    tmp = _tmpdir_handle.name
    msh = os.path.join(tmp, "s.msh")
    t1 = time.time()
    n_nodes, n_el, mesh_info = build_mesh(msh, segs, unders)
    nodes, tets, tris = FL.read_msh(msh)
    td = payload.get("diagrams", {}).get("torque", {})

    plane = [k for k, v in nodes.items() if abs(v[1]) < 1e-4]
    bears = _bearing_sets(nodes, tris, bears_raw, segs)
    F_sym, F_anti = _make_loads(nodes, tris, segs, gears, td, res, bears)

    out_s, out_d = {}, {}
    for case, F in (("sym", F_sym), ("anti", F_anti)):
        inp = os.path.join(tmp, "s_%s.inp" % case)
        _write_inp(inp, nodes, tets, tris, case, plane, bears, F)
        rc, o = FL.run_ccx(inp, timeout=1200)
        if rc != 0:
            _tmpdir_handle.cleanup()
            return {"ok": False, "errors": [{"field": None, "code": "shaft3d_ccx",
                                              "message": "ccx %s rc=%d %s" % (case, rc, o[-200:])}]}
        frd = os.path.join(tmp, "s_%s.frd" % case)
        out_s[case] = FL.parse_frd_stress(frd)
        out_d[case] = FL.parse_frd_disp(frd)

    # 叠加
    vm = {}
    all_ids = set(out_s["sym"]) | set(out_s["anti"])
    for nid in all_ids:
        a = out_s["sym"].get(nid, [0.0] * 6)
        b = out_s["anti"].get(nid, [0.0] * 6)
        vm[nid] = _vm([a[i] + b[i] for i in range(6)])

    # 缺口区最大值（对外报的 max_vm）；另记全模型峰值（含加载带表面，仅参考）
    zones = mesh_info["zones"]
    zmax_v, zmax_n = -1.0, None
    gmax_v, gmax_n = -1.0, None
    for nid, v in vm.items():
        q = nodes[nid]
        if v > gmax_v:
            gmax_v, gmax_n = v, nid
        if any(zlo - 0.6 <= q[2] <= zhi + 0.6 for zlo, zhi, _rf in zones):
            if v > zmax_v:
                zmax_v, zmax_n = v, nid

    # 逐缺口
    sections = []
    bd = payload.get("diagrams", {}).get("bending", {})
    bx = np.asarray(bd.get("x") or [], dtype=float)
    bM = np.asarray(bd.get("y_M_Fr_dense") or [], dtype=float)
    tx = np.asarray(td.get("x") or [], dtype=float)
    ty = np.asarray(td.get("y") or [], dtype=float) * 1000.0   # N·m → N·mm
    zones = mesh_info["zones"]
    load_bands = []
    for g in gears:
        zg = float(g["position"]); gb = float(g.get("b") or 0.0)
        if gb > 0:
            load_bands.append((zg - gb / 2, zg + gb / 2))
    for _nm, pos, T in bears_raw:
        load_bands.append((pos - T / 2, pos + T / 2))
    for i, u in enumerate(unders):
        zl, zh = zones[i][0] - 0.6, zones[i][1] + 0.6
        in_band = any(not (zh < b0 or zl > b1) for b0, b1 in load_bands)
        best_v, best_n = -1.0, None
        for nid, v in vm.items():
            q = nodes[nid]
            if zl <= q[2] <= zh and v > best_v:
                best_v, best_n = v, nid
        d_notch = float(u["d_large"]) - 2.0 * float(u["t"])
        zpos = float(u["position"])
        M = float(np.interp(zpos, bx, bM)) * 1000.0 if len(bx) else 0.0   # N·m → N·mm
        T = float(np.interp(zpos, tx, ty)) if len(tx) else 0.0
        Wb = math.pi * d_notch ** 3 / 32.0
        Wp = math.pi * d_notch ** 3 / 16.0
        sig_b = abs(M) / Wb if Wb > 0 else 0.0
        tau = abs(T) / Wp if Wp > 0 else 0.0
        vm_nom = math.sqrt(sig_b ** 2 + 3.0 * tau ** 2)
        q = nodes[best_n] if best_n else [0, 0, 0]
        sections.append({
            "key": "undercut_%d" % (i + 1), "position": zpos,
            "d_large": float(u["d_large"]), "d_small": float(u["d_small"]),
            "r": float(u["r"]), "t": float(u["t"]), "d_notch": round(d_notch, 2),
            "stress_max": round(best_v, 2),
            "z_at_max": round(float(q[2]), 2), "r_at_max": round(float(math.hypot(q[0], q[1])), 2),
            "angle_deg": round(math.degrees(math.atan2(q[1], q[0])), 1),
            "beam_M_Nm": round(M / 1000.0, 1), "beam_T_Nm": round(T / 1000.0, 1),
            "beam_sigma_b": round(sig_b, 2), "beam_tau": round(tau, 2),
            "beam_vm_nom": round(vm_nom, 2),
            "kt_equiv": (round(best_v / vm_nom, 2) if (vm_nom > 1e-9 and not in_band) else None),
            "in_load_band": bool(in_band),
        })

    img = _field_image(nodes, tris, vm, mesh_info["zones"], max(float(s["diameter"]) for s in segs) / 2.0,
                       sum(float(s["length"]) for s in segs))
    d3 = _surf3d_data(nodes, tris, vm, out_d)
    img3d = _shape3d_image(d3) if d3 else None
    skey = hashlib.sha256((S3D_VERSION + "|" + req.model_dump_json()).encode()).hexdigest()[:24]
    scene = _scene3d_html(d3, skey) if d3 else None
    # ---- 挠度（轴心线节点位移）：sym → x 向（F_t 面内），anti → y 向（F_r 面内）
    ax_ids = sorted((nid for nid, q in nodes.items() if math.hypot(q[0], q[1]) < 1e-6),
                    key=lambda k: nodes[k][2])
    zf = [float(nodes[k][2]) for k in ax_ids]
    wx = [float(out_d["sym"].get(k, [0.0, 0.0, 0.0])[0]) * 1000.0 for k in ax_ids]
    wy = [float(out_d["anti"].get(k, [0.0, 0.0, 0.0])[1]) * 1000.0 for k in ax_ids]
    wt = [math.hypot(a, b) for a, b in zip(wx, wy)]
    defl = None
    dfd = payload.get("diagrams", {}).get("deflection", {})
    bdx = np.asarray(dfd.get("x") or [], dtype=float)
    if len(bdx) > 1 and len(zf) > 1:
        b_xy = np.asarray(dfd.get("xy_um") or [], dtype=float)   # xy 平面 → y 向
        b_xz = np.asarray(dfd.get("xz_um") or [], dtype=float)   # xz 平面 → x 向
        bfx = np.interp(zf, bdx, b_xz)
        bfy = np.interp(zf, bdx, b_xy)
        # 符号对齐（只允许整体 ±1，不改形状）
        if float(np.dot(wx, bfx)) < 0:
            bfx = -bfx
        if float(np.dot(wy, bfy)) < 0:
            bfy = -bfy
        btot = np.hypot(bfx, bfy)
        wt_a = np.asarray(wt)
        dmax = float(np.max(np.abs(wt_a - btot)))
        bmax = float(np.max(btot)) if len(btot) else 0.0
        imax = int(np.argmax(wt_a))
        bi = int(np.argmax(btot))
        defl = {
            "unit": "μm",
            "z": [round(v, 2) for v in zf],
            "ux_um": [round(v, 3) for v in wx],
            "uy_um": [round(v, 3) for v in wy],
            "total_um": [round(v, 3) for v in wt],
            "beam_total_um": [round(float(v), 3) for v in btot],
            "max": {"value_um": round(float(wt_a[imax]), 2), "z": round(float(zf[imax]), 2)},
            "beam_max": {"value_um": round(bmax, 2), "z": round(float(zf[bi]), 2)},
            "diff_max_um": round(dmax, 2),
            "diff_max_pct": (round(100.0 * dmax / bmax, 1) if bmax > 1e-9 else None),
            "image": _deflection_image(zf, wx, wy, wt, zf, btot.tolist(),
                                       bfx.tolist(), bfy.tolist()),
        }
    g0 = gears[0] if len(gears) == 1 else None
    out = {"ok": True, "elapsed_s": round(time.time() - t0, 1),
           "mesh": {"nodes": n_nodes, "tets": n_el, "lc_in": mesh_info["lc_in"],
                    "lc_bulk": mesh_info["lc_bulk"], "layers": mesh_info["layers"]},
           "max_vm": {"value": round(zmax_v, 2),
                      "z": round(float(nodes[zmax_n][2]), 2) if zmax_n else None,
                      "r": round(float(math.hypot(nodes[zmax_n][0], nodes[zmax_n][1])), 2) if zmax_n else None},
           "peak_any": {"value": round(gmax_v, 2),
                        "z": round(float(nodes[gmax_n][2]), 2) if gmax_n else None,
                        "r": round(float(math.hypot(nodes[gmax_n][0], nodes[gmax_n][1])), 2) if gmax_n else None},
           "sections": sections,
           "deflection": defl,
           "image": img,
           "image3d": img3d,
           "scene": scene,
           "meta": {"tool": "gmsh + calculix", "version": S3D_VERSION,
                    "model": "半周(180°)整轴 3D 模型，C3D10；退刀槽槽型按 DIN509（槽底 d_small−2t1、圆角 r）",
                    "loads": "sym(u_y=0)：F_t 沿 x + F_a 沿 z；anti(u_x=u_z=0)：F_r 沿 y + M0=F_a·dm/2 + 扭矩（按扭矩图斜率）",
                    "supports": "轴承带节点径向约束（*TRANSFORM TYPE=C，u_r=0）；DE 轴承带 u_z=0",
                    "kt_def": "kt_equiv = 3D 缺口区 max von Mises / 梁名义组合应力 √(σ_b²+3τ²)（d_notch）；缺口落在齿轮/轴承加载带内时不给 kt（3D 值含加载带边缘局部应力）",
                    "deflection": "轴心线节点位移：sym→x 向（F_t 面内），anti→y 向（F_r 面内），与梁模型 deflection 曲线（xz↔x、xy↔y，符号整体对齐）对比",
                    "note": "3D 整轴档为并列校核；标准法仍为签核口径。平键/花键/销孔未建模，"
                            "扭矩按齿轮带/键带外圆周向剪切面力等效。"},
           "gear": ({"position": g0.get("position"), "b": g0.get("b"),
                     "F_t": g0.get("force_tangential"), "F_r": g0.get("force_radial"),
                     "F_a": g0.get("force_axial"), "M0": (g0.get("force_axial") or 0) * (g0.get("dm") or 0) / 2.0} if g0 else None),
           "debug": {"mesh_s": round(time.time() - t1, 1)}}
    _tmpdir_handle.cleanup()
    return out


def run(req):
    import subprocess as sp
    import sys as _sys
    t0 = time.time()
    raw = req.model_dump_json()
    cp = None
    try:
        h = hashlib.sha256((S3D_VERSION + "|" + raw).encode()).hexdigest()[:24]
        cp = os.path.join(CACHE_DIR, h + ".json")
        if os.path.exists(cp):
            with open(cp, encoding="utf-8") as f:
                out = json.load(f)
            out["cached"] = True
            out["elapsed_s"] = 0.0
            return out
    except Exception:  # noqa: BLE001
        cp = None
    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    from .fem_lock import single_solver
    with single_solver():                      # 全局串行：同一时刻只跑 1 个 gmsh+ccx
        try:                                   # 排队期间可能已有同类请求写入缓存
            if cp and os.path.exists(cp):
                with open(cp, encoding="utf-8") as f:
                    out = json.load(f)
                out["cached"] = True
                out["elapsed_s"] = 0.0
                return out
        except Exception:  # noqa: BLE001
            pass
        try:
            p = sp.run([_sys.executable, "-m", "app.fem_shaft_worker"], input=raw,
                       capture_output=True, text=True, timeout=1800, cwd=backend_dir)
        except sp.TimeoutExpired:
            return {"ok": False, "errors": [{"field": None, "code": "shaft3d_timeout",
                                             "message": "3D 整轴 FEM 超时 (>1800s)"}]}
    for line in reversed(p.stdout.splitlines()):
        if line.startswith("@@FEM3D_JSON@@"):
            out = json.loads(line[len("@@FEM3D_JSON@@"):])
            out["elapsed_s"] = round(time.time() - t0, 1)
            try:
                if cp:
                    os.makedirs(CACHE_DIR, exist_ok=True)
                    with open(cp, "w", encoding="utf-8") as f:
                        json.dump(out, f, ensure_ascii=False)
            except Exception:  # noqa: BLE001
                pass
            return out
    return {"ok": False, "errors": [{"field": None, "code": "shaft3d_failed",
                                     "message": "3D 子进程失败 rc=%d: %s" % (p.returncode, (p.stderr or p.stdout)[-400:])}]}

#!/usr/bin/env python3
"""PyVista FEM 后处理 worker（在 pyvista venv 里跑，xvfb 下离屏渲染）。

由 shaftcalc 后端以子进程调用（不 import 本文件）：
  xvfb-run -a -s '-screen 0 900x700x24' ~/.hermes/venvs/pyvista/bin/python \
      app/pv_field_worker.py --jobs /tmp/jobs.json

jobs.json = [ {kind:"contour"|"surface3d", npz:..., out:...}, ... ]
- contour:   中截面三角网格云图（FEM 局部缺口 / 整轴中截面），npz 含 pts(N,2) tris(M,3) vals(N,) clim(2,)
- surface3d: 3D 变形表面云图（整轴），npz 含 pts(N,3) tris(M,3) vals(N,) disp(N,3)，参数 scale
输出 PNG（RGB）；中文标题/色标用 PIL 合成（VTK 字体没有 CJK）。
"""
import argparse
import json
import math
import os
import sys

import numpy as np
import pyvista as pv
from PIL import Image, ImageDraw, ImageFont

import logging  # SC-014（2026-12-27）：统一 logging，原 print 输出降为 DEBUG 级

log = logging.getLogger("shaftcalc.pv_field_worker")

pv.OFF_SCREEN = True

_FONT_CANDS = (
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
)


def _font(size: int) -> ImageFont.FreeTypeFont:
    for p in _FONT_CANDS:
        if os.path.exists(p):
            return ImageFont.truetype(p, max(6, int(round(size))))
    return ImageFont.load_default()


def _vtext(draw: ImageDraw.ImageDraw, text: str, center_xy, font, fill) -> None:
    bb = draw.textbbox((0, 0), text, font=font)
    w, h = bb[2] - bb[0] + 4, bb[3] - bb[1] + 6
    tmp = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    ImageDraw.Draw(tmp).text((2, 2 - bb[1]), text, font=font, fill=fill)
    rot = tmp.rotate(90, expand=True)
    draw._image.paste(rot, (int(center_xy[0] - rot.width / 2),
                            int(center_xy[1] - rot.height / 2)), rot)


def _colorbar_strip(cmap_name: str, clim, height: int, label: str, fmt: str = "%.1f",
                    n_labels: int = 5, bar_w: int = 18,
                    tick_font: int = 13, label_font: int = 14) -> Image.Image:
    from matplotlib import colormaps
    cmap = colormaps[cmap_name]
    grad = (np.linspace(0, 1, max(height, 32))[::-1] * 255).astype(np.uint8)
    rgba = (cmap(grad / 255.0) * 255).astype(np.uint8)
    bar = Image.fromarray(rgba[:, None, :3], "RGB").resize((bar_w, height), Image.NEAREST)
    pad_r = 62
    pad_l = label_font + 18
    img = Image.new("RGBA", (pad_l + bar_w + pad_r, height + 20), (255, 255, 255, 0))
    img.paste(bar.convert("RGBA"), (pad_l, 10))
    d = ImageDraw.Draw(img)
    f = _font(tick_font)
    lo, hi = float(clim[0]), float(clim[1])
    for k in range(n_labels):
        frac = k / (n_labels - 1)
        y = 10 + height - frac * height
        d.text((pad_l + bar_w + 5, y - tick_font * 0.62), fmt % (lo + frac * (hi - lo)),
               font=f, fill="black")
    if label:
        _vtext(d, label, (pad_l - (label_font + 6) / 2, 10 + height / 2), _font(label_font), "black")
    return img


def _faces(tris: np.ndarray) -> np.ndarray:
    tris = np.asarray(tris, dtype=int)
    return np.hstack([np.full((len(tris), 1), tris.shape[1]), tris]).ravel()


def render_contour(job: dict) -> Image.Image:
    z = np.load(job["npz"])
    pts = np.asarray(z["pts"], dtype=float)
    tris = np.asarray(z["tris"], dtype=int)
    vals = np.asarray(z["vals"], dtype=float)
    clim = [float(v) for v in np.asarray(z["clim"]).ravel()[:2]]
    cmap = job.get("cmap", "jet")
    W, H = int(job.get("w", 560)), int(job.get("h", 420))
    equal = bool(job.get("equal", True))

    # ---- 视窗：job 的 xlim/ylim 优先（局部放大），否则数据范围 + 2% 余量 ----
    pdx = max(float(pts[:, 0].max() - pts[:, 0].min()), 1e-9)
    pdy = max(float(pts[:, 1].max() - pts[:, 1].min()), 1e-9)
    if job.get("xlim"):
        bx0, bx1 = float(job["xlim"][0]), float(job["xlim"][1])
    else:
        bx0, bx1 = float(pts[:, 0].min()) - 0.02 * pdx, float(pts[:, 0].max()) + 0.02 * pdx
    if job.get("ylim"):
        by0, by1 = float(job["ylim"][0]), float(job["ylim"][1])
    else:
        by0, by1 = float(pts[:, 1].min()) - 0.02 * pdy, float(pts[:, 1].max()) + 0.02 * pdy
    dx, dy = bx1 - bx0, by1 - by0
    aspect = W / float(H)
    if equal:
        # 等比：向外扩到填满窗口（不拉伸）
        halfy = max(dy / 2.0, dx / 2.0 / aspect)
        halfx = halfy * aspect
        cx, cy = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
        bx0, bx1, by0, by1 = cx - halfx, cx + halfx, cy - halfy, cy + halfy
        dx, dy = bx1 - bx0, by1 - by0
        my = 1.0          # 无纵向缩放
    else:
        # 非等比：纵向缩放到恰好填满（与原 matplotlib aspect="auto" 一致）
        my = (H / float(W)) * (dx / dy)
    cy_box = 0.5 * (by0 + by1)

    pd = np.column_stack([pts[:, 0], pts[:, 1] * my, np.zeros(len(pts))])
    mesh = pv.PolyData(pd, _faces(tris))
    mesh.point_data["v"] = vals

    pl = pv.Plotter(off_screen=True, window_size=(W, H), border=False)
    pl.set_background("white")
    pl.add_mesh(mesh, scalars="v", cmap=cmap, clim=clim, lighting=False,
                show_scalar_bar=False, show_edges=False, interpolate_before_map=True)
    for xv in (job.get("vlines") or []):
        pl.add_mesh(pv.lines_from_points(np.array([[float(xv), by0 * my, 2e-4],
                                                   [float(xv), by1 * my, 2e-4]])),
                    color="#6b7280", opacity=0.5, line_width=1.0, lighting=False,
                    show_scalar_bar=False)
    mark = job.get("mark")
    if mark:
        mx, myk = float(mark[0]), float(mark[1]) * my
        d = 0.018 * max(dx, dy * my)
        for (a, b) in (((mx - d, myk - d), (mx + d, myk + d)), ((mx - d, myk + d), (mx + d, myk - d))):
            pl.add_mesh(pv.lines_from_points(np.array([[a[0], a[1], 2e-4], [b[0], b[1], 2e-4]])),
                        color="black", line_width=3.0, lighting=False, show_scalar_bar=False)
    pl.enable_parallel_projection()
    pl.view_xy()
    cx = 0.5 * (bx0 + bx1)
    pl.camera.focal_point = (cx, cy_box * my, 0.0)
    pl.camera.position = (cx, cy_box * my, 10.0 * max(dx, dy * my, 1.0))
    pl.camera.up = (0, 1, 0)
    pl.camera.parallel_scale = 0.5 * dy * my
    pl.reset_camera_clipping_range()
    img = Image.fromarray(pl.screenshot(return_img=True)).convert("RGB")
    pl.close()

    # 版面：左留 y刻度+ylabel、下留 x刻度+xlabel、上留标题、右留色标
    ml, mt, mb, mr = 66, 30, 46, 118
    Wc, Hc = W + ml + mr, H + mt + mb
    canvas = Image.new("RGB", (Wc, Hc), "white")
    canvas.paste(img, (ml, mt))
    d = ImageDraw.Draw(canvas)
    # 刻度（自己画：VTK 的 cube axes 小窗口里字大小失控、中文也不支持）
    from matplotlib.ticker import MaxNLocator
    xr, yr = (bx0, bx1), (by0, by1)
    ft = _font(13)
    for t in MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10]).tick_values(*xr):
        if not (xr[0] - 1e-9 <= t <= xr[1] + 1e-9):
            continue
        px = ml + (t - xr[0]) / (xr[1] - xr[0]) * W
        d.line([(px, mt + H), (px, mt + H + 4)], fill="black", width=1)
        lab = job.get("tick_fmt", "%.1f") % t
        bb = d.textbbox((0, 0), lab, font=ft)
        d.text((px - (bb[2] - bb[0]) / 2, mt + H + 6), lab, font=ft, fill="black")
    for t in MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10]).tick_values(*yr):
        if not (yr[0] - 1e-9 <= t <= yr[1] + 1e-9):
            continue
        py = mt + H - (t - yr[0]) / (yr[1] - yr[0]) * H
        d.line([(ml - 4, py), (ml, py)], fill="black", width=1)
        lab = job.get("tick_fmt", "%.1f") % t
        bb = d.textbbox((0, 0), lab, font=ft)
        d.text((ml - 6 - (bb[2] - bb[0]), py - (bb[3] - bb[1]) / 2 - bb[1]), lab, font=ft, fill="black")
    d.rectangle([ml, mt, ml + W - 1, mt + H - 1], outline="#111827", width=1)
    title = job.get("title") or ""
    if title:
        f = _font(job.get("title_size", 16))
        bb = d.textbbox((0, 0), title, font=f)
        d.text(((Wc - (bb[2] - bb[0])) / 2, 7), title, font=f, fill="black")
    xl, yl = job.get("xlabel") or "", job.get("ylabel") or ""
    f2 = _font(13)
    if xl:
        bb = d.textbbox((0, 0), xl, font=f2)
        d.text((ml + (W - (bb[2] - bb[0])) / 2, mt + H + 26), xl, font=f2, fill="black")
    if yl:
        _vtext(d, yl, (12, mt + H / 2), f2, "black")
    cb = _colorbar_strip(cmap, clim, int(H * 0.78), job.get("clabel") or "",
                         fmt=job.get("bar_fmt", "%.1f"))
    canvas.paste(cb, (ml + W + 8, mt + int(H * 0.10)), cb)
    return canvas


def _surf3d_geometry(job):
    """surface3d / scene3d 共用：读 npz → 网格 → 镜像 → 变形 → 横置。"""
    z = np.load(job["npz"])
    pts = np.asarray(z["pts"], dtype=float)
    tris = np.asarray(z["tris"], dtype=int)
    vals = np.asarray(z["vals"], dtype=float)
    disp = np.asarray(z["disp"], dtype=float)
    clim = [float(v) for v in np.asarray(z["clim"]).ravel()[:2]]
    cmap = job.get("cmap", "jet")
    scale = float(job.get("scale", 1.0))

    mesh = pv.PolyData(pts, _faces(tris))
    mesh.point_data["v"] = vals
    mesh.point_data["disp"] = disp
    if job.get("mirror"):
        # 半周模型（y>=0）镜像成整轴显示：y → -y（位移 y 分量同步取反）
        m2 = mesh.copy()
        m2.points = np.column_stack([pts[:, 0], -pts[:, 1], pts[:, 2]])
        m2.point_data["v"] = vals
        d2 = disp.copy()
        d2[:, 1] *= -1.0
        m2.point_data["disp"] = d2
        mesh = mesh.merge(m2)
    warped = mesh.warp_by_vector("disp", factor=scale)
    if job.get("lay_axis"):
        # 轴向（z）转到水平方向：绕 y 轴转 +90°，z→x
        warped = warped.rotate_y(90.0, point=(0, 0, 0), inplace=False)
        mesh = mesh.rotate_y(90.0, point=(0, 0, 0), inplace=False)
    disp_geo = ((np.asarray(warped.points) - np.asarray(mesh.points)) / max(scale, 1e-12)).astype(np.float32)
    return mesh, warped, vals, clim, cmap, scale, disp_geo


def render_surface3d(job: dict) -> Image.Image:
    mesh, warped, vals, clim, cmap, scale, _disp = _surf3d_geometry(job)
    W, H = int(job.get("w", 900)), int(job.get("h", 620))

    pl = pv.Plotter(off_screen=True, window_size=(W, H), border=False)
    pl.set_background("white")
    pl.add_mesh(warped, scalars="v", cmap=cmap, clim=clim, lighting=True,
                smooth_shading=True, show_scalar_bar=False, show_edges=False)
    try:
        pl.add_mesh(mesh.extract_feature_edges(), color="#6b7280", opacity=0.35, line_width=1)
    except Exception:
        pass
    pl.add_axes(color="black", line_width=2)
    pl.view_isometric()
    pl.reset_camera()
    pl.camera.zoom(float(job.get("zoom", 1.06)))
    img = Image.fromarray(pl.screenshot(return_img=True)).convert("RGB")
    pl.close()

    ml, mt, mb, mr = 8, 30, 22, 118
    Wc, Hc = W + ml + mr, H + mt + mb
    canvas = Image.new("RGB", (Wc, Hc), "white")
    canvas.paste(img, (ml, mt))
    d = ImageDraw.Draw(canvas)
    title = job.get("title") or ""
    if title:
        f = _font(job.get("title_size", 16))
        bb = d.textbbox((0, 0), title, font=f)
        d.text(((Wc - (bb[2] - bb[0])) / 2, 6), title, font=f, fill="black")
    note = job.get("note") or ""
    if note:
        f2 = _font(12)
        bb = d.textbbox((0, 0), note, font=f2)
        d.text((ml + (W - (bb[2] - bb[0])) / 2, mt + H + 4), note, font=f2, fill="#4b5563")
    cb = _colorbar_strip(cmap, clim, int(H * 0.62), job.get("clabel") or "",
                         fmt=job.get("bar_fmt", "%.1f"))
    canvas.paste(cb, (ml + W + 6, mt + int(H * 0.16)), cb)
    return canvas


def export_scene3d(job: dict) -> str:
    """导出交互 HTML（vtk.js OfflineLocalView）：变形表面 + von Mises，覆盖层用 HTML 画。"""
    import pv_scene_export as SX
    mesh, warped, vals, clim, cmap, scale, disp_geo = _surf3d_geometry(job)
    out = job["out"]
    raw = out + ".raw.html"

    pl = pv.Plotter(off_screen=True, window_size=(1000, 620), border=False)
    pl.set_background("white")
    pl.add_mesh(warped, scalars="v", cmap=cmap, clim=clim, lighting=True,
                smooth_shading=True, show_scalar_bar=False, show_edges=False)
    try:
        pl.add_mesh(mesh.extract_feature_edges(), color="#6b7280", opacity=0.35, line_width=1)
    except Exception:  # noqa: BLE001
        pass
    pl.view_isometric()
    pl.reset_camera()
    pl.camera.zoom(float(job.get("zoom", 1.05)))
    pl.enable_parallel_projection()
    pscale = float(pl.camera.parallel_scale)
    pl.trame.export_html(raw)
    pl.close()

    with open(raw, encoding="utf-8") as f:
        html = f.read()
    os.unlink(raw)
    html = SX.patch_scene_zip(html, parallel_scale=pscale)
    title_fmt = job.get("title_fmt") or (job.get("title") or "")
    stats_fmt = job.get("stats_fmt") or (job.get("note") or "")
    html = SX.inject_overlay(html, title=title_fmt.replace("{S}", "%g" % scale),
                             stats=stats_fmt.replace("{S}", "%g" % scale),
                             cbar_label=job.get("clabel") or "",
                             clim=clim, fmt=job.get("bar_fmt", "%.0f"), cmap=cmap)
    # 页内「变形放大倍数」切换（把 disp 打进 HTML，客户端改顶点后重载场景）
    if job.get("def_scale_ui"):
        import base64 as _b64
        disp_b64 = _b64.b64encode(np.ascontiguousarray(disp_geo, dtype="<f4").tobytes()).decode()
        html = SX.inject_def_scale(html, s0=scale, disp_b64=disp_b64,
                                   umax=float(job.get("umax") or 0.0),
                                   title_fmt=title_fmt, stats_fmt=stats_fmt)
    html = html.replace("html,body{", "html,body{background:#fff;", 1)
    tmp = out + ".tmp.html"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp, out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", required=True)
    a = ap.parse_args()
    jobs = json.load(open(a.jobs, encoding="utf-8"))
    for j in jobs:
        kind = j.get("kind", "contour")
        out = j["out"]
        if kind == "scene3d":
            export_scene3d(j)
            log.debug("[pv] scene3d -> %s (%.2f MB)" % (out, os.path.getsize(out) / 1e6))
            continue
        img = render_contour(j) if kind == "contour" else render_surface3d(j)
        tmp = out + ".tmp.png"
        img.save(tmp, "PNG")
        os.replace(tmp, out)
        log.debug("[pv] %s -> %s (%dx%d)" % (kind, out, img.width, img.height))


if __name__ == "__main__":
    main()

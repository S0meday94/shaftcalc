#!/usr/bin/env python3
"""导出 PyVista 场景为自包含交互 HTML（vtk.js OfflineLocalView）的公共后处理。

与 CFD 侧 `~/gearthermal_vof_poc/scripts/export_scene.py` 同一套定式（都是踩坑后的结论）：
- vtk.js 不渲染 2D 文字（add_text 全丢）→ 标题/脚注用 HTML 覆盖层；
- vtkScalarBarActor 刻度会串成 0–250 → 干脆不要 scalar bar，右侧用 CSS 渐变 + 刻度；
- 相机不导 parallelProjection → 改写内嵌 vtksz（base64 zip）里的相机对象；
- 覆盖层必须在 window load + 350ms 后 append 到 body，且 position:fixed;z-index:9999。

本模块只依赖 stdlib + numpy + matplotlib（pyvista venv 里都有），被
`pv_field_worker.py` 的 scene3d 分支 import。
"""
import base64
import html as H
import io
import json
import re
import zipfile


def cmap_css(cmap_name: str, stops: int = 12) -> str:
    """matplotlib colormap → CSS linear-gradient（竖向，底=lo、顶=hi）。"""
    from matplotlib import colormaps
    cm = colormaps[cmap_name]
    parts = []
    for k in range(stops):
        f = k / (stops - 1)
        r, g, b, _ = cm(f)
        parts.append("rgb(%d,%d,%d) %g%%" % (int(r * 255), int(g * 255), int(b * 255), f * 100))
    return "linear-gradient(to top," + ",".join(parts) + ")"


def patch_scene_zip(html_text: str, *, parallel_scale: float) -> str:
    """改写内嵌 vtksz 里的相机：平行投影 + 给定 parallelScale（世界坐标半高）。"""
    m = re.search(r'const base64Str = "([^"]+)"', html_text)
    if not m:
        return html_text
    z = zipfile.ZipFile(io.BytesIO(base64.b64decode(m.group(1))))
    name = "index.json"
    d = json.loads(z.read(name).decode())
    touched = 0

    def walk(o):
        nonlocal touched
        if isinstance(o, dict):
            if o.get("type") == "vtkOpenGLCamera":
                p = o.setdefault("properties", {})
                p["parallelProjection"] = True
                p["parallelScale"] = float(parallel_scale)
                touched += 1
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(d.get("scene", {}))
    if not touched:
        return html_text
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zo:
        zo.writestr(name, json.dumps(d, separators=(",", ":")))
    b64 = base64.b64encode(buf.getvalue()).decode()
    return html_text[:m.start(1)] + b64 + html_text[m.end(1):]


def inject_overlay(html_text: str, *, title: str, stats: str, cbar_label: str,
                   clim, fmt: str = "%.0f", cmap: str = "jet", n_ticks: int = 6) -> str:
    """注入 HTML 覆盖层（左上标题+统计、右侧竖直色标）与 <title>。"""
    lo, hi = float(clim[0]), float(clim[1])
    ticks = []
    for k in range(n_ticks - 1, -1, -1):   # 从上（hi）到下（lo）
        ticks.append(H.escape(fmt % (lo + (k / (n_ticks - 1)) * (hi - lo))))
    ticks_html = "".join("<span>" + t + "</span>" for t in ticks)
    bar = (
        '<div style="position:fixed;right:14px;top:50%;transform:translateY(-50%);'
        'z-index:9999;pointer-events:none;display:flex;align-items:stretch;gap:6px;'
        "font:12px/1 system-ui,-apple-system,'Noto Sans CJK SC','Microsoft YaHei',sans-serif;"
        'color:#111;background:rgba(255,255,255,.72);padding:6px 8px;border-radius:6px">'
        '<div style="writing-mode:vertical-rl;transform:rotate(180deg);font-size:12px;'
        'display:flex;align-items:center">@LABEL@</div>'
        '<div style="width:16px;height:52vh;background:@CSS@;border:1px solid #94a3b8;'
        'border-radius:2px"></div>'
        '<div style="display:flex;flex-direction:column;justify-content:space-between;'
        'height:52vh">@TICKS@</div></div>'
    ).replace("@LABEL@", H.escape(cbar_label)).replace("@CSS@", cmap_css(cmap)).replace(
        "@TICKS@", ticks_html)
    cap = (
        '<div id="pvCap" style="position:fixed;left:14px;top:10px;z-index:9999;pointer-events:none;'
        "font:13px/1.5 system-ui,-apple-system,'Noto Sans CJK SC','Microsoft YaHei',sans-serif;"
        'color:#111;background:rgba(255,255,255,.72);padding:4px 8px;border-radius:6px">'
        '<div id="pvCapTitle" style="font-size:15px;font-weight:600">@TITLE@</div>'
        '<div id="pvCapStat" style="color:#4b5563;margin-top:2px">@STATS@</div>'
        '<div id="pvCapCtl" style="margin-top:6px;display:flex;gap:6px;align-items:center;'
        'pointer-events:auto"></div></div>'
    ).replace("@TITLE@", H.escape(title)).replace("@STATS@", H.escape(stats))
    helper = (
        "<script>(function(){function add(){var b=document.body;if(!b)return;"
        "var wrap=document.createElement('div');wrap.id='pvOverlay';wrap.style.cssText='position:fixed;inset:0;"
        "z-index:9999;pointer-events:none';wrap.innerHTML=@PAYLOAD@;b.appendChild(wrap);}"
        "if(document.readyState==='complete'){setTimeout(add,350);}"
        "else{window.addEventListener('load',function(){setTimeout(add,350);});}})();</script>"
    ).replace("@PAYLOAD@", json.dumps(cap + bar).replace("</", "<\\/"))
    out = html_text.replace("</body>", helper + "</body>", 1)
    out = re.sub(r"<title>.*?</title>", "<title>" + H.escape(title) + "</title>", out, count=1,
                 flags=re.S)
    return out


def scale_options(s0: float):
    """放大倍数选项：0(未变形) / 1(真实) / s0 的 1/4、1/2、1、2、4 倍。"""
    opts = [0.0, 1.0]
    for q in (0.25, 0.5, 1.0, 2.0, 4.0):
        v = round(float(s0) * q)
        if v > 1:
            opts.append(float(v))
    seen = []
    for v in sorted(set(opts)):
        seen.append(v)
    out = []
    for v in seen:
        if v == 0:
            out.append({"v": 0, "label": "×0 未变形"})
        elif v == 1:
            out.append({"v": 1, "label": "×1 真实变形"})
        else:
            out.append({"v": v, "label": "×%g" % v})
    return out


def inject_def_scale(html_text: str, *, s0: float, disp_b64: str, umax: float,
                     title_fmt: str, stats_fmt: str) -> str:
    """注入页内「变形放大倍数」下拉：客户端改内嵌 vtksz 的顶点后重载场景（不改服务端）。

    disp_b64 = float32 (N*3) base64，与 zip 里 points 顺序一一对应，满足
        warped(s) = warped(s0) + (s - s0) * disp
    """
    import os as _os
    here = _os.path.dirname(_os.path.abspath(__file__))
    jsp = _os.path.join(here, "pv_scene_scale.js")
    with open(jsp, encoding="utf-8") as f:
        js = f.read()
    js = (js.replace("__S0__", json.dumps(float(s0)))
            .replace("__SELS__", json.dumps(scale_options(s0), ensure_ascii=False))
            .replace("__TITLE_FMT__", json.dumps(title_fmt, ensure_ascii=False))
            .replace("__STATS_FMT__", json.dumps(stats_fmt, ensure_ascii=False))
            .replace("__DISP__", disp_b64))
    out = html_text.replace("const base64Str = \"",
                            "window.__SCENE_B64 = \"", 1)
    out = out.replace("OfflineLocalView.load(container, { base64Str });",
                      "const base64Str = window.__SCENE_B64;"
                      "OfflineLocalView.load(container, { base64Str });", 1)
    if "window.__SCENE_B64" not in out:
        return html_text
    return out.replace("</body>", "<script>" + js + "</script></body>", 1)

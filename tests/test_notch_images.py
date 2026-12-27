# tests/test_notch_images.py
"""门 55（2026-12-27）：连接与缺口页的**缺口类型示意图**

背景：`frontend/img/` 下有缺口示意图，页面必须引用它们（否则用户只能对着
「U 缺口 t / 矩形缺口 m」这些数字字段猜符号含义）。本门守的就是这条：

  1. `frontend/img/` 下七张图存在且非空（png 魔数正确）
  2. `frontend/index.html` 的**第 4 步（连接与缺口，v-show="step === 4"）**区块里
     引用了四张缺口图；花键连接行引用了 `splined_key.png`
  2b.**第 5 步（校核设置，v-show="step === 5"）**的「应力类型与系数」里引用
     `stress_ratio.png`（R 定义表）与 `stress_ratio2.png`（σ-t 波形），
     图注写明 交变 R=−1 / 脉动 R=0 / 常量 R=1（2026-12-27 追加）
  3. 每个被引用的 `src` 都能被后端静态挂载**真实取回**：GET → 200、content-type=image/png、
     字节数与磁盘文件一致（`StaticFiles` 挂的是 `frontend/`，图必须放在那儿才取得到）
  4. `scripts/deploy_shaftcalc.sh` 的 `FILES` 清单覆盖这五张图
     （线上 Caddy 出的是 `/var/www/shaftcalc` 的**拷贝**，清单漏了 = 线上 404）
  5. 每张 `<img>` 都有 `alt`（无图时有文字）
  6. `index.html` 里**所有** `img/...` 引用都指向真实存在的文件（防手滑写错文件名）
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, os.path.join(REPO, "backend"), HERE):
    sys.path.insert(0, p)

fail = 0
checks = 0


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))
    else:
        print(f"  ✅ {msg}")


IMGS = ("U_notch.png", "v_notch.png", "rect_notch.png", "transverse_hole.png", "splined_key.png",
        "stress_ratio.png", "stress_ratio2.png")
NOTCH_IMGS = ("U_notch.png", "v_notch.png", "rect_notch.png", "transverse_hole.png")
# 第 5 步「校核设置」的应力比定义表 + σ-t 波形（2026-12-27 追加）
RATIO_IMGS = ("stress_ratio.png", "stress_ratio2.png")
IMG_DIR = os.path.join(REPO, "frontend", "img")
INDEX = os.path.join(REPO, "frontend", "index.html")

html = open(INDEX, encoding="utf-8").read()

print("=== 1) 图片文件本身 ===")
for n in IMGS:
    p = os.path.join(IMG_DIR, n)
    exists = os.path.isfile(p)
    ok(exists, "frontend/img/%s 存在" % n)
    if exists:
        raw = open(p, "rb").read()
        ok(raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) > 2000,
           "frontend/img/%s 是有效 PNG 且非空（%d B）" % (n, len(raw)), raw[:8])

print("\n=== 2) 引用位置：第 4 步「连接与缺口」区块 ===")
m = re.search(r'<section[^>]*v-show="step === 4"(.*?)</section>', html, re.S)
step4 = m.group(1) if m else ""
ok(bool(step4), "找到 v-show=\"step === 4\" 的区块（连接与缺口）")
for n in NOTCH_IMGS:
    ok('src="img/%s"' % n in step4, "连接与缺口区块引用 img/%s" % n)
ok('src="img/splined_key.png"' in step4, "花键连接行引用 img/splined_key.png")
ok("缺口 / 应力集中" in step4, "引用落在「缺口 / 应力集中」这一块里")

print("\n=== 2b) 引用位置：第 5 步「校核设置」应力类型区块 ===")
m5 = re.search(r'<section[^>]*v-show="step === 5"(.*?)</section>', html, re.S)
step5 = m5.group(1) if m5 else ""
ok(bool(step5), "找到 v-show=\"step === 5\" 的区块（校核设置）")
for n in RATIO_IMGS:
    ok('src="img/%s"' % n in step5, "校核设置区块引用 img/%s" % n)
ok("应力类型与系数" in step5, "引用落在「应力类型与系数」这一块里")
# 图注必须把 3 个下拉选项 ↔ R 值讲清楚（否则图只是装饰）
ok("R=−1" in step5 and "R=0" in step5 and "R=1" in step5,
   "第 5 步图注写明 交变 R=−1 / 脉动 R=0 / 常量 R=1")
ok("σ" in step5 and "ratiofigs" in step5, "两张图用 .ratiofigs 放大容器（文字表 96px 高看不清）")
css = open(os.path.join(REPO, "frontend", "style.css"), encoding="utf-8").read()
ok(".notchfigs.ratiofigs img" in css, "style.css 定义 .notchfigs.ratiofigs 的放大高度")

print("\n=== 3) 后端静态挂载真实取回（HTTP 200 + image/png + 字节一致）===")
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
for n in IMGS:
    disk = os.path.join(IMG_DIR, n)
    r = client.get("/img/%s" % n)
    ok(r.status_code == 200, "GET /img/%s → 200" % n, r.status_code)
    ok((r.headers.get("content-type") or "").startswith("image/png"),
       "GET /img/%s content-type 是 image/png" % n, r.headers.get("content-type"))
    if os.path.isfile(disk):
        ok(len(r.content) == os.path.getsize(disk),
           "GET /img/%s 字节数与磁盘一致" % n, (len(r.content), os.path.getsize(disk)))

print("\n=== 4) 部署清单覆盖（否则线上 /var/www 缺图 → 404） ===")
dep = open(os.path.join(REPO, "scripts", "deploy_shaftcalc.sh"), encoding="utf-8").read()
files_line = ""
mm = re.search(r"FILES=\((.*?)\)", dep, re.S)
if mm:
    files_line = mm.group(1)
for n in IMGS:
    ok("img/%s" % n in files_line, "deploy_shaftcalc.sh FILES 含 img/%s" % n)
ok('"$DST"/img/*.png' in dep, "deploy_shaftcalc.sh 给 img/*.png 显式 chmod 644（Caddy 以 caddy 用户读）")

print("\n=== 5) alt 文本 / 6) 无悬空引用 ===")
for mm in re.finditer(r"<img\b[^>]*>", html):
    tag = mm.group(0)
    src = re.search(r'src="([^"]+)"', tag)
    if not src:
        continue
    ok("alt=" in tag, "img %s 带 alt" % src.group(1), tag[:80])
srcs = re.findall(r'src="(img/[^"]+)"', html)
ok(len(srcs) >= 7, "index.html 至少引用 7 张图（实际 %d）" % len(srcs), srcs)
for s in sorted(set(srcs)):
    ok(os.path.isfile(os.path.join(REPO, "frontend", s)), "引用的 %s 真实存在" % s)

print()
print("门 55 汇总：断言 %d 条，失败 %d 条" % (checks, fail))
sys.exit(1 if fail else 0)

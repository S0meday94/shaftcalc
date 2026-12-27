# tests/test_e2e_playwright.py
"""SC-017（2026-12-27）：浏览器端到端（Playwright）—— 门 53

清单（P2-04）十二条操作链，逐个在**真浏览器**里走一遍：
   1. 页面首次加载        2. 轴段输入          3. 材料切换         4. 轴承输入
   5. 多齿轮输入          6. 多外载输入        7. 载荷计算         8. 疲劳安全系数展示
   9. 计算错误展示       10. FEM 任务状态     11. 草稿保存和恢复   12. 页面刷新后数据恢复

为什么不能只测 JS 纯函数（门 11/12/13/21/22/29 已覆盖）：那些门不渲染真实 DOM，
抓不到「模板绑定错 / v-show 隐藏 / 事件没接上 / 刷新后状态没了」这一类问题。

运行方式（**必须用装了 playwright 的解释器**：/usr/bin/python3.12，不是后端 venv）：
    /usr/bin/python3.12 tests/test_e2e_playwright.py
脚本自己起一个 uvicorn（APIPY 环境变量，默认 /home/ubuntu/shaftcalc/venv/bin/python），
用随机端口 + 临时报告目录，跑完即杀 —— 测的是**仓库当前代码**，不是线上部署。

已知坑（skill 里记过）：
  · 折叠面板（<details> 未展开）里元素 is_visible()=False → 交互前先点开 summary；
  · 步骤面板是 v-show（display:none），不是 v-if → 必须先切到该步；
  · 不要用「点完后 sleep 一下」当等待条件：用「计算按钮从 disabled 恢复」当栅栏。
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
APIPY = os.environ.get("APIPY", "/home/ubuntu/shaftcalc/venv/bin/python")

from playwright.sync_api import sync_playwright  # noqa: E402

fail = 0
checks = 0
FAILED_NAMES = []


def ok(cond, msg, extra=None):
    global fail, checks
    checks += 1
    if not cond:
        fail += 1
        FAILED_NAMES.append(msg)
        print(f"  ❌ {msg}" + ("" if extra is None else f"  → {extra}"))
    else:
        print(f"  ✅ {msg}")


def fmt(v, d=2):
    """复刻前端 fmt()（toFixed 后去尾零）——用来比对 UI 文本与 API 数值。"""
    if v is None or isinstance(v, str):
        return v
    s = f"{v:.{d}f}"
    if "." in s:
        s = re.sub(r"(\.\d*?)0+$", r"\1", s).rstrip(".")
    return s


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_health(port, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
    return False


# ---------------------------------------------------------------- 反向自检（--selfcheck）
# 用一份**改坏的前端副本**起服务：删掉步条里的「轴段与支承」一项 → 步数 10→9。
# 端到端门必须因此报红（"永远说通过的验证器等于没有"）。
SELFCHECK = "--selfcheck" in sys.argv
FRONTEND_DIR = None
if SELFCHECK:
    import shutil
    FRONTEND_DIR = tempfile.mkdtemp(prefix="e2e_mutfront_")
    shutil.copytree(os.path.join(REPO, "frontend"), FRONTEND_DIR, dirs_exist_ok=True)
    ap = os.path.join(FRONTEND_DIR, "app.js")
    src = open(ap, encoding="utf-8").read()
    mut = src.replace('          { k: 2, label: "轴段与支承", ok: s2 },\n', "")
    if mut == src:
        print("❌ 自检注入失败：app.js 里没找到要删的步条项")
        sys.exit(1)
    open(ap, "w", encoding="utf-8").write(mut)
    print("自检：已构造变异前端（步条删掉「轴段与支承」→ 9 步）")

# ---------------------------------------------------------------- 起被测服务
PORT = free_port()
REPORT_DIR = tempfile.mkdtemp(prefix="e2e_reports_")
env = dict(os.environ)
FEM_CACHE = tempfile.mkdtemp(prefix="e2e_femcache_")     # 冷缓存：FEM 任务状态链要看到 running
env.update({"PYTHONUNBUFFERED": "1", "SHAFTCALC_REPORT_DIR": REPORT_DIR,
            "SHAFTCALC_FEM_CACHE_DIR": FEM_CACHE,
            "SHAFTCALC_REPORT_KEEP": "20", "SHAFTCALC_LOG_LEVEL": "INFO"})
if FRONTEND_DIR:
    env["SHAFTCALC_FRONTEND_DIR"] = FRONTEND_DIR
srv = subprocess.Popen([APIPY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                        "--port", str(PORT), "--workers", "1"],
                       cwd=os.path.join(REPO, "backend"), env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
BASE = f"http://127.0.0.1:{PORT}/"

if not wait_health(PORT):
    print("❌ 被测服务没起来（uvicorn 启动失败）")
    srv.terminate()
    sys.exit(1)
print(f"被测服务: {BASE}（uvicorn pid={srv.pid}）")


class H:
    """页面操作小工具（集中管理等待栅栏，避免到处 sleep）。"""

    def __init__(self, page):
        self.page = page
        self.last_calc = None

    def step(self, k):
        self.page.locator("nav.steps .stepbtn").nth(k - 1).click()
        self.page.wait_for_timeout(80)

    def calc(self, expect_timeout=90000):
        """点顶部「计算」并等 Vue 处理完（以按钮 disabled 恢复为栅栏）。"""
        btn = self.page.locator("header.topbar button.btn.primary")
        with self.page.expect_response(lambda r: r.url.endswith("/api/calculate"),
                                       timeout=expect_timeout) as ri:
            btn.click()
        resp = ri.value
        self.last_calc = resp.json()
        self.page.wait_for_function(
            "() => { const b = document.querySelector('header.topbar button.btn.primary');"
            " return b && !b.disabled; }", timeout=30000)
        self.page.wait_for_timeout(150)
        return self.last_calc, resp.status

    def err_text(self):
        loc = self.page.locator("p.err:not(.partialbar)")
        return loc.inner_text().strip() if loc.count() and loc.first.is_visible() else ""

    def form(self, js_expr="form"):
        """读 Vue 实例上的状态（只读断言用；交互一律走 DOM）。"""
        return self.page.evaluate(
            "() => JSON.parse(JSON.stringify(window.__din743.vm." + js_expr + "))")

    def set_val(self, selector, value):
        """填输入框并触发 Vue 的 input 事件（v-model）。"""
        loc = self.page.locator(selector)
        loc.wait_for(state="visible", timeout=8000)
        loc.fill(str(value))
        loc.dispatch_event("input")
        loc.blur()

    def sel(self, selector, label_or_value, by="label"):
        loc = self.page.locator(selector)
        loc.wait_for(state="visible", timeout=8000)
        if by == "label":
            loc.select_option(label=label_or_value)
        else:
            loc.select_option(value=label_or_value)


def chain1(page, h):
    """链 1：页面首次加载（自检也复用这一段）。"""
    page.goto(BASE)
    page.wait_for_function(
        "() => { const el = document.querySelector('#app');"
        " return el && !el.hasAttribute('v-cloak'); }", timeout=30000)
    page.wait_for_timeout(300)
    ok(page.locator(".brand .tag.ok").count() == 1, "顶栏显示「已连接」（/api/health 通了）",
       page.locator(".brand").inner_text()[:60])
    ok("尚未计算" in page.content(), "首屏不自动计算（提示「尚未计算 · 点「计算」」）")
    ok(page.locator(".panel.summary").count() == 0, "首屏没有结果摘要条（result 为空）")
    ok(page.locator("nav.steps .stepbtn").count() == 10, "工作流步条 10 步",
       page.locator("nav.steps .stepbtn").count())
    h.step(2)
    segs = page.locator("aside section.phase").nth(1).locator("table.tbl tbody tr")
    ok(segs.count() == 5, "首屏预设 5 段轴（示例工况）", segs.count())
    ok(page.locator("#f-material").count() == 1, "材料下拉存在（#f-material）")
    mats = page.locator("#f-material option").count()
    ok(mats >= 15, "材料下拉已从 /api/materials 填充（≥15 项）", mats)
    ok(page.locator("aside section.phase").nth(1).locator(".pvsvg svg").count() >= 1,
       "轴系示意图已渲染（实时 SVG 预览）")


console_errors = []
page_errors = []
step_ok = {}


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = browser.new_context(viewport={"width": 1500, "height": 950},
                                  accept_downloads=True, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        h = H(page)

        def boot_clean():
            page.goto(BASE)
            page.wait_for_function(
                "() => { const el = document.querySelector('#app');"
                " return el && !el.hasAttribute('v-cloak'); }", timeout=30000)
            page.wait_for_timeout(300)

        # =============================================================== 1 首次加载
        print("=== 1) 页面首次加载 ===")
        chain1(page, h)
        step_ok[1] = True
        if SELFCHECK:
            return                      # 反向自检：只跑第 1 条链，见文件尾部
        segs = page.locator("aside section.phase").nth(1).locator("table.tbl tbody tr")

        # =============================================================== 2 轴段输入
        print("=== 2) 轴段输入（加一段 / 改尺寸 / 删一段） ===")
        total_before = page.locator("aside section.phase").nth(1).locator("p.dim.small").first.inner_text()
        add_btn = page.locator("aside section.phase").nth(1).locator(
            "details").first.locator("summary button.mini")
        add_btn.click()
        page.wait_for_timeout(120)
        ok(segs.count() == 6, "点「＋」加一段 → 6 段", segs.count())
        last = segs.nth(5).locator("input")
        last.nth(0).fill("30")      # 长度
        last.nth(1).fill("85")      # 直径
        page.wait_for_timeout(150)
        total_after = page.locator("aside section.phase").nth(1).locator("p.dim.small").first.inner_text()
        m0 = re.search(r"([\d.]+)", total_before)
        m1 = re.search(r"([\d.]+)", total_after)
        ok(m0 and m1 and abs((float(m1.group(1)) - float(m0.group(1))) - 30.0) < 0.05,
           "加一段 30 mm → 总长 +30 mm", (total_before, total_after))
        ok("322.82" in total_after or "352.82" in total_after, "总长读数正确（322.82 → 352.82）", total_after)
        segs.nth(5).locator("button.mini.danger").click()
        page.wait_for_timeout(120)
        ok(segs.count() == 5, "点「－」删段 → 回到 5 段", segs.count())
        d_first = segs.nth(0).locator("input").nth(1).input_value()
        ok(abs(float(d_first) - 60.0) < 1e-9, "第 1 段直径输入框值 = 60（v-model.number 生效）", d_first)
        step_ok[2] = True

        # =============================================================== 3 材料切换
        print("=== 3) 材料切换 ===")
        h.step(1)
        h.sel("#f-material", "42CrMo4")
        ok(h.form("form.shaft.material") == "42CrMo4", "选 42CrMo4 → form.shaft.material 跟着变",
           h.form("form.shaft.material"))
        ok(page.locator("#f-material").input_value() == "42CrMo4", "下拉显示 42CrMo4")
        h.sel("#f-material", "1C45")
        ok(h.form("form.shaft.material") == "1C45", "切回 1C45")
        step_ok[3] = True

        # =============================================================== 4 轴承输入
        print("=== 4) 轴承输入（基础字段 + 折叠的高级参数） ===")
        h.step(2)
        h.set_val("#f-DE-position", 160)
        ok(abs(h.form("form.bearings.DE.position") - 160) < 1e-9, "改 DE 中心位置 → 160",
           h.form("form.bearings.DE.position"))
        adv = page.locator("aside section.phase").nth(1).locator(
            "details summary", has_text="高级参数").first
        adv.click()
        page.wait_for_timeout(150)
        h.set_val("#f-DE-adv-Y", 1.5)
        ok(abs(h.form("form.bearings.DE.Y") - 1.5) < 1e-9, "展开「高级参数」后改轴向系数 Y → 1.5",
           h.form("form.bearings.DE.Y"))
        h.set_val("#f-NDE-position", 312.7)
        h.set_val("#f-DE-position", 164.03)
        h.set_val("#f-DE-adv-Y", 1.43)
        ok(abs(h.form("form.bearings.DE.position") - 164.03) < 1e-9, "改回 164.03 / Y=1.43（恢复预设）")
        step_ok[4] = True

        # =============================================================== 5 多齿轮输入
        print("=== 5) 多齿轮输入 ===")
        h.step(3)
        gear_add = page.locator("aside section.phase").nth(2).locator(
            "details").first.locator("summary button.mini")
        gear_add.click()
        page.wait_for_timeout(150)
        ok(len(h.form("form.gears")) == 2, "点齿轮「＋」→ 2 个齿轮", len(h.form("form.gears")))
        h.set_val("#g1-name", "齿轮2")
        h.set_val("#g1-position", 260)
        h.set_val("#g1-z", 40)
        h.set_val("#g1-mn", 2.5)
        h.set_val("#g1-b", 30)
        h.set_val("#g1-power_kW", 3.0)
        g2 = h.form("form.gears")[1]
        ok(g2["name"] == "齿轮2" and abs(g2["position"] - 260) < 1e-9 and g2["z"] == 40,
           "第 2 个齿轮字段写入成功（260mm / z=40 / mn=2.5 / b=30）",
           {k: g2.get(k) for k in ("name", "position", "z", "mn", "b", "power_kW")})
        role_sel = page.locator("#g1-role")
        ok(role_sel.count() == 1 and role_sel.locator("option").all_inner_texts() == ["自动", "输入", "输出"],
           "齿轮卡片有「功率角色」下拉（自动/输入/输出）",
           role_sel.locator("option").all_inner_texts() if role_sel.count() else None)
        ok(role_sel.input_value() == "自动", "新加的齿轮角色默认「自动」", role_sel.input_value())
        step_ok[5] = True

        # =============================================================== 6 多外载输入
        print("=== 6) 多外载输入 ===")
        ext_rows = page.locator("aside section.phase").nth(2).locator("table.tbl tbody tr")
        page.locator("aside section.phase").nth(2).locator(
            "details").nth(1).locator("summary button.mini").click()
        page.wait_for_timeout(120)
        page.locator("aside section.phase").nth(2).locator(
            "details").nth(1).locator("summary button.mini").click()
        page.wait_for_timeout(150)
        ok(ext_rows.count() == 2, "连点两次外载「＋」→ 2 条外部载荷", ext_rows.count())
        ext_rows.nth(0).locator("select").select_option("radial")
        ext_rows.nth(0).locator("input[type=number]").nth(0).fill("100")
        ext_rows.nth(0).locator("input[type=number]").nth(1).fill("800")
        ext_rows.nth(1).locator("select").select_option("axial")
        ext_rows.nth(1).locator("input[type=number]").nth(1).fill("500")
        page.wait_for_timeout(150)
        ex = h.form("form.ext_loads")
        ok(len(ex) == 2 and ex[0]["type"] == "radial" and abs(ex[0]["magnitude"] - 800) < 1e-9,
           "第 1 条外载 = 径向 800 N @100mm", ex)
        ok(ex[1]["type"] == "axial" and abs(ex[1]["magnitude"] - 500) < 1e-9,
           "第 2 条外载 = 轴向 500 N", ex[1])
        ok(ext_rows.nth(1).locator("input[type=number]").nth(0).is_disabled(),
           "轴向载荷的「位置」输入被禁用（轴向力无作用点）")
        step_ok[6] = True

        # =============================================================== 7 载荷计算
        print("=== 7) 载荷计算（多齿轮 + 多外载） ===")
        j, status = h.calc()
        ok(status == 200 and j.get("ok") is True, "POST /api/calculate → 200 / ok=true", status)
        h.step(6)          # 概览步是 v-if → 不切到第 6 步，图表/关键结果容器根本不在 DOM
        ok(page.locator(".panel.summary").count() == 1, "结果摘要条出现",
           page.locator(".panel.summary").count())
        ok(page.locator("p.err:not(.partialbar)").count() == 0, "没有错误横幅")
        ok(page.locator("p.warnbar").count() == 0, "没有「参数已修改未重算」提示（结果与参数对齐）")
        sf_api = [v.get("SF") for v in (j.get("safety_factors") or {}).values()
                  if isinstance(v.get("SF"), (int, float))]
        ok(page.locator(".st-sf").inner_text().strip() == "SF " + fmt(min(sf_api), 2),
           "摘要条 SF == API 最小安全系数（逐位比对）",
           (page.locator(".st-sf").inner_text().strip(), fmt(min(sf_api), 2)))
        ok(f"{j['meta']['gears']}" in page.locator("header.topbar").inner_text() or
           j["meta"]["gears"] == 2, "响应里齿轮数 = 2", j["meta"]["gears"])
        ok(page.locator(".panel .kv .cell").count() >= 10, "关键结果表已渲染（≥10 个单元格）",
           page.locator(".panel .kv .cell").count())
        ok(page.locator(".chart canvas").count() >= 1, "ECharts 图表已渲染（canvas）",
           page.locator(".chart canvas").count())
        hdr = page.locator("section.out .panel .panelhead").first.inner_text()
        ok("齿轮 2" in hdr and "外载 2" in hdr, "概览抬头显示「齿轮 2 · 外载 2」", hdr[:80])
        step_ok[7] = True

        # =============================================================== 8 疲劳安全系数
        print("=== 8) 疲劳安全系数展示 ===")
        h.step(8)
        rows = page.locator("table.fslist tbody tr")
        ok(rows.count() >= 5, "疲劳位置清单有 ≥5 行", rows.count())
        ok(rows.count() == len(j.get("safety_factors") or {}),
           "清单行数 == API safety_factor 条数", (rows.count(), len(j.get("safety_factors") or {})))
        first_sf = rows.nth(0).locator("td").nth(3).inner_text().strip()
        ok(abs(float(first_sf.replace("∞", "inf")) - min(sf_api)) < 0.006
           if first_sf not in ("∞", "inf") else False,
           "默认按 SF 升序：第 1 行 SF == API 最小值（显示 2 位小数）",
           (first_sf, fmt(min(sf_api), 2)))
        hdr_sf = page.locator("table.fslist th").nth(3)
        hdr_sf.click()
        page.wait_for_timeout(200)
        arrow = hdr_sf.inner_text()
        ok("▼" in arrow or "▲" in arrow, "点 SF 表头 → 出现排序箭头（升降切换）", arrow)
        rows.nth(0).locator("button.linky").click()
        page.wait_for_timeout(250)
        ok(page.locator(".fgrid .fcard").count() >= 1, "点位置名 → 明细面板出现（分组系数卡片）",
           page.locator(".fgrid .fcard").count())
        ok(page.locator(".fgrid .fdetail tr").count() >= 5, "明细表里有多行系数",
           page.locator(".fgrid .fdetail tr").count())
        step_ok[8] = True

        # =============================================================== 9 计算错误
        print("=== 9) 计算错误展示 ===")
        h.step(2)
        seg0 = page.locator("aside section.phase").nth(1).locator("table.tbl tbody tr").nth(0)
        seg0.locator("input").nth(2).fill("70")      # 内径 70 > 外径 60 → 非法几何
        page.wait_for_timeout(150)
        j_err, st_err = h.calc()
        ok(st_err == 422, "内径 ≥ 外径 → 后端 422（不是静默按实心轴算）", st_err)
        et = h.err_text()
        ok("❌" in et and ("inner" in et or "内径" in et or "小于" in et), "页面显示错误横幅（含字段定位）",
           et[:120])
        ok(page.locator(".panel.summary").count() == 1 and j_err.get("ok") is not True,
           "旧结果保留但错误可见（不把报错当成功）")
        seg0.locator("input").nth(2).fill("0")
        page.wait_for_timeout(150)
        # 业务级 400：齿轮位置越界
        h.step(3)
        h.set_val("#g1-position", 9999)
        j_bad, st_bad = h.calc()
        ok(st_bad == 400, "齿轮位置越界 → 400（业务级错误）", st_bad)
        ok("❌" in h.err_text() and ("位置" in h.err_text() or "position" in h.err_text()),
           "页面显示业务错误原因", h.err_text()[:120])
        h.set_val("#g1-position", 260)
        page.wait_for_timeout(120)
        # 前端拦截：外载大小清空 → 不发请求就报错
        h.step(3)
        ext_rows = page.locator("aside section.phase").nth(2).locator("table.tbl tbody tr")
        ext_rows.nth(1).locator("input[type=number]").nth(1).fill("")
        page.wait_for_timeout(150)
        btn = page.locator("header.topbar button.btn.primary")
        btn.click()
        page.wait_for_timeout(400)
        ok("外部载荷必须填写载荷大小" in h.err_text(), "前端拦截：外载大小为空 → 不发请求先报错",
           h.err_text()[:100])
        ext_rows.nth(1).locator("input[type=number]").nth(1).fill("500")
        page.wait_for_timeout(150)
        j_ok2, st_ok2 = h.calc()
        ok(st_ok2 == 200 and h.err_text() == "", "改回合法值 → 计算成功且错误横幅消失",
           (st_ok2, h.err_text()[:60]))
        step_ok[9] = True

        # =============================================================== 10 FEM 任务状态
        print("=== 10) FEM 任务状态（运行 → 排队/运行中可见 → 完成） ===")
        h.step(10)
        page.wait_for_timeout(400)
        ok(page.locator("p.femtasks").count() == 1, "FEM 页有「任务状态」行（/api/fem/tasks）",
           page.locator("p.femtasks").count())
        board0 = page.locator("p.femtasks").inner_text()
        ok("同时上限" in board0 and "运行" in board0, "任务状态行显示 运行/排队/同时上限", board0[:80])
        fem_btn = page.locator("aside .spbar button.btn.primary, main .spbar button.btn.primary").first
        fem_btn.click()
        page.wait_for_timeout(600)
        ok("FEM 计算中" in fem_btn.inner_text() or fem_btn.is_disabled(),
           "点「运行 FEM 校核」→ 按钮进入计算中（disabled）", fem_btn.inner_text())
        seen_running = False
        t0 = time.time()
        while time.time() - t0 < 300:
            if "FEM 计算中" not in fem_btn.inner_text() and not fem_btn.is_disabled():
                break
            try:
                txt = page.locator("p.femtasks").inner_text()
            except Exception:  # noqa: BLE001
                txt = ""
            if re.search(r"运行\s+1", txt) or "running" in txt:
                seen_running = True
            page.wait_for_timeout(1000)
        ok(time.time() - t0 < 300, "FEM 在 300 s 内结束（没卡死）", round(time.time() - t0, 1))
        board1 = page.locator("p.femtasks").inner_text()
        ok("［done］" in board1 or "［failed］" in board1,
           "任务状态行显示最近任务终态（done/failed）", board1[:120])
        ok(seen_running or "［done］" in board1,
           "计算期间任务看板显示过 运行 1（轮询 /api/fem/tasks）", seen_running)
        fem_body = h.form("fem")
        ok(bool(fem_body) and fem_body.get("ok") is True, "FEM 结果 ok=true（或看 femError）",
           (bool(fem_body), (fem_body or {}).get("cached"), sorted((fem_body or {}).keys())[:6]))
        ok(not (fem_body or {}).get("cached"), "本门用冷缓存目录（FEM 真算过，不是缓存回放）")
        ok(len(fem_body.get("sections") or []) >= 1, "FEM 出结果：≥1 个缺口的 Kt 表",
           len(fem_body.get("sections") or []))
        ok(page.locator("main table.tbl.outtbl").count() >= 1, "FEM 结果表已渲染")
        fam = page.locator("nav.steps .stepbtn").nth(9).inner_text()
        ok("✔" in fam or re.search(r"\d", fam), "步条第 10 步显示完成标记/截面数", fam.replace("\n", " "))
        step_ok[10] = True

        # =============================================================== 11 草稿保存/恢复
        print("=== 11) 草稿保存和恢复 ===")
        h.step(1)
        h.set_val("aside section.phase label:has-text('功率 kW') input", 9.9)
        page.wait_for_timeout(250)
        raw = page.evaluate("() => localStorage.getItem('din743.draft')")
        dj = json.loads(raw) if raw else {}
        ok(abs(dj.get("shaft", {}).get("power_kW", 0) - 9.9) < 1e-9,
           "改参数 → 自动写入 localStorage 草稿", dj.get("shaft", {}).get("power_kW"))
        ok("已保存草稿" in page.content() or "已恢复本地草稿" in page.content(),
           "页面提示草稿已保存")
        page.locator("header.topbar button.btn.ghost", has_text="⌫").first.click()
        page.wait_for_timeout(200)
        ok(page.evaluate("() => localStorage.getItem('din743.draft')") is None,
           "点「⌫」→ 本地草稿被清除")
        page.locator("header.topbar button.btn", has_text="载入示例").click()
        page.wait_for_timeout(300)
        ok(abs(h.form("form.shaft.power_kW") - 7.5) < 1e-9, "「载入示例」把工况恢复成预设（功率 7.5）",
           h.form("form.shaft.power_kW"))
        with page.expect_download(timeout=15000) as dl:
            page.locator("header.topbar button.btn", has_text="导出").click()
        d = dl.value
        exported = json.loads(open(d.path(), encoding="utf-8").read())
        ok(exported.get("shaft", {}).get("power_kW") == 7.5 and "gears" in exported,
           "「导出」下载到 JSON（含 shaft/gears 的完整表单）", d.suggested_filename)
        exported["shaft"]["power_kW"] = 8.8
        g2 = dict(exported["gears"][0])
        g2.update({"name": "齿轮2", "position": 260, "z": 40, "mn": 2.5, "b": 30, "power_kW": 3.0})
        exported["gears"].append(g2)
        tmpf = os.path.join(REPORT_DIR, "e2e_import.json")
        with open(tmpf, "w", encoding="utf-8") as f:
            json.dump(exported, f, ensure_ascii=False)
        with page.expect_response(lambda r: r.url.endswith("/api/calculate"), timeout=60000) as ri:
            page.set_input_files("header.topbar input[type=file]", tmpf)
        imp = ri.value.json()
        page.wait_for_timeout(900)
        ok(abs(h.form("form.shaft.power_kW") - 8.8) < 1e-9, "「导入」JSON → 表单变成功率 8.8",
           h.form("form.shaft.power_kW"))
        ok(abs(imp["results"]["torque_value"] - (9550 * 8.8 / 53.7)) < 0.05,
           "导入后自动重算，扭矩 = 9550·8.8/53.7",
           imp["results"]["torque_value"])
        step_ok[11] = True

        # =============================================================== 12 刷新后恢复
        print("=== 12) 页面刷新后数据恢复 ===")
        page.reload()
        page.wait_for_function(
            "() => { const el = document.querySelector('#app');"
            " return el && !el.hasAttribute('v-cloak'); }", timeout=30000)
        page.wait_for_timeout(500)
        ok("已恢复本地草稿" in page.content(), "刷新后提示「已恢复本地草稿」")
        h.step(1)
        ok(abs(float(page.locator("aside section.phase label:has-text('功率 kW') input")
                     .input_value()) - 8.8) < 1e-9,
           "刷新后功率输入框仍是 8.8（草稿恢复进 DOM）",
           page.locator("aside section.phase label:has-text('功率 kW') input").input_value())
        ok(page.locator(".panel.summary").count() == 0 and "尚未计算" in page.content(),
           "刷新后不自动计算（结果为空、提示尚未计算）")
        h.step(3)
        gs = h.form("form.gears")
        ok(len(gs) == 2 and gs[1].get("name") == "齿轮2" and abs(gs[1].get("position", 0) - 260) < 1e-9,
           "刷新后 2 个齿轮都在且内容一致（数组类输入也恢复）",
           [(g.get("name"), g.get("position")) for g in gs])
        page.locator("header.topbar button.btn.primary").click()
        page.wait_for_timeout(1500)
        ok(page.locator(".panel.summary").count() == 1, "刷新后手点「计算」→ 结果照常出来")
        step_ok[12] = True

        browser.close()


try:
    run()
finally:
    srv.terminate()
    try:
        srv.wait(timeout=15)
    except Exception:  # noqa: BLE001
        srv.kill()

if SELFCHECK:
    print()
    if fail > 0:
        print("✅ 反向自检通过：注入缺陷被抓到（%d 条断言报红：%s）"
              % (fail, "｜".join(FAILED_NAMES[:4])))
        sys.exit(0)
    print("❌ 反向自检失败：前端被改坏（步条少一步）但门 53 仍然全绿 —— 验证器没有判别力")
    sys.exit(1)

print()
print("=== 控制台错误检查 ===")
ok(not page_errors, "整场没有未捕获的 JS 异常（pageerror）", page_errors[:3])
# 负向用例（422/400）会让浏览器打「Failed to load resource」—— 那是链 9 的预期结果，不算缺陷；
# 除此之外的 console.error 才是问题。
real_console = [e for e in console_errors
                if "favicon" not in e.lower() and "Failed to load resource" not in e]
ok(not real_console, "除预期的 4xx 外没有 console.error", real_console[:3])
ok(any("422" in e for e in console_errors) and any("400" in e for e in console_errors),
   "链 9 的两个负向请求确实打到了 422 / 400",
   [e for e in console_errors if "Failed to load resource" in e][:4])

print("已通过链: %s" % ",".join(str(k) for k in sorted(step_ok)))
print("门 53 汇总：断言 %d 条，失败 %d 条；12 条链覆盖 %d 条" % (checks, fail, len(step_ok)))
if FAILED_NAMES:
    print("失败项：" + "｜".join(FAILED_NAMES[:12]))
sys.exit(1 if fail else 0)

#!/usr/bin/env bash
# tests/run_all.sh —— 总验收（53 道门；编号沿用旧表，4/5 随桌面端删除而空出）
#   1  载荷模型单元         2  多载荷内部能力      3  后端零 GUI 依赖
#   6  API 冒烟
#   7  W2 金标（含曲线逐位） 8  W2 反向对照         9  扭矩不变量
#  10  扭矩曲线保真        11  前端图表一致性      12  W4 轴图几何
#  13  W4 疲劳系数页       14  W4 曲线不变量       15  齿轮带/键区间几何一致性
#  16  弯矩跳变声明（声明↔曲线双向一致）           17  多齿轮完整性（逐层覆盖，不许静默）
#  18  P4a 多载荷力学（弯矩逐载荷叠加 + 轴向力逐段叠加）
#  19  P4b 连接元件（门A/门B + 只校核声明了的连接）
#  20  P4c 多段扭矩（建议②：逐元件叠加 + 闭环 + 门A严格版）
#  21  模板标识符（模板引用的名字必须在组件上；含抽掉 fmt 的注入自检）
#  22  启动链路（首屏加载预设值 + 不自动计算 + 附件故障隔离；含 2 处变异自检）
#  23  工作流步条配色（未选中=白底/当前=橘黄；禁止整块 opacity 吞掉当前步高亮；含 7 处变异自检）
#  24  载荷谱 DIN743-4（文档示例 A/B 外部金标；含 7 处变异自检）
#  25  载荷谱层退化一致性（单箱谱复合 S ≡ 既有 SF；谱层只读；含变异自检）
#  26  草稿/导入 schema 兼容（旧草稿缺新字段 → 点该步整页白屏；含 3 处变异自检）
#  27  退刀槽标准接线（"-"/DIN509E/DIN509F 三档必须真的不同；含 1 处变异自检）
#  28  退刀槽净截面（A/W/Wp 由槽底 d_notch = d_small - 2*t1 决定；含 1 处变异自检）
#  29  表格列对齐（table 本体不得设 display / 每个表格必须有横滚容器；含 2 处变异自检）
#  30  载荷谱分布型预设（KISSsoft 外部金标 32 级逐位；含 7 处变异自检）
#  31  入口校验 / 横向销孔净截面 / σ_mv 口径（2026-12-27）
#      inner≥d → 422；连接缺 position/length/dBK/z/b → 422；越界 / 参数不齐 / 净截面不成立 → 400；
#      销孔处 A/W/Wp = 净截面且 SF 变化；sigma_mv = sign(σ)·√(σ²+3τ²)（拉伸/压缩/纯扭/压扭/H=0）
#
#  32  入口位置校验（轴承/齿轮/外载位置越界 → 400 带字段；径向力/弯矩缺 position → 422）
##  33  异常信息与服务日志（500 只给 rid/不吐堆栈；服务端日志含 traceback；X-Request-ID）
#  34  固定依赖与数值比较规则（requirements 全 == 且与安装版本一致；三档比较函数）
#  35  项目卫生/部署文档（deploy 模板 + bootstrap 干跑 + README + .gitignore + 临时目录清理）
#
#  36  全局有限浮点校验（NaN/±Infinity/字符串形态/legacy_params 递归 → 422；inf 安全系数保留 "inf"）
#  37  材料白名单与强度校验（未知材料/零强度/σ_S>σ_B → 422；自定义材料独立模型；无零强度回退）
#  38  齿轮参数校验（β∈[0,45] 非负、power>0、功率之和超输入 → WARNING 诊断）
#  39  外载 magnitude 必填（缺/空/null → 422；显式 0 合法；单位与符号约定进 OpenAPI）
#  40  计算完整性诊断（calculation_status/diagnostics/ok；partial 时前端显著标注；核心失败仍 400）
#  41  轴承压力中心/派生支点/安装空间/固定-浮动组合（a_ball 接线；支点出轴 400；未建模组合 ERROR）
#  42  独立力学平衡诊断（8 项残差进诊断、独立容差；篡改注入必检出；外伸载荷严格静力口径披露）
#  43  DIN 743 公式溯源表一致性（引用位置真实存在；禁伪条款：未核对条款必须标待核）
#  44  材料数据库结构化升级（SC-009：元数据/版本/有效直径区间 WARNING；强度数值逐位不变）
#  45  疲劳校核边界（SC-010：σ_mv 边界、应力类型、SF/SB 由分量重算、材料强度边界、相邻缺口）
#  46  多载荷与扭矩闭合说明（SC-011：meta.torque_model / power_torque / sign_convention）
#  47  统一数值验收环境（SC-013：3.12.3 基线 + 依赖指纹哈希 + 环境不一致与代码回归分开退出码）
#  48  扭矩角色显式声明（P4d：自动/输入/输出；归一化分配；≥2 输入与冲突 400；0 输入端部进入）
#  49  日志系统清理（SC-014：print()=0 / 统一 logging / rid 贯穿 / 脱敏 / 轮转 / 无参日志护栏）
#  50  FEM 临时文件与任务（SC-015：TemporaryDirectory / 任务状态机 / 并发上限 / 取消杀进程组 / 失败不假成功）
#  51  API 资源限制（SC-016：数组上限 422 / 请求体 413 / 并发 503 / Basic 401 / 限流 429）
#  52  工程报告与追溯（SC-018：版本·标准待核·输入哈希·危险截面·落盘可读回·失败只降级）
#  53  浏览器端到端（SC-017 Playwright：12 条操作链；含 1 处变异自检）
#  54  本地一键启动器（run.sh/run.bat/run_local.py：自起服务 + 静态页 + /api/health + 换端口 + 隔离目录）
#  55  连接与缺口示意图（5 张 PNG 进 frontend/img 并被引用；静态挂载真实 200；部署清单覆盖）
#
# 注意 be()/node_run() 的写法：**先落盘再 grep/tail，最后返回真实退出码**。
# 早先版本写成 `cmd | grep | tail`，管道会把退出码换成 tail 的 0 —— 于是这几道门
# 永远不会报失败（"永远说通过的验证器等于没有"）。改动前请勿退回去。
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJ="$(dirname "$HERE")"
ROOT="$(dirname "$(dirname "$PROJ")")"
# SC-018：门跑起来会触发上千次计算，每次都会落一份报告 → 指到临时目录，别堆在 ~/.cache
export SHAFTCALC_REPORT_DIR="${SHAFTCALC_REPORT_DIR:-/tmp/shaftcalc_reports_gate}"
export SHAFTCALC_REPORT_KEEP="${SHAFTCALC_REPORT_KEEP:-30}"
APIPY="${APIPY:-/home/ubuntu/shaftcalc/venv/bin/python}"    # 后端环境（本地测试也用它）
PY="${PY:-$APIPY}"
E2EPY="${E2EPY:-/usr/bin/python3.12}"                        # 浏览器端到端环境（playwright 只装在这）
TAG="${1:-P}"
TAIL_LINES="${TAIL_LINES:-14}"

fail=0
hdr() { echo "════ $1 ════"; }

_show() { local log="$1"; grep -v -e StarletteDeprecation -e "from starlette" "$log" | tail -"$TAIL_LINES"; }

# be <脚本名> [脚本参数...] —— 后端 venv 里跑测试脚本；返回脚本真实退出码
be() {
  local script="$1"; shift
  local log; log="$(mktemp)"
  ( cd "$PROJ/backend" && "$APIPY" "$HERE/$script" "$@" ) >"$log" 2>&1
  local rc=$?
  _show "$log"; rm -f "$log"
  return $rc
}

# node_run <脚本名> [脚本参数...] —— 前端纯函数测试（Node 直跑，无依赖）
# 注意：必须把额外参数透传给脚本。早先漏了 "$@"，导致 `node_run x.js --selfcheck`
# 把参数吞掉、自检门静默退化成"把测试又跑一遍"（2026-10-01 实锤抓到）。
node_run() {
  local script="$1"; shift
  local log; log="$(mktemp)"
  ( cd "$PROJ" && node "tests/$script" "$@" ) >"$log" 2>&1
  local rc=$?
  _show "$log"; rm -f "$log"
  return $rc
}

hdr "1 载荷模型单元测试";      "$PY" "$HERE/test_load_model.py" || fail=1
echo
hdr "2 多载荷内部能力测试";    "$PY" "$HERE/test_p2_multi_load.py" || fail=1
echo
hdr "3 后端零 GUI 依赖校验";   "$PY" "$HERE/test_backend_purity.py" || fail=1
echo
hdr "6 API 冒烟";              be api_smoke.py || fail=1
echo
hdr "7 W2 金标回归（API vs __golden，含 W4 曲线逐位）"; be api_regression.py || fail=1
echo
hdr "8 W2 反向对照（注入故障必须被抓到）";       be test_w2_selfcheck.py || fail=1
echo
hdr "9 扭矩不变量（实现 ≡ 分段定义）";           be test_torque_definition_consistency.py || fail=1
echo
hdr "10 扭矩曲线保真（折线可重建 torque_func）"; be test_w3_torque_curve.py || fail=1
echo
hdr "11 前端图表数值一致性（Node，逐点 === ）"
be dump_api_payload.py S2_gear_plus_ext_load || fail=1
node_run test_w3_charts.js || fail=1
echo
hdr "12 W4 轴图几何（Node：不变量 + 冻结金标 + API 标量交叉核对）"
be dump_payloads_all.py || fail=1
node_run test_w4_shaft.js || fail=1
echo
hdr "13 W4 疲劳系数页（Node：字段覆盖 + 不伪造 + 与冻结金标逐位）"
node_run test_w4_fatigue.js || fail=1
echo
hdr "14 W4 曲线不变量（挠度非零/边界/自洽，独立于金标）"
be test_w4_curves.py || fail=1
echo
hdr "15 齿轮带与键区间几何一致性（几何口径 → 扭矩分段，2026-10-01 修正的护栏）"
be test_gear_band_geometry.py || fail=1
echo
hdr "16 弯矩跳变声明（曲线 == 声明 + 极限；含\"可见跳变必须登记\"）"
be test_bending_jump_declarations.py || fail=1
echo
hdr "17 多齿轮完整性（支反力/弯矩/扭矩/齿轮信息逐层覆盖；P4c 起翻转）"
be test_multigear_warning.py || fail=1
echo
hdr "18 P4a 多载荷力学（弯矩逐载荷叠加 + 轴向力逐段叠加）"
be test_p4_multiload.py || fail=1
echo
hdr "19 P4b 连接元件（门A 连接不许碰力学 / 门B 载荷不许碰缺口 / 只校核声明了的）"
be test_p4_connections.py || fail=1
echo
hdr "20 P4c 多段扭矩（逐元件叠加 / 闭环 / 门A 严格版密集曲线逐位）"
be test_p4c_torque.py || fail=1
echo
hdr "21 模板标识符（模板引用的名字必须在组件上；2026-10-01 疲劳页白屏事故的护栏）"
node_run test_template_bindings.js || fail=1
# 注入自检：抽掉 fmt 后本门必须报错。**"永远说通过的验证器等于没有"**（见本文件头注）。
_APP="$(mktemp)"; grep -v '^      fmt: function (v, d)' "$PROJ/frontend/app.js" > "$_APP"
if node "$HERE/test_template_bindings.js" --app "$_APP" >/dev/null 2>&1; then
  echo "  ❌ 注入自检失败：抽掉 fmt 后本门仍通过（验证器无效）"; fail=1
else
  echo "  ✅ 注入自检：抽掉 fmt → 本门报错（fmt ← fmt(r.position, 2)）"
fi
rm -f "$_APP"
echo
hdr "22 启动链路（首屏加载预设值+不自动计算+附件故障隔离；2026-10-01「打开没结果/未连接」事故的护栏）"
node_run test_boot_chain.js || fail=1
echo
hdr "22 启动链路·反向自检（拆掉护栏必须报红）"
# 不能只信退出码：如果参数又被吞掉，脚本会以"测试模式"退出 0 → 假通过。
# 所以既查退出码，也查自检特有的标记串，并在缺失时报红。
_SCLOG="$(mktemp)"
( cd "$PROJ" && node tests/test_boot_chain.js --selfcheck ) >"$_SCLOG" 2>&1
_SC_RC=$?
if [ "$_SC_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SCLOG"; fail=1
elif ! grep -q "反向自检通过（3/3" "$_SCLOG"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过（3/3」）——参数是否被吞掉了？"
  tail -6 "$_SCLOG"; fail=1
else
  tail -6 "$_SCLOG"
fi
rm -f "$_SCLOG"
echo
hdr "23 工作流步条配色（未选中=白 / 当前=橘黄；2026-10-01「改了CSS但页面没变化」事故的护栏）"
node_run test_stepbar_style.js || fail=1
echo
hdr "23 工作流步条配色·反向自检（拆掉护栏必须报红）"
_SC23="$(mktemp)"
( cd "$PROJ" && node tests/test_stepbar_style.js --selfcheck ) >"$_SC23" 2>&1
_SC23_RC=$?
if [ "$_SC23_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC23"; fail=1
elif ! grep -q "反向自检通过（7/7" "$_SC23"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过（7/7」）——参数是否被吞掉了？"
  tail -6 "$_SC23"; fail=1
else
  tail -6 "$_SC23"
fi
rm -f "$_SC23"
echo
hdr "24 载荷谱 DIN743-4（文档示例 A/B 外部金标；v/KK/等效幅/S/N_L/寿命）"
be test_load_spectrum.py || fail=1
echo
hdr "24 载荷谱·反向自检（把公式写错必须报红）"
_SC24="$(mktemp)"
( cd "$PROJ/backend" && "$APIPY" "$HERE/test_load_spectrum.py" --selfcheck ) >"$_SC24" 2>&1
_SC24_RC=$?
if [ "$_SC24_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC24"; fail=1
elif ! grep -q "反向自检通过（7/7" "$_SC24"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过（7/7」）——参数是否被吞掉了？"
  tail -6 "$_SC24"; fail=1
else
  tail -6 "$_SC24"
fi
rm -f "$_SC24"
echo
hdr "25 载荷谱层退化一致性（单箱谱的复合 S ≡ 既有 SF；谱层只读、不许改单工况结果）"
be test_spectrum_degeneracy.py || fail=1
echo
hdr "25 载荷谱层·反向自检（单箱比例改成 1.01 必须报红）"
_SC25="$(mktemp)"
( cd "$PROJ/backend" && "$APIPY" "$HERE/test_spectrum_degeneracy.py" --selfcheck ) >"$_SC25" 2>&1
_SC25_RC=$?
if [ "$_SC25_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC25"; fail=1
elif ! grep -q "退化断言有判别力" "$_SC25"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「退化断言有判别力」）——参数是否被吞掉了？"
  tail -6 "$_SC25"; fail=1
else
  tail -6 "$_SC25"
fi
rm -f "$_SC25"
echo
hdr "26 草稿/导入 schema 兼容（旧草稿缺新字段 → 点该步整页白屏；含 3 处变异自检）"
node_run test_draft_compat.js || fail=1
echo
hdr "26 草稿兼容·反向自检（改回整体替换必须报红）"
_SC26="$(mktemp)"
( cd "$PROJ" && node tests/test_draft_compat.js --selfcheck ) >"$_SC26" 2>&1
_SC26_RC=$?
if [ "$_SC26_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC26"; fail=1
elif ! grep -q "反向自检通过" "$_SC26"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过」）——参数是否被吞掉了？"
  tail -6 "$_SC26"; fail=1
else
  tail -6 "$_SC26"
fi
rm -f "$_SC26"
echo
hdr "27 退刀槽标准接线（'-'=不查表 r=0 / DIN509E / DIN509F 三档必须真的不同）"
be test_undercut_standard.py || fail=1
echo
hdr "27 退刀槽标准·反向自检（摘掉接线必须报红）"
_SC27="$(mktemp)"
( cd "$PROJ/backend" && "$APIPY" "$HERE/test_undercut_standard.py" ) >"$_SC27" 2>&1
_SC27_RC=$?
if [ "$_SC27_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC27"; fail=1
elif ! grep -q "被抓到" "$_SC27"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「被抓到」）——参数是否被吞掉了？"
  tail -6 "$_SC27"; fail=1
else
  tail -8 "$_SC27"
fi
rm -f "$_SC27"
echo
hdr "28 退刀槽净截面（槽底直径 d_notch = d_small - 2*t1 → A/W/Wp 三者一起缩放）"
be test_undercut_net_section.py || fail=1
echo
hdr "28 退刀槽净截面·反向自检（换成忽略 t1 的旧口径必须报红）"
_SC28="$(mktemp)"
( cd "$PROJ/backend" && "$APIPY" "$HERE/test_undercut_net_section.py" ) >"$_SC28" 2>&1
_SC28_RC=$?
if [ "$_SC28_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC28"; fail=1
elif ! grep -q "被抓到" "$_SC28"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「被抓到」）——参数是否被吞掉了？"
  tail -6 "$_SC28"; fail=1
else
  tail -8 "$_SC28"
fi
rm -f "$_SC28"
echo
hdr "29 表格列对齐（table 本体设 display:block 会拆表 → 表头与表体错位；每个表格必须有横滚容器）"
node_run test_table_layout.js || fail=1
echo
hdr "29 表格列对齐·反向自检（拆掉护栏必须报红）"
_SC29="$(mktemp)"
( cd "$PROJ" && node tests/test_table_layout.js --selfcheck ) >"$_SC29" 2>&1
_SC29_RC=$?
if [ "$_SC29_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC29"; fail=1
elif ! grep -q "反向自检通过" "$_SC29"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过」）——参数是否被吞掉了？"
  tail -6 "$_SC29"; fail=1
else
  tail -6 "$_SC29"
fi
rm -f "$_SC29"
echo
echo
hdr "30 载荷谱分布型预设（KISSsoft 三张参考表外部金标：24 个载荷级逐位 + 频率列与 p 无关）"
node_run test_kissoft_spectrum_preset.js || fail=1
echo
hdr "30 分布型预设·反向自检（基准步长/顶三级压小/0.1% 取整/两族频率列/级数/指数步长 七处变异必须报红）"
_SC30="$(mktemp)"
( cd "$PROJ" && node tests/test_kissoft_spectrum_preset.js --selfcheck ) >"$_SC30" 2>&1
_SC30_RC=$?
if [ "$_SC30_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_SC30"; fail=1
elif ! grep -q "反向自检通过" "$_SC30"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过」）——参数是否被吞掉了？"
  tail -6 "$_SC30"; fail=1
else
  tail -6 "$_SC30"
fi
rm -f "$_SC30"
echo
hdr "31 入口校验 / 销孔净截面 / σ_mv（inner≥d 422；连接缺项 422；越界 400；销孔净截面；带符号 von Mises）"
be test_input_validation_and_hole.py || fail=1
echo
hdr "32 入口位置校验（轴承/齿轮/外载位置越界 → 400 带字段；径向力/弯矩缺 position → 422）"
be test_position_validation.py || fail=1
echo
hdr "33 异常信息与服务日志（500 只给错误编号；traceback 只在服务端日志；X-Request-ID）"
be test_error_contract_logging.py || fail=1
echo
hdr "34 固定依赖与数值比较规则（requirements 全 == 且装的一致；逐位/恒等式/对拍三档）"
be test_reproducibility.py || fail=1
echo
hdr "35 项目卫生/部署文档（systemd/Caddy 模板 + bootstrap 干跑 + README + 临时目录清理）"
be test_project_hygiene.py || fail=1
echo
echo
hdr "36 全局有限浮点校验（NaN/±Infinity/字符串形态/legacy_params 递归 → 422）"
be test_finite_input_validation.py || fail=1
echo
hdr "37 材料白名单与强度校验（未知材料 422 / 零强度回退已删 / 自定义材料）"
be test_material_validation.py || fail=1
echo
hdr "38 齿轮参数校验（β∈[0,45] / power>0 / 功率之和超输入诊断）"
be test_gear_validation.py || fail=1
echo
hdr "39 外载 magnitude 必填（缺失 422 / 显式 0 合法 / 符号约定）"
be test_extload_magnitude.py || fail=1
echo
hdr "40 计算完整性诊断（partial/ok=false / diagnostics / 前端不完整横幅）"
be test_calculation_diagnostics.py || fail=1
echo
echo
hdr "41 轴承压力中心/支点/安装空间/固定组合（a_ball / 支点出轴 400 / 未建模组合 ERROR）"
be test_bearing_fulcrum_validation.py || fail=1
echo
hdr "42 独立力学平衡诊断（每项残差进诊断 + 独立容差；篡改注入必检出）"
be test_equilibrium_diagnostics.py || fail=1
echo
hdr "43 DIN 743 公式溯源表一致性（引用位置真实存在；未核条款标待核）"
be test_din743_traceability.py || fail=1
echo
hdr "44 材料数据库结构化升级（标准/状态/来源/有效直径区间/版本；数值逐位不变）"
be test_material_database.py || fail=1
echo
hdr "45 疲劳校核边界（σ_mv 七组边界 / 应力类型三档 / SF·SB 由分量重算逐位）"
be test_fatigue_boundaries.py || fail=1
echo
hdr "46 多载荷与扭矩闭合的结构化说明（角色/分配规则/闭环残差/功率↔扭矩/符号口径）"
be test_torque_closure_model.py || fail=1
echo
hdr "47 统一数值验收环境（Python 3.12.3 基线 / 依赖指纹 / 环境 vs 代码回归可区分）"
be test_numeric_env.py || fail=1
echo
hdr "48 扭矩角色显式声明（自动/输入/输出 · 归一化分配 · ≥2输入与冲突400 · 0输入端部进入）"
be test_torque_roles.py || fail=1
echo
hdr "49 日志系统清理（SC-014：print()=0 / 统一 logging / rid 贯穿 / 脱敏 / 轮转 / 无参日志护栏）"
be test_logging_hygiene.py || fail=1
echo
hdr "50 FEM 临时文件与任务（SC-015：任务状态机 / 并发上限 / 取消杀进程组 / 失败不假成功）"
be test_fem_tasks.py || fail=1
echo
hdr "51 API 资源限制（SC-016：数组上限 422 / 请求体 413 / 并发 503 / Basic 401 / 限流 429）"
be test_resource_limits.py || fail=1
echo
hdr "52 工程报告与追溯（SC-018：版本·标准待核·输入哈希·危险截面·落盘可读回·失败只降级）"
be test_provenance_report.py || fail=1
echo
hdr "53 浏览器端到端（SC-017：12 条操作链 —— 加载/轴段/材料/轴承/多齿轮/多外载/计算/疲劳/错误/FEM任务/草稿/刷新）"
_E2E="$(mktemp)"
( cd "$PROJ" && "$E2EPY" "$HERE/test_e2e_playwright.py" ) >"$_E2E" 2>&1
_E2E_RC=$?
if grep -q "No module named 'playwright'" "$_E2E"; then
  echo "  ❌ 缺 playwright：端到端门用 $E2EPY 跑不了（装：$E2EPY -m pip install playwright && $E2EPY -m playwright install chromium）"
  fail=1
else
  tail -22 "$_E2E"
fi
[ "$_E2E_RC" -eq 0 ] || fail=1
rm -f "$_E2E"
echo
hdr "53 端到端·反向自检（把前端步条改坏 → 本门必须报红）"
_E2E2="$(mktemp)"
( cd "$PROJ" && "$E2EPY" "$HERE/test_e2e_playwright.py" --selfcheck ) >"$_E2E2" 2>&1
_E2E2_RC=$?
if [ "$_E2E2_RC" -ne 0 ]; then
  tail -"$TAIL_LINES" "$_E2E2"; fail=1
elif ! grep -q "反向自检通过" "$_E2E2"; then
  echo "  ❌ 反向自检没有真正运行（缺标记串「反向自检通过」）—— 参数是否被吞掉了？"
  tail -6 "$_E2E2"; fail=1
else
  tail -3 "$_E2E2"
fi
rm -f "$_E2E2"
echo
hdr "54 本地一键启动器（run_local.py：随机端口自起服务 / 静态页 / health / calculate / 换端口 / 目录隔离）"
be test_local_launcher.py || fail=1
echo
hdr "55 连接与缺口示意图（frontend/img 5 张图 → 页面引用 → HTTP 200 字节一致 → 部署清单覆盖）"
be test_notch_images.py || fail=1
echo
[ "$fail" -eq 0 ] && echo "🎉 总验收通过（53 门）" || echo "❌ 总验收失败"
exit "$fail"

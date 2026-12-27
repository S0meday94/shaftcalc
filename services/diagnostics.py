# services/diagnostics.py
"""计算完整性诊断（SC-005 / P0-05）

把"某个重要步骤失败了但只打一条 warning，最后照样 ok=true"的散点行为收敛成一个
统一契约：

  · 每条诊断 = {code, severity, stage, message[, field]}；
  · 等级：INFO（口径说明）/ WARNING（不降级但需注意）/ ERROR（结果不完整）/ FATAL（不可用）；
  · 阶段状态：每个计算阶段记录 ok / error / skipped；
  · 汇总状态：任一 FATAL → "failed"；任一 ERROR → "partial"；否则 "complete"。

`ok` 只在 complete 时为 True。partial 时 HTTP 仍是 200（核心结果还在），但响应带
`calculation_status="partial"` + diagnostics，前端必须显著标注"结果不完整"。

本模块不导入 PyQt5 / 计算器（纯数据容器），可被 services / backend 任意引用。
"""

SEVERITIES = ("INFO", "WARNING", "ERROR", "FATAL")


class CalculationDiagnostics:
    """一次计算的诊断收集器（每请求新建，不共享）。"""

    def __init__(self):
        self._items = []
        self._stages = {}

    # ---- 记录 ----------------------------------------------------------
    def stage(self, name: str, status: str) -> None:
        """记录阶段状态：ok / error / skipped / failed。"""
        self._stages[str(name)] = str(status)

    def add(self, code: str, severity: str, stage: str, message: str,
            field=None) -> dict:
        """追加一条诊断；ERROR/FATAL 同时把该阶段标成 error/failed。"""
        if severity not in SEVERITIES:
            raise ValueError(f"未知诊断等级: {severity!r}（允许 {SEVERITIES}）")
        item = {"code": str(code), "severity": severity,
                "stage": str(stage), "message": str(message)}
        if field:
            item["field"] = str(field)
        self._items.append(item)
        if severity == "FATAL":
            self._stages[str(stage)] = "failed"
        elif severity == "ERROR":
            self._stages[str(stage)] = "error"
        elif str(stage) not in self._stages:
            self._stages[str(stage)] = "ok"
        return item

    # ---- 查询 ----------------------------------------------------------
    @property
    def status(self) -> str:
        sevs = {i["severity"] for i in self._items}
        if "FATAL" in sevs:
            return "failed"
        if "ERROR" in sevs:
            return "partial"
        return "complete"

    @property
    def ok(self) -> bool:
        return self.status == "complete"

    def errors(self):
        return [i for i in self._items if i["severity"] in ("ERROR", "FATAL")]

    def stages(self) -> dict:
        return dict(self._stages)

    def as_list(self):
        return [dict(i) for i in self._items]

    def __len__(self):
        return len(self._items)

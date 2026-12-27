# models/__init__.py
"""载荷领域模型包（建议①：载荷对象列表重构）。"""
from models.load_model import (  # noqa: F401
    LoadType,
    Direction,
    BaseLoad,
    GearLoad,
    PointLoad,
    normalize_loads,
    get_gears,
    get_ext_loads,
)

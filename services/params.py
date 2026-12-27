# services/params.py
"""
参数字典校验与规范化

API 请求体规范化后调用；报错文案与判定保持一致。
"""


def validate_params(params):
    """校验必须满足的几何/几何关系；不通过则抛 ValueError。返回 params。"""
    if params['gear_z'] <= 0:
        raise ValueError("齿数必须为正整数")
    if params['gear_mn'] <= 0:
        raise ValueError("模数必须为正数")
    if params['DE_bearing_pos'] >= params['NDE_bearing_pos']:
        raise ValueError("DE轴承位置必须小于NDE轴承位置")
    if params["Ext_bending_pos"] >= params["DE_bearing_pos"]:
        raise ValueError("外部弯矩作用点位置必须小于DE轴承受力点位置")
    return params

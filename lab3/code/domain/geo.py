"""距离计算：用于 REQ-020 的配送范围校验。

学校周边的小范围场景用球面距离（haversine）足够，误差在米级，
比"直接比较经纬度差"正确得多——后者在高纬度会把范围算大。
"""

from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """两点球面距离（公里），保留三位小数。"""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return round(2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a)), 3)


def in_range(lat1: float, lng1: float, lat2: float, lng2: float, radius_km: float) -> bool:
    """是否在配送半径内。"""
    return distance_km(lat1, lng1, lat2, lng2) <= radius_km

"""Bounds for the local real-data Ryazan example (WGS84 lon/lat)."""

import math

RYAZAN_BBOX = (39.50, 54.50, 39.95, 54.75)
DEFAULT_BBOX = (39.640, 54.650, 39.653, 54.657)


def validate_bbox(bounds: tuple[float, float, float, float]) -> None:
    west, south, east, north = bounds
    if not all(math.isfinite(value) for value in bounds):
        raise ValueError("Bounds must be finite")
    w, s, e, n = RYAZAN_BBOX
    if not (w <= west < east <= e and s <= south < north <= n):
        raise ValueError("Use a rectangle inside the supported Ryazan download area")
    if east - west > 0.05 or north - south > 0.03:
        raise ValueError("Choose a neighbourhood, not the entire city")

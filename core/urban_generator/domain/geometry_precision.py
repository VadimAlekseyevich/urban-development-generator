"""Numerical boundary checks shared by planning lots and building placement."""

from shapely.geometry.base import BaseGeometry

BOUNDARY_POSITION_TOLERANCE_M = 1e-6


def line_on_boundary(
    line: BaseGeometry,
    boundary: BaseGeometry,
    *,
    length_tolerance_m: float = BOUNDARY_POSITION_TOLERANCE_M,
) -> bool:
    """Accept only negligible unmatched length or whole-line metric proximity.

    Overlay can create rounded vertices on diagonal edges. Exact difference
    alone then reports an entire mathematically coincident line as unmatched.
    The fallback checks the whole line, never just endpoints. It does not
    move geometries or create new frontage.
    """
    if line.difference(boundary).length <= length_tolerance_m:
        return True
    return bool(boundary.buffer(BOUNDARY_POSITION_TOLERANCE_M).covers(line))

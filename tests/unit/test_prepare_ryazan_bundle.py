from contextlib import contextmanager
from pathlib import Path

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from scripts.prepare_ryazan_bundle import DEFAULT_BBOX, crop_dem, download, validate_bbox


def test_demo_bounds_are_neighbourhood_scale() -> None:
    validate_bbox(DEFAULT_BBOX)
    with pytest.raises(ValueError, match="neighbourhood"):
        validate_bbox((39.51, 54.51, 39.90, 54.70))


def test_dem_crop_preserves_crs_and_actual_elevations(tmp_path: Path) -> None:
    source = tmp_path / "source.tif"
    dest = tmp_path / "crop.tif"
    values = np.arange(10000, dtype=np.float32).reshape(100, 100)
    with rasterio.open(
        source, "w", driver="GTiff", width=100, height=100, count=1,
        dtype="float32", crs="EPSG:4326",
        transform=from_origin(39.60, 54.70, 0.001, 0.001),
    ) as raster:
        raster.write(values, 1)
    crop_dem(source, dest, DEFAULT_BBOX)
    with rasterio.open(dest) as cropped:
        assert cropped.crs.to_epsg() == 4326
        assert cropped.width < 100 and cropped.height < 100
        assert cropped.bounds.left <= DEFAULT_BBOX[0]
        assert cropped.bounds.right >= DEFAULT_BBOX[2]
        row, col = rasterio.transform.rowcol(
            from_origin(39.60, 54.70, 0.001, 0.001),
            *cropped.xy(0, 0),
        )
        assert cropped.read(1)[0, 0] == values[row, col]


@pytest.mark.parametrize("declared_size", [4, 8])
def test_download_only_publishes_complete_file(monkeypatch, tmp_path: Path, declared_size: int):
    @contextmanager
    def stream(*args, **kwargs):
        yield httpx.Response(
            200, request=httpx.Request("GET", "https://example.test/file"),
            headers={"content-length": str(declared_size)}, content=b"data",
        )

    monkeypatch.setattr(httpx, "stream", stream)
    path = tmp_path / "input.pbf"
    if declared_size == 4:
        download("https://example.test/file", path)
        assert path.read_bytes() == b"data"
    else:
        with pytest.raises(ValueError, match="incomplete"):
            download("https://example.test/file", path)
        assert not path.exists()
    assert not path.with_suffix(".pbf.part").exists()

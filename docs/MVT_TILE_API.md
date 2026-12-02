# Historical MVT transport

The experimental coursework branch retires the unused MVT endpoint and
MapLibre tile mounting path. The current UI uses bounded GeoJSON and image
previews; no generation algorithm or database migration was removed.

[Previous MVT contract and implementation](https://github.com/VadimAlekseyevich/urban-development-generator/blob/08c9ee0729474847a39e1e626500289d885732fd/docs/MVT_TILE_API.md).
Database publication protection in migration 0023 remains active, with dedicated
integration tests in `tests/integration/test_published_input_guards.py`.

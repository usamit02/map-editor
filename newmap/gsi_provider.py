import math
import tempfile
import urllib.request
from io import BytesIO
from pathlib import Path

from PIL import Image


TILE_SIZE = 256
MAX_MOSAIC_TILES = 16384
WEB_MERCATOR_HALF_WORLD = 20037508.342789244
WEB_MERCATOR_WORLD = WEB_MERCATOR_HALF_WORLD * 2
GSI_TILE_URLS = {
    "std": "https://cyberjapandata.gsi.go.jp/xyz/std/{z}/{x}/{y}.png",
    "relief": "https://cyberjapandata.gsi.go.jp/xyz/relief/{z}/{x}/{y}.png",
}


def lonlat_to_mercator(longitude, latitude):
    latitude = max(min(latitude, 85.0511287798066), -85.0511287798066)
    x = math.radians(longitude) * WEB_MERCATOR_HALF_WORLD / math.pi
    y = math.log(
        math.tan(math.pi / 4 + math.radians(latitude) / 2)
    ) * WEB_MERCATOR_HALF_WORLD / math.pi
    return x, y


def mercator_to_lonlat(x, y):
    longitude = x / WEB_MERCATOR_HALF_WORLD * 180
    latitude = math.degrees(
        2 * math.atan(math.exp(y / WEB_MERCATOR_HALF_WORLD * math.pi))
        - math.pi / 2
    )
    return longitude, latitude


def tile_resolution(zoom):
    return WEB_MERCATOR_WORLD / (TILE_SIZE * (2 ** zoom))


def fetch_tile(layer, zoom, x, y, cache_dir):
    if layer not in GSI_TILE_URLS:
        raise ValueError(f"未対応の地理院タイルです: {layer}")
    if not 0 <= zoom <= 18:
        raise ValueError(f"ズームレベルが範囲外です: {zoom}")

    tile_count = 2 ** zoom
    if not 0 <= y < tile_count:
        raise ValueError(f"タイルのY座標が範囲外です: {y}")
    x %= tile_count

    tile_path = Path(cache_dir) / layer / str(zoom) / str(x) / f"{y}.png"
    if tile_path.exists():
        return tile_path

    tile_path.parent.mkdir(parents=True, exist_ok=True)
    url = GSI_TILE_URLS[layer].format(z=zoom, x=x, y=y)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "hexmap/1.0 (GSI tile client)"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read()

    with Image.open(BytesIO(data)) as downloaded_tile:
        downloaded_tile.verify()

    with tempfile.NamedTemporaryFile(
        dir=tile_path.parent,
        prefix=f"{tile_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary_file:
        temporary_path = Path(temporary_file.name)
        temporary_file.write(data)
    temporary_path.replace(tile_path)
    return tile_path


def mosaic_tile_range(bounds, zoom):
    min_x, min_y, max_x, max_y = bounds
    scale = TILE_SIZE * (2 ** zoom) / WEB_MERCATOR_WORLD
    left = (min_x + WEB_MERCATOR_HALF_WORLD) * scale
    right = (max_x + WEB_MERCATOR_HALF_WORLD) * scale
    top = (WEB_MERCATOR_HALF_WORLD - max_y) * scale
    bottom = (WEB_MERCATOR_HALF_WORLD - min_y) * scale
    tile_count = 2 ** zoom

    first_x = max(0, min(tile_count - 1, math.floor(left / TILE_SIZE)))
    last_x = max(
        0,
        min(tile_count - 1, math.floor(max(left, right - 1e-8) / TILE_SIZE)),
    )
    first_y = max(0, min(tile_count - 1, math.floor(top / TILE_SIZE)))
    last_y = max(
        0,
        min(tile_count - 1, math.floor(max(top, bottom - 1e-8) / TILE_SIZE)),
    )
    return first_x, first_y, last_x, last_y


def _validate_mosaic_tile_count(tile_total):
    if tile_total > MAX_MOSAIC_TILES:
        raise ValueError(
            f"地図範囲が広すぎます（{tile_total}タイル）。"
            f"上限{MAX_MOSAIC_TILES}タイル以下になるよう範囲を狭めてください。"
        )


def download_mosaic(layer, bounds, zoom, output_file, cache_dir):
    first_x, first_y, last_x, last_y = mosaic_tile_range(bounds, zoom)
    columns = last_x - first_x + 1
    rows = last_y - first_y + 1
    tile_total = columns * rows
    _validate_mosaic_tile_count(tile_total)

    mosaic = Image.new("RGBA", (columns * TILE_SIZE, rows * TILE_SIZE))
    for tile_y in range(first_y, last_y + 1):
        for tile_x in range(first_x, last_x + 1):
            tile_path = fetch_tile(
                layer, zoom, tile_x, tile_y, cache_dir
            )
            with Image.open(tile_path) as tile:
                mosaic.paste(
                    tile.convert("RGBA"),
                    (
                        (tile_x - first_x) * TILE_SIZE,
                        (tile_y - first_y) * TILE_SIZE,
                    ),
                )

    output_file = Path(output_file)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    mosaic.save(output_file)

    pixel_size = tile_resolution(zoom)
    upper_left_x = (
        -WEB_MERCATOR_HALF_WORLD + first_x * TILE_SIZE * pixel_size
    )
    upper_left_y = (
        WEB_MERCATOR_HALF_WORLD - first_y * TILE_SIZE * pixel_size
    )
    world_file = output_file.with_suffix(".pgw")
    world_file.write_text(
        "\n".join(
            str(value)
            for value in (
                pixel_size,
                0,
                0,
                -pixel_size,
                upper_left_x + pixel_size / 2,
                upper_left_y - pixel_size / 2,
            )
        )
        + "\n",
        encoding="ascii",
    )
    return output_file, world_file

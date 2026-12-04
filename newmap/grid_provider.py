import math

import geopandas as gpd
from shapely.geometry import Polygon, box


MAX_HEXES_PER_AXIS = 128
MAX_HEXES = MAX_HEXES_PER_AXIS ** 2


def grid_dimensions(hexes):
    rows_per_column = hexes.groupby("col_index")["row_index"].nunique()
    return int(rows_per_column.max()), int(hexes["col_index"].nunique())


def validate_grid_dimensions(hexes):
    vertical, horizontal = grid_dimensions(hexes)
    if vertical > MAX_HEXES_PER_AXIS or horizontal > MAX_HEXES_PER_AXIS:
        raise ValueError(
            f"縦 {vertical}、横 {horizontal} ヘックスです。"
            f"各方向の上限{MAX_HEXES_PER_AXIS}を超えています。"
        )


def estimate_grid_dimensions(bounds, hex_diameter_km):
    min_x, min_y, max_x, max_y = bounds
    diameter = hex_diameter_km * 1000
    radius = diameter / 2
    vertical_step = math.sqrt(3) * radius
    horizontal_step = 1.5 * radius

    first_col = math.floor((min_x - radius) / horizontal_step)
    last_col = math.ceil((max_x + radius) / horizontal_step)
    columns = last_col - first_col + 1

    vertical_counts = []
    for parity in (0, 1):
        offset = parity * vertical_step / 2
        first_row = math.floor(
            (min_y - vertical_step / 2 - offset) / vertical_step
        )
        last_row = math.ceil(
            (max_y + vertical_step / 2 - offset) / vertical_step
        )
        vertical_counts.append(last_row - first_row + 1)

    return max(vertical_counts), columns


def create_hex_grid(bounds, hex_diameter_km, max_hexes=MAX_HEXES):
    min_x, min_y, max_x, max_y = bounds
    if min_x >= max_x or min_y >= max_y:
        raise ValueError("地図上で範囲をドラッグ選択してください。")
    if not math.isfinite(hex_diameter_km) or hex_diameter_km <= 0:
        raise ValueError("ヘックス直径は0より大きい数値で指定してください。")

    radius = hex_diameter_km * 1000 / 2
    vertical_step = math.sqrt(3) * radius
    horizontal_step = 1.5 * radius
    selected_area = box(min_x, min_y, max_x, max_y)

    first_col = math.floor((min_x - radius) / horizontal_step)
    last_col = math.ceil((max_x + radius) / horizontal_step)
    first_row = math.floor((min_y - vertical_step) / vertical_step)
    last_row = math.ceil((max_y + vertical_step) / vertical_step)
    estimated_cells = (
        (last_col - first_col + 1)
        * (last_row - first_row + 1)
    )
    if estimated_cells > max(max_hexes * 2, 10000):
        raise ValueError(
            f"選択範囲が広すぎます。ヘックス数が上限{max_hexes}個以下に"
            "なるよう範囲を狭めるか、ヘックス直径を大きくしてください。"
        )

    cell_specs = []
    for col_index in range(first_col, last_col + 1):
        center_x = col_index * horizontal_step
        vertical_offset = (col_index % 2) * vertical_step / 2
        for base_row in range(first_row, last_row + 1):
            center_y = base_row * vertical_step + vertical_offset
            polygon = Polygon(
                [
                    (
                        center_x + radius * math.cos(angle * math.pi / 3),
                        center_y + radius * math.sin(angle * math.pi / 3),
                    )
                    for angle in range(6)
                ]
            )
            if polygon.intersects(selected_area):
                cell_specs.append(
                    (center_y, col_index, base_row, polygon)
                )

    if len(cell_specs) > max_hexes:
        raise ValueError(
            f"選択範囲には約{len(cell_specs)}個のヘックスが含まれます。"
            f"上限{max_hexes}個以下になるよう範囲を狭めるか、"
            "ヘックス直径を大きくしてください。"
        )
    if not cell_specs:
        raise ValueError("選択範囲にヘックスがありません。")

    cell_specs.sort(key=lambda item: (item[1], -item[0]))
    column_indexes = {
        column: index
        for index, column in enumerate(
            sorted({item[1] for item in cell_specs})
        )
    }
    rows = []
    current_column = None
    for hex_id, (_center_y, column, _base_row, geometry) in enumerate(
        cell_specs, start=1
    ):
        if column != current_column:
            current_column = column
            row_index = 0
        else:
            row_index += 1
        left, bottom, right, top = geometry.bounds
        rows.append(
            {
                "id": hex_id,
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "row_index": row_index,
                "col_index": column_indexes[column],
                "geometry": geometry,
            }
        )
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:3857")

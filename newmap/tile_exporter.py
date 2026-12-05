import os

import geopandas as gpd
from PIL import Image
from PIL import ImageDraw
from progress import (
    start_task,
    update_progress,
    end_task,
    check_cancel
)

def export_hex_tiles(
        png_file,
        pgw_file,
        gpkg_file,
        output_dir,
        cancel_event=None,
        on_frac=None):

    print("PNG読込中...")
    img = Image.open(png_file).convert("RGBA")

    print("PGW読込中...")

    with open(
            pgw_file,
            "r",
            encoding="utf-8") as f:

        lines = [
            float(x.strip())
            for x in f.readlines()
        ]

    pixel_size_x = lines[0]
    pixel_size_y = lines[3]

    upper_left_x = lines[4]
    upper_left_y = lines[5]

    width, height = img.size

    map_minx = upper_left_x - pixel_size_x / 2
    map_maxy = upper_left_y - pixel_size_y / 2

    map_maxx = (
        map_minx
        + width * pixel_size_x
    )

    map_miny = (
        map_maxy
        + height * pixel_size_y
    )

    print("GPKG読込中...")
    hexes = gpd.read_file(gpkg_file)

    total = len(hexes)

    print(
        f"{total}ヘックスを画像化します"
    )

    os.makedirs(
        output_dir,
        exist_ok=True
    )

    def world_to_pixel(x, y):

        px = (
            (x - map_minx)
            / (map_maxx - map_minx)
            * width
        )

        py = (
            (map_maxy - y)
            / (map_maxy - map_miny)
            * height
        )

        return px, py

    start_task("ヘックス画像生成", total)

    done = 0

    for index, row in hexes.iterrows():
        update_progress(
            index,
            total
        )

        check_cancel(cancel_event)

        done += 1

        if on_frac is not None and done % 50 == 0:

            on_frac(done / total)

        geom = row.geometry

        if geom.geom_type != "Polygon":
            continue

        coords = [

            world_to_pixel(x, y)

            for x, y
            in geom.exterior.coords
        ]

        minx, miny, maxx, maxy = geom.bounds

        p1 = world_to_pixel(
            minx,
            maxy
        )

        p2 = world_to_pixel(
            maxx,
            miny
        )

        left = int(min(p1[0], p2[0]))
        right = int(max(p1[0], p2[0]))

        top = int(min(p1[1], p2[1]))
        bottom = int(max(p1[1], p2[1]))

        # 先にヘックスの外接範囲だけを切り出してから、
        # その小さい範囲の中だけでマスクを作る
        # (元画像全体のマスクとコピーを作らないので速い。
        #  出来上がるタイル画像は従来と同じ)
        region = img.crop(
            (
                left,
                top,
                right,
                bottom
            )
        )

        mask = Image.new(
            "L",
            region.size,
            0
        )

        draw = ImageDraw.Draw(mask)

        draw.polygon(
            [
                (x - left, y - top)
                for x, y in coords
            ],
            fill=255
        )

        tile = Image.new(
            "RGBA",
            region.size,
            (0, 0, 0, 0)
        )

        tile.paste(
            region,
            mask=mask
        )

        if "hex_id" in row:
            hex_id = int(
                row["hex_id"]
            )
        else:
            hex_id = index + 1

        outfile = os.path.join(
            output_dir,
            f"hex_{hex_id:04d}.png"
        )

        tile.save(outfile)

    end_task(
    "ヘックス画像生成"
    )
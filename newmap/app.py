import json
import math
import queue
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import (
    BOTH,
    LEFT,
    RIGHT,
    X,
    Button,
    Canvas,
    Entry,
    Frame,
    Label,
    Menu,
    Menubutton,
    StringVar,
    Tk,
    Toplevel,
    filedialog,
    messagebox,
)
from tkinter import ttk

import geopandas as gpd
from PIL import Image, ImageTk
from shapely.geometry import box

from gsi_provider import (
    WEB_MERCATOR_WORLD,
    download_mosaic,
    fetch_tile,
    lonlat_to_mercator,
    mercator_to_lonlat,
    tile_resolution,
)
from grid_provider import (
    MAX_HEXES,
    MAX_HEXES_PER_AXIS,
    create_hex_grid,
    estimate_grid_dimensions,
    grid_dimensions,
    validate_grid_dimensions,
)
from osm_provider import (
    build_river_paths,
    build_road_paths,
    calc_river_score,
    calc_road_score,
    estimate_hex_diameter_km,
    get_profile,
    load_osm_features,
)
from progress import (
    GenerationCancelled,
    check_cancel,
    end_task,
    start_task,
    update_progress,
)
from terrain_provider import (
    apply_marsh_rules,
    apply_mountain_rules,
    classify_hex_image,
)
from tile_exporter import export_hex_tiles


if getattr(sys, "frozen", False):
    # exe 化時: コードは exe 内にあるため、生成データやキャッシュの
    # 置き場は exe の隣の newmap フォルダとする
    ROOT_DIR = Path(sys.executable).resolve().parent / "newmap"
else:
    ROOT_DIR = Path(__file__).resolve().parent
GSI_CACHE_DIR = ROOT_DIR / "cache" / "gsi"
MAP_WIDTH = 900
MAP_HEIGHT = 620
INITIAL_ZOOM = 5
MAP_LAYER_NAMES = {
    "std": "標準地図",
    "relief": "色別標高図",
}
MAP_LAYER_ZOOM_LIMITS = {
    "std": (3, 18),
    "relief": (5, 15),
}


def _imagery_zoom(hex_diameter_km):
    desired_resolution = hex_diameter_km * 1000 / 120
    zoom = round(
        math.log2(WEB_MERCATOR_WORLD / (256 * desired_resolution))
    )
    return max(5, min(15, zoom))


def _zoom_limits_for_layer(layer):
    try:
        return MAP_LAYER_ZOOM_LIMITS[layer]
    except KeyError as exc:
        raise ValueError(f"未対応の地図レイヤーです: {layer}") from exc


def _diameter_for_axis_count(bounds, axis, count):
    min_x, min_y, max_x, max_y = bounds
    if axis == "horizontal":
        width = max_x - min_x
        denominator = 0.75 * (count - 4 / 3)
        guess = width / denominator if denominator > 0 else width * 2
    elif axis == "vertical":
        height = max_y - min_y
        denominator = (math.sqrt(3) / 2) * max(count - 1, 1)
        guess = height / denominator
    else:
        raise ValueError(f"未対応のヘックス方向です: {axis}")
    if count < 1:
        raise ValueError("ヘックス数は1以上で指定してください。")

    def axis_count(diameter_km):
        try:
            grid = create_hex_grid(
                bounds,
                diameter_km,
                max_hexes=MAX_HEXES,
            )
            dimensions = grid_dimensions(grid)
        except ValueError:
            dimensions = estimate_grid_dimensions(bounds, diameter_km)
        return dimensions[0 if axis == "vertical" else 1]

    lower = max(guess / 16, 1e-6)
    upper = guess * 16
    best_diameter = guess
    best_difference = abs(axis_count(guess / 1000) - count)

    for _ in range(20):
        candidate = (lower + upper) / 2
        current_count = axis_count(candidate / 1000)
        difference = abs(current_count - count)
        if difference < best_difference:
            best_diameter = candidate
            best_difference = difference
        if current_count == count:
            return candidate / 1000
        if current_count > count:
            lower = candidate
        else:
            upper = candidate

    return best_diameter / 1000


def generate_hex_json(bounds, hex_diameter_km, output_file, progress,
                      cancel_event=None):
    output_file = Path(output_file)
    output_dir = output_file.parent / output_file.stem
    hex_tile_dir = output_dir / "hex_files"
    sub_tile_dir = output_dir / "hex_files_sub"
    cache_dir = ROOT_DIR / "cache" / output_file.stem
    output_dir.mkdir(parents=True, exist_ok=True)

    def stage(message):
        # 段階の切り替わりでキャンセルを確認してから進捗を通知する
        check_cancel(cancel_event)
        progress(message)

    def frac(value):
        # 段階内の細かい進捗 (0.0-1.0) を内部形式で通知する
        progress(f"__frac__{value:.4f}")

    stage("六角形グリッドを作成中...")
    hexes = create_hex_grid(
        bounds,
        hex_diameter_km,
        max_hexes=MAX_HEXES,
    )
    validate_grid_dimensions(hexes)
    total_hexes = len(hexes)
    relief_zoom = _imagery_zoom(hex_diameter_km)
    imagery_bounds = tuple(hexes.total_bounds)

    with tempfile.TemporaryDirectory(
        prefix="hexmap_",
        dir=output_file.parent,
    ) as temporary_dir:
        work_dir = Path(temporary_dir)
        grid_file = work_dir / "grid.gpkg"
        hexes.to_file(grid_file, driver="GPKG")

        stage(f"地理院の標高タイルを取得中 (ズーム {relief_zoom})...")
        relief_image, relief_world_file = download_mosaic(
            "relief",
            imagery_bounds,
            relief_zoom,
            work_dir / "relief.png",
            GSI_CACHE_DIR,
        )
        stage("地理院の標準地図タイルを取得中...")
        standard_image, standard_world_file = download_mosaic(
            "std",
            imagery_bounds,
            relief_zoom,
            work_dir / "standard.png",
            GSI_CACHE_DIR,
        )

        stage("六角形ごとの地図画像を準備中...")
        export_hex_tiles(
            str(relief_image),
            str(relief_world_file),
            str(grid_file),
            str(hex_tile_dir),
            cancel_event=cancel_event,
            on_frac=lambda f: frac(0.18 + 0.11 * f),
        )
        export_hex_tiles(
            str(standard_image),
            str(standard_world_file),
            str(grid_file),
            str(sub_tile_dir),
            cancel_event=cancel_event,
            on_frac=lambda f: frac(0.29 + 0.11 * f),
        )

        hexes = gpd.read_file(grid_file).sort_values(
            ["col_index", "row_index"]
        )
        stage("OSMから道路・河川データを取得中...")
        roads, rivers = load_osm_features(
            hexes,
            cache_dir=str(cache_dir),
            cancel_event=cancel_event,
        )

        stage("道路・河川の経路を作成中...")
        road_paths = build_road_paths(roads, hexes)
        river_paths = build_river_paths(rivers, hexes)
        hex_diameter_km = estimate_hex_diameter_km(hexes)

        stage(f"{total_hexes}個のヘックスを解析中...")
        start_task("ヘックス解析", total_hexes)
        results = []
        image_files = {}

        done_count = 0
        for idx, row in hexes.iterrows():
            update_progress(idx, total_hexes)
            done_count += 1
            if done_count % 20 == 0:
                check_cancel(cancel_event)
            if done_count % 100 == 0:
                frac(0.70 + 0.25 * done_count / total_hexes)
            hex_id = int(row["id"])
            image_file = hex_tile_dir / f"hex_{hex_id:04d}.png"
            sub_image_file = sub_tile_dir / f"hex_{hex_id:04d}.png"
            image_files[hex_id] = str(image_file)
            road_score = calc_road_score(row.geometry, roads)
            river_score = calc_river_score(row.geometry, rivers)
            terrain = classify_hex_image(
                str(image_file),
                road_score,
                river_score,
                hex_diameter_km=hex_diameter_km,
                sub_image_file=str(sub_image_file),
            )
            results.append(
                {
                    "id": hex_id,
                    "row": int(row["row_index"]),
                    "col": int(row["col_index"]),
                    "center_x": round(
                        (row["left"] + row["right"]) / 2,
                        3,
                    ),
                    "center_y": round(
                        (row["top"] + row["bottom"]) / 2,
                        3,
                    ),
                    "terrain": terrain,
                    "road_score": road_score,
                    "river_score": river_score,
                }
            )
        end_task("ヘックス解析")

        stage("地形の後処理中...")
        apply_mountain_rules(results, hexes, image_files)
        apply_marsh_rules(results, hexes)
        profile = get_profile(hexes)
        output = {
            "settings": {
                "hex_diameter_km": estimate_hex_diameter_km(hexes),
                "road_min_hex_count": profile.road_min_hex_count,
                "river_min_hex_count": profile.river_min_hex_count,
            },
            "hexes": results,
            "roads": road_paths,
            "rivers": river_paths,
        }

    stage("hex.jsonを保存中...")
    (output_dir / "attribution.txt").write_text(
        "標準地図・色別標高図: 国土地理院 "
        "https://maps.gsi.go.jp/development/ichiran.html\n"
        "海域部は海上保安庁海洋情報部の資料を使用\n"
        "道路・河川: © OpenStreetMap contributors "
        "https://www.openstreetmap.org/copyright\n",
        encoding="utf-8",
    )
    output_file.write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return output_file


# 生成の各段階が始まる時点の大まかな進捗率 (%)。進捗バー表示用
_STAGE_PCT = [
    ("六角形グリッドを作成中", 0),
    ("標高タイルを取得中", 2),
    ("標準地図タイルを取得中", 10),
    ("地図画像を準備中", 18),
    ("OSMから道路・河川データを取得中", 40),
    ("経路を作成中", 65),
    ("個のヘックスを解析中", 70),
    ("地形の後処理中", 95),
    ("hex.jsonを保存中", 98),
]


class HexMapApp:
    def __init__(self, root, handoff=False):
        # handoff=True: 編集アプリ (map-editor) から起動された連携モード。
        # 「マップを生成」ボタンで生成し、データを編集アプリへ渡して閉じる
        self.handoff = handoff
        self.root = root
        self.root.title("地理院タイル Hexmap")
        self.root.geometry("1040x820")
        self.center_x, self.center_y = lonlat_to_mercator(138.25, 36.2)
        self.zoom = INITIAL_ZOOM
        self.map_layer = StringVar(value="std")
        self.selection = None
        self.drag_start = None
        self.drag_mode = None
        self.images = []
        self.tile_jobs = {}
        self.map_generation = 0
        self.events = queue.Queue()
        self._cancel_event = None
        self._progress_win = None
        self._last_pct = 0.0
        self.executor = ThreadPoolExecutor(max_workers=6)
        self.busy = False

        self.latitude = StringVar(value="36.2000")
        self.longitude = StringVar(value="138.2500")
        self.diameter = StringVar(value="5.77")
        self.vertical_count = StringVar(value="")
        self.horizontal_count = StringVar(value="")
        self.status = StringVar(
            value="地図をドラッグして範囲を選択してください。"
        )
        self._displayed_counts = {"vertical": "", "horizontal": ""}
        self._preview_valid = False

        controls = Frame(root, padx=8, pady=8)
        controls.pack(fill=X)
        map_button = Menubutton(controls, text="地図", relief="raised")
        map_menu = Menu(map_button, tearoff=False)
        for layer, label in MAP_LAYER_NAMES.items():
            map_menu.add_radiobutton(
                label=label,
                variable=self.map_layer,
                value=layer,
                command=lambda selected_layer=layer: self.select_map_layer(
                    selected_layer
                ),
            )
        map_button.configure(menu=map_menu)
        map_button.pack(side=LEFT, padx=(0, 8))

        Label(controls, text="中心 緯度").pack(side=LEFT)
        Entry(controls, textvariable=self.latitude, width=11).pack(
            side=LEFT, padx=(4, 10)
        )
        Label(controls, text="経度").pack(side=LEFT)
        Entry(controls, textvariable=self.longitude, width=11).pack(
            side=LEFT, padx=(4, 6)
        )
        Button(controls, text="移動", command=self.go_to_coordinates).pack(
            side=LEFT, padx=(0, 12)
        )
        Button(controls, text="－", width=3, command=lambda: self.zoom_by(-1)).pack(
            side=LEFT
        )
        Button(controls, text="＋", width=3, command=lambda: self.zoom_by(1)).pack(
            side=LEFT, padx=(4, 12)
        )
        Label(controls, text="ヘックス直径 (km)").pack(side=LEFT)
        self.diameter_entry = Entry(
            controls,
            textvariable=self.diameter,
            width=8,
        )
        self.diameter_entry.pack(
            side=LEFT, padx=5
        )
        self.diameter_entry.bind(
            "<Return>",
            lambda _event: self.update_preview_from_diameter(),
        )
        self.diameter_entry.bind(
            "<FocusOut>",
            lambda _event: self.update_preview_from_diameter(),
        )
        Label(controls, text="縦").pack(side=LEFT)
        self.vertical_entry = Entry(
            controls,
            textvariable=self.vertical_count,
            width=5,
        )
        self.vertical_entry.pack(side=LEFT, padx=(3, 6))
        Label(controls, text="横").pack(side=LEFT)
        self.horizontal_entry = Entry(
            controls,
            textvariable=self.horizontal_count,
            width=5,
        )
        self.horizontal_entry.pack(side=LEFT, padx=(3, 6))
        self._count_entry_background = self.vertical_entry.cget("background")
        self._horizontal_entry_background = self.horizontal_entry.cget(
            "background"
        )
        self.vertical_entry.bind(
            "<Return>",
            lambda _event: self.update_diameter_from_count("vertical"),
        )
        self.vertical_entry.bind(
            "<FocusOut>",
            lambda _event: self.update_diameter_from_count("vertical"),
        )
        self.horizontal_entry.bind(
            "<Return>",
            lambda _event: self.update_diameter_from_count("horizontal"),
        )
        self.horizontal_entry.bind(
            "<FocusOut>",
            lambda _event: self.update_diameter_from_count("horizontal"),
        )
        self.generate_button = Button(
            controls,
            text="マップを生成" if self.handoff else "hex.jsonを生成",
            command=self.start_generation,
            state="disabled",
        )
        self.generate_button.pack(side=RIGHT)
        self.show_hexes = False
        self.preview_hexes = None
        self.hex_display_button = Button(
            controls,
            text="ヘックスを表示",
            command=self.toggle_hex_display,
            state="disabled",
        )
        self.hex_display_button.pack(side=RIGHT, padx=(0, 6))

        self.canvas = Canvas(
            root,
            width=MAP_WIDTH,
            height=MAP_HEIGHT,
            background="#e8e8e8",
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill=BOTH, expand=True, padx=8)
        self.canvas.bind("<Configure>", lambda _event: self.render_map())
        self.canvas.bind("<ButtonPress-1>", self.start_selection)
        self.canvas.bind("<B1-Motion>", self.update_selection)
        self.canvas.bind("<ButtonRelease-1>", self.finish_selection)
        self.canvas.bind("<ButtonPress-3>", self.start_pan)
        self.canvas.bind("<B3-Motion>", self.update_pan)
        self.canvas.bind("<MouseWheel>", self.on_mousewheel)
        self.canvas.bind("<Button-4>", lambda event: self.zoom_by(1, event.x, event.y))
        self.canvas.bind("<Button-5>", lambda event: self.zoom_by(-1, event.x, event.y))

        self.status_label = Label(
            root,
            textvariable=self.status,
            anchor="w",
            padx=8,
        )
        self.status_label.pack(fill=X, pady=(4, 0))
        Label(
            root,
            text=(
                "標準地図・色別標高図：国土地理院 "
                "(https://maps.gsi.go.jp/development/ichiran.html)  "
                "海域部は海上保安庁海洋情報部の資料を使用  "
                "道路・河川：© OpenStreetMap contributors"
            ),
            anchor="w",
            padx=8,
            fg="#555555",
            wraplength=1000,
        ).pack(fill=X, pady=(2, 8))

        self.root.after(100, self.process_events)
        self.render_map()

    def _canvas_size(self):
        return max(self.canvas.winfo_width(), 1), max(
            self.canvas.winfo_height(), 1
        )

    def _screen_to_world(self, x, y):
        width, height = self._canvas_size()
        resolution = tile_resolution(self.zoom)
        return (
            self.center_x + (x - width / 2) * resolution,
            self.center_y - (y - height / 2) * resolution,
        )

    def render_map(self):
        width, height = self._canvas_size()
        self.map_generation += 1
        generation = self.map_generation
        self.images = []
        self.canvas.delete("all")
        self.canvas.create_rectangle(
            0, 0, width, height, fill="#e8e8e8", outline=""
        )

        center_pixel_x = (
            (self.center_x + 20037508.342789244)
            / WEB_MERCATOR_WORLD
            * 256
            * (2 ** self.zoom)
        )
        center_pixel_y = (
            (20037508.342789244 - self.center_y)
            / WEB_MERCATOR_WORLD
            * 256
            * (2 ** self.zoom)
        )
        left = center_pixel_x - width / 2
        top = center_pixel_y - height / 2
        first_tile_x = math.floor(left / 256)
        last_tile_x = math.floor((left + width - 1) / 256)
        first_tile_y = max(0, math.floor(top / 256))
        last_tile_y = min(
            2 ** self.zoom - 1,
            math.floor((top + height - 1) / 256),
        )

        for tile_y in range(first_tile_y, last_tile_y + 1):
            for tile_x in range(first_tile_x, last_tile_x + 1):
                wrapped_x = tile_x % (2 ** self.zoom)
                layer = self.map_layer.get()
                key = (layer, self.zoom, wrapped_x, tile_y)
                position = (tile_x * 256 - left, tile_y * 256 - top)
                future = self.tile_jobs.get(key)
                if future is not None:
                    future.add_done_callback(
                        lambda result, key=key, pos=position, gen=generation:
                        self.events.put(("tile", gen, key, pos, result))
                    )
                    continue
                future = self.executor.submit(
                    fetch_tile,
                    layer,
                    self.zoom,
                    wrapped_x,
                    tile_y,
                    GSI_CACHE_DIR,
                )
                self.tile_jobs[key] = future
                future.add_done_callback(
                    lambda result, key=key, pos=position, gen=generation:
                    self.events.put(("tile", gen, key, pos, result))
                )

        self._draw_hex_preview()
        self._draw_selection()
        self._draw_map_label()

    def _draw_map_label(self):
        self.canvas.delete("map_label")
        _, height = self._canvas_size()
        self.canvas.create_text(
            8,
            height - 8,
            text=(
                f"地理院 {MAP_LAYER_NAMES[self.map_layer.get()]}  "
                f"|  ズーム {self.zoom}"
            ),
            anchor="sw",
            fill="#222222",
            font=("Meiryo UI", 9),
            tags="map_label",
        )

    def process_events(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break

            if event[0] == "tile":
                _, generation, key, position, future = event
                self.tile_jobs.pop(key, None)
                if generation != self.map_generation:
                    continue
                try:
                    tile_path = future.result()
                    with Image.open(tile_path) as tile:
                        photo = ImageTk.PhotoImage(tile.convert("RGB"))
                    self.images.append(photo)
                    self.canvas.create_image(
                        position[0],
                        position[1],
                        image=photo,
                        anchor="nw",
                    )
                    self._draw_hex_preview()
                    self._draw_selection()
                    self._draw_map_label()
                except Exception as exc:
                    self._set_status(
                        f"地図タイルを取得できません: {exc}",
                        error=True,
                    )
            elif event[0] == "progress":
                _, message, pct = event
                if message:
                    self._set_status(message)
                self._update_progress_popup(message, pct)
            elif event[0] == "cancelled":
                self.busy = False
                self.generate_button.configure(
                    state="normal" if self._preview_valid else "disabled"
                )
                self._close_progress_popup()
                self._set_status("生成をキャンセルしました。")
            elif event[0] == "success":
                self.busy = False
                self.generate_button.configure(
                    state="normal" if self._preview_valid else "disabled"
                )
                self._close_progress_popup()
                output_file = event[1]
                self._set_status(f"完了: {output_file}")
                if self.handoff:
                    # 編集アプリにデータを表示させるため、このウィンドウを閉じる
                    # (生成結果は data/output/hex.json に保存済みで、
                    #  編集アプリが終了を検知して読み込む)
                    self.root.after(50, self.root.destroy)
                else:
                    messagebox.showinfo(
                        "生成完了",
                        f"hex.jsonを保存しました。\n{output_file}",
                        parent=self.root,
                    )
            elif event[0] == "error":
                self.busy = False
                self.generate_button.configure(
                    state="normal" if self._preview_valid else "disabled"
                )
                self._close_progress_popup()
                self._set_status("生成に失敗しました。", error=True)
                messagebox.showerror(
                    "生成エラー",
                    str(event[1]),
                    parent=self.root,
                )

        self.root.after(100, self.process_events)

    def start_selection(self, event):
        self.drag_mode = "select"
        self.drag_start = (event.x, event.y)
        self.selection = None
        self._preview_valid = False
        self.generate_button.configure(state="disabled")
        self.preview_hexes = None
        self.hex_display_button.configure(state="disabled")
        self._draw_hex_preview()
        self.canvas.delete("selection")
        self.canvas.create_rectangle(
            event.x,
            event.y,
            event.x,
            event.y,
            outline="#ff3b30",
            width=2,
            dash=(5, 3),
            tags="selection",
        )

    def update_selection(self, event):
        if self.drag_mode != "select" or not self.drag_start:
            return
        self.canvas.coords(
            "selection",
            self.drag_start[0],
            self.drag_start[1],
            event.x,
            event.y,
        )

    def finish_selection(self, event):
        if self.drag_mode != "select" or not self.drag_start:
            return
        start_x, start_y = self.drag_start
        if abs(event.x - start_x) < 4 or abs(event.y - start_y) < 4:
            self.selection = None
            self.canvas.delete("selection")
            self._set_displayed_counts("", "")
            self.preview_hexes = None
            self.hex_display_button.configure(state="disabled")
            self._draw_hex_preview()
            self._set_status(
                "範囲が小さすぎます。地図上をドラッグしてください。",
                error=True,
            )
            self._preview_valid = False
            self.generate_button.configure(state="disabled")
        else:
            first = self._screen_to_world(start_x, start_y)
            second = self._screen_to_world(event.x, event.y)
            self.selection = (
                min(first[0], second[0]),
                min(first[1], second[1]),
                max(first[0], second[0]),
                max(first[1], second[1]),
            )
            self._draw_selection()
            self.update_grid_preview()
        self.drag_mode = None
        self.drag_start = None

    def _draw_selection(self):
        self.canvas.delete("selection")
        if not self.selection:
            return
        width, height = self._canvas_size()
        resolution = tile_resolution(self.zoom)
        min_x, min_y, max_x, max_y = self.selection
        left = width / 2 + (min_x - self.center_x) / resolution
        right = width / 2 + (max_x - self.center_x) / resolution
        top = height / 2 - (max_y - self.center_y) / resolution
        bottom = height / 2 - (min_y - self.center_y) / resolution
        self.canvas.create_rectangle(
            left,
            top,
            right,
            bottom,
            outline="#ff3b30",
            width=2,
            dash=(5, 3),
            tags="selection",
        )

    def _draw_hex_preview(self):
        self.canvas.delete("hex_preview")
        if (
            not self.show_hexes
            or self.preview_hexes is None
            or not self.selection
        ):
            return
        width, height = self._canvas_size()
        top_left = self._screen_to_world(0, 0)
        bottom_right = self._screen_to_world(width, height)
        view_min_x = top_left[0]
        view_max_x = bottom_right[0]
        view_min_y = bottom_right[1]
        view_max_y = top_left[1]
        resolution = tile_resolution(self.zoom)
        selected_area = box(*self.selection)
        for geometry in self.preview_hexes.geometry:
            visible_geometry = geometry.intersection(selected_area)
            polygons = getattr(
                visible_geometry,
                "geoms",
                (visible_geometry,),
            )
            for polygon in polygons:
                if not hasattr(polygon, "exterior"):
                    continue
                min_x, min_y, max_x, max_y = polygon.bounds
                if (
                    max_x < view_min_x
                    or min_x > view_max_x
                    or max_y < view_min_y
                    or min_y > view_max_y
                ):
                    continue
                coordinates = []
                for x, y in polygon.exterior.coords:
                    coordinates.extend(
                        (
                            width / 2 + (x - self.center_x) / resolution,
                            height / 2 - (y - self.center_y) / resolution,
                        )
                    )
                self.canvas.create_polygon(
                    *coordinates,
                    fill="",
                    outline="black",
                    width=1,
                    tags="hex_preview",
                )

    def toggle_hex_display(self):
        if self.preview_hexes is None:
            return
        self.show_hexes = not self.show_hexes
        self.hex_display_button.configure(
            text="ヘックスを隠す" if self.show_hexes else "ヘックスを表示"
        )
        self._draw_hex_preview()
        self._draw_selection()

    def _set_status(self, message, error=False):
        self.status.set(message)
        self.status_label.configure(
            foreground="#c00000" if error else "#222222"
        )

    def _set_displayed_counts(self, vertical, horizontal):
        self.vertical_count.set(str(vertical))
        self.horizontal_count.set(str(horizontal))
        self._displayed_counts = {
            "vertical": str(vertical),
            "horizontal": str(horizontal),
        }
        self._set_count_entry_colors(vertical, horizontal)

    def _set_count_entry_colors(self, vertical, horizontal):
        def exceeds_limit(value):
            try:
                return int(value) > MAX_HEXES_PER_AXIS
            except (TypeError, ValueError):
                return False

        self.vertical_entry.configure(
            background=(
                "#ff9999"
                if exceeds_limit(vertical)
                else self._count_entry_background
            )
        )
        self.horizontal_entry.configure(
            background=(
                "#ff9999"
                if exceeds_limit(horizontal)
                else self._horizontal_entry_background
            )
        )

    def update_preview_from_diameter(self):
        if self.selection:
            self.update_grid_preview()

    def update_diameter_from_count(self, axis):
        if not self.selection:
            return
        raw_count = (
            self.vertical_count.get().strip()
            if axis == "vertical"
            else self.horizontal_count.get().strip()
        )
        if raw_count == self._displayed_counts[axis]:
            if not self._preview_valid:
                self.update_grid_preview()
            return
        try:
            count = int(raw_count)
            if not 1 <= count <= MAX_HEXES_PER_AXIS:
                raise ValueError
        except ValueError:
            self._preview_valid = False
            self.generate_button.configure(state="disabled")
            entry = (
                self.vertical_entry
                if axis == "vertical"
                else self.horizontal_entry
            )
            entry.configure(background="#ff9999")
            self._set_status(
                f"{'縦' if axis == 'vertical' else '横'}のヘックス数は"
                f"1～{MAX_HEXES_PER_AXIS}の整数で入力してください。",
                error=True,
            )
            return

        diameter_km = _diameter_for_axis_count(
            self.selection,
            axis,
            count,
        )
        self.diameter.set(f"{diameter_km:.3f}")
        self.update_grid_preview()

    def update_grid_preview(self):
        if not self.selection:
            self._preview_valid = False
            self.generate_button.configure(state="disabled")
            self.preview_hexes = None
            self.hex_display_button.configure(state="disabled")
            self._draw_hex_preview()
            self._draw_selection()
            return
        try:
            diameter = float(self.diameter.get())
            if not math.isfinite(diameter) or diameter <= 0:
                raise ValueError
        except ValueError:
            self._preview_valid = False
            self.generate_button.configure(state="disabled")
            self.preview_hexes = None
            self.hex_display_button.configure(state="disabled")
            self._draw_hex_preview()
            self._draw_selection()
            self._set_status(
                "ヘックス直径は0より大きい数値で指定してください。",
                error=True,
            )
            return

        try:
            hexes = create_hex_grid(
                self.selection,
                diameter,
                max_hexes=MAX_HEXES,
            )
        except ValueError:
            vertical, horizontal = estimate_grid_dimensions(
                self.selection,
                diameter,
            )
            self._set_displayed_counts(vertical, horizontal)
            self.preview_hexes = None
            self.hex_display_button.configure(state="disabled")
            self._preview_valid = False
            self.generate_button.configure(state="disabled")
            self._draw_hex_preview()
            self._draw_selection()
            exceeded_axes = []
            if vertical > MAX_HEXES_PER_AXIS:
                exceeded_axes.append("縦")
            if horizontal > MAX_HEXES_PER_AXIS:
                exceeded_axes.append("横")
            self._set_status(
                f"縦 {vertical} × 横 {horizontal}（概算）: "
                f"{'・'.join(exceeded_axes) or 'ヘックス総数'}が上限を超えています。"
                "範囲を狭めるか、ヘックス直径を大きくしてください。",
                error=True,
            )
            return
        vertical, horizontal = grid_dimensions(hexes)
        self.preview_hexes = hexes
        self.hex_display_button.configure(state="normal")
        self._set_displayed_counts(vertical, horizontal)
        exceeded_axes = []
        if vertical > MAX_HEXES_PER_AXIS:
            exceeded_axes.append("縦")
        if horizontal > MAX_HEXES_PER_AXIS:
            exceeded_axes.append("横")
        if exceeded_axes:
            self._preview_valid = False
            self.generate_button.configure(state="disabled")
            self._draw_hex_preview()
            self._draw_selection()
            self._set_status(
                f"範囲: 縦 {vertical} × 横 {horizontal}、"
                f"合計 {len(hexes)} ヘックス。"
                f"{'・'.join(exceeded_axes)}の上限"
                f"{MAX_HEXES_PER_AXIS}を超えています。"
                "範囲を狭めるか、ヘックス直径を大きくしてください。",
                error=True,
            )
            return

        self._preview_valid = True
        self.generate_button.configure(state="normal")
        self._draw_hex_preview()
        self._draw_selection()
        min_x, min_y, max_x, max_y = self.selection
        west, south = mercator_to_lonlat(min_x, min_y)
        east, north = mercator_to_lonlat(max_x, max_y)
        self._set_status(
            f"範囲: 北 {north:.4f}°, 南 {south:.4f}°, "
            f"西 {west:.4f}°, 東 {east:.4f}°  |  "
            f"縦 {vertical} × 横 {horizontal}、合計 {len(hexes)} ヘックス"
        )

    def start_pan(self, event):
        self.drag_mode = "pan"
        self.drag_start = (event.x, event.y)
        self.canvas.configure(cursor="fleur")

    def update_pan(self, event):
        if self.drag_mode != "pan" or not self.drag_start:
            return
        dx = event.x - self.drag_start[0]
        dy = event.y - self.drag_start[1]
        resolution = tile_resolution(self.zoom)
        self.center_x -= dx * resolution
        self.center_y += dy * resolution
        self.drag_start = (event.x, event.y)
        self.render_map()

    def end_pan(self, _event):
        if self.drag_mode == "pan":
            self.drag_mode = None
            self.drag_start = None
            self.canvas.configure(cursor="crosshair")
            longitude, latitude = mercator_to_lonlat(
                self.center_x, self.center_y
            )
            self.latitude.set(f"{latitude:.4f}")
            self.longitude.set(f"{longitude:.4f}")

    def zoom_by(self, amount, x=None, y=None):
        min_zoom, max_zoom = _zoom_limits_for_layer(self.map_layer.get())
        new_zoom = max(min_zoom, min(max_zoom, self.zoom + amount))
        if new_zoom == self.zoom:
            return
        width, height = self._canvas_size()
        x = width / 2 if x is None else x
        y = height / 2 if y is None else y
        anchor_x, anchor_y = self._screen_to_world(x, y)
        self.zoom = new_zoom
        new_resolution = tile_resolution(self.zoom)
        self.center_x = anchor_x - (x - width / 2) * new_resolution
        self.center_y = anchor_y + (y - height / 2) * new_resolution
        longitude, latitude = mercator_to_lonlat(
            self.center_x, self.center_y
        )
        self.latitude.set(f"{latitude:.4f}")
        self.longitude.set(f"{longitude:.4f}")
        self.render_map()

    def select_map_layer(self, layer):
        min_zoom, max_zoom = _zoom_limits_for_layer(layer)
        self.map_layer.set(layer)
        self.zoom = max(min_zoom, min(max_zoom, self.zoom))
        self.render_map()

    def on_mousewheel(self, event):
        self.zoom_by(1 if event.delta > 0 else -1, event.x, event.y)

    def go_to_coordinates(self):
        try:
            latitude = float(self.latitude.get())
            longitude = float(self.longitude.get())
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError("緯度は-90～90、経度は-180～180で指定してください。")
            self.center_x, self.center_y = lonlat_to_mercator(
                longitude, latitude
            )
        except ValueError as exc:
            messagebox.showerror("座標エラー", str(exc), parent=self.root)
            return
        self.selection = None
        self._set_displayed_counts("", "")
        self.preview_hexes = None
        self.hex_display_button.configure(state="disabled")
        self._draw_hex_preview()
        self._preview_valid = False
        self.generate_button.configure(state="disabled")
        self._set_status("地図上をドラッグして範囲を選択してください。")
        self.render_map()

    def start_generation(self):
        if self.busy:
            return
        if not self.selection:
            messagebox.showwarning(
                "範囲未選択",
                "地図上をドラッグして対象範囲を選択してください。",
                parent=self.root,
            )
            return
        if not self._preview_valid:
            messagebox.showerror(
                "ヘックス数エラー",
                f"縦・横いずれかのヘックス数が上限"
                f"{MAX_HEXES_PER_AXIS}を超えているか、"
                "入力値が正しくありません。",
                parent=self.root,
            )
            return
        try:
            diameter = float(self.diameter.get())
            if not math.isfinite(diameter) or diameter <= 0:
                raise ValueError
            hexes = create_hex_grid(
                self.selection,
                diameter,
                max_hexes=MAX_HEXES,
            )
            validate_grid_dimensions(hexes)
        except ValueError as exc:
            messagebox.showerror(
                "入力エラー",
                str(exc) or "ヘックス直径は0より大きい数値で指定してください。",
                parent=self.root,
            )
            return

        output_dir = ROOT_DIR / "data" / "output"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(
                "保存先エラー",
                f"保存先フォルダーを作成できません。\n{exc}",
                parent=self.root,
            )
            return
        if self.handoff:
            # 連携モードでは保存先を聞かず、決められた場所へ出力する
            output_file = str(output_dir / "hex.json")
        else:
            output_file = filedialog.asksaveasfilename(
                parent=self.root,
                title="hex.jsonの保存先",
                initialdir=str(output_dir),
                initialfile="hex.json",
                defaultextension=".json",
                filetypes=[("JSON", "*.json")],
            )
            if not output_file:
                return

        self.busy = True
        self.generate_button.configure(state="disabled")
        self._set_status("生成を開始します...")
        self._cancel_event = threading.Event()
        self._last_pct = 0.0
        self._open_progress_popup()
        bounds = self.selection
        self.executor.submit(
            self._generate_in_background,
            bounds,
            diameter,
            output_file,
            self._cancel_event,
        )

    def _generate_in_background(self, bounds, diameter, output_file,
                                cancel_event):
        def report(message):
            if message.startswith("__frac__"):
                # 段階内の細かい進捗: 状況文は変えず % だけ更新する
                self.events.put(("progress", None,
                                 float(message[len("__frac__"):]) * 100))
                return
            pct = 0.0
            for key, value in _STAGE_PCT:
                if key in message:
                    pct = value
                    break
            self.events.put(("progress", message, pct))

        try:
            result = generate_hex_json(
                bounds,
                diameter,
                output_file,
                report,
                cancel_event=cancel_event,
            )
            self.events.put(("success", str(result)))
        except GenerationCancelled:
            self.events.put(("cancelled",))
        except Exception as exc:
            self.events.put(("error", exc))

    # ---- 生成中ポップアップ (所要時間の目安・進捗バー・キャンセル) ----
    def _open_progress_popup(self):
        win = Toplevel(self.root)
        win.title("マップを生成中")
        win.transient(self.root)
        win.resizable(False, False)
        Label(
            win,
            text="マップの広さによって処理に10分～30分以上かかります",
        ).pack(padx=16, pady=(14, 6))
        self._progress_stage = Label(win, text="生成を開始します...")
        self._progress_stage.pack(padx=16, anchor="w")
        self._progress_bar = ttk.Progressbar(
            win, mode="determinate", maximum=100, length=380)
        self._progress_bar.pack(padx=16, pady=(4, 2))
        self._progress_pct_label = Label(win, text="大まかな進捗: 約0%")
        self._progress_pct_label.pack(padx=16, anchor="w")
        self._progress_cancel_btn = Button(
            win, text="キャンセル", command=self._request_cancel)
        self._progress_cancel_btn.pack(pady=(8, 14))
        # 閉じるボタンでは閉じない (キャンセルボタンで止める)
        win.protocol("WM_DELETE_WINDOW", lambda: None)
        self._progress_win = win

    def _update_progress_popup(self, message, pct):
        if self._progress_win is None:
            return
        if message:
            self._progress_stage.config(text=message)
        self._last_pct = max(self._last_pct, pct)
        self._progress_bar.config(value=self._last_pct)
        self._progress_pct_label.config(
            text=f"大まかな進捗: 約{int(self._last_pct)}%")

    def _request_cancel(self):
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._progress_cancel_btn.config(state="disabled")
        self._progress_stage.config(text="キャンセルしています...")

    def _close_progress_popup(self):
        if self._progress_win is not None:
            self._progress_win.destroy()
            self._progress_win = None


def main():
    root = Tk()
    app = HexMapApp(root, handoff="--handoff" in sys.argv)
    root.bind_all("<ButtonRelease-3>", app.end_pan)
    root.mainloop()
    app.executor.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""
ヘックスマップ編集アプリ (Windows / Python + Tkinter)

必須: Python 3 標準ライブラリのみ
任意: Pillow (補助画像の重ね合わせ・線形の自動補正に使用), numpy (自動補正に使用)
      ※ hexmap と同じ Python 環境なら両方入っています

機能 (v2):
  1. 道路・河川を長さ(ヘックス数)や等級(道路のみ名前から判定)で絞り込み表示
  2. 道路・河川を名前リストから個別に追加表示
  3. マップ範囲内の市町村を人口スライダー(対数・無段階)で絞り込み表示
  4. 市町村を名前リストから個別に追加表示
  5. ヘックスごとに地形を変更
  6. 編集結果を hex.json 形式で名前を付けて保存 (線形は path のヘックス列で保存)
  7. 保存した json を読み込んで再編集
  8. 右ドラッグで地図移動 / 左ペインの十字ボタンで微移動
  9. 補助画像 (道央.png / 道央地図.png 等) を重ね合わせ、拡大縮小に追従、透過度を無段階調整
 10. 線形の自動補正はヘックス間接続のみ (パス内の隙間補完と同名セグメントの結合)
 11. 道路・河川の線形はヘックス単位で手動変更 (経路ヘックスの追加/削除)
 描画は全ヘックス共通の接続パターン: 辺の中点→中心→辺の中点をベジエで結ぶ
"""
import json
import math
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from PIL import Image, ImageTk, ImageDraw, ImageFont
    HAS_PIL = True
except Exception:
    HAS_PIL = False
try:
    import numpy as np
    HAS_NP = True
except Exception:
    HAS_NP = False

# ---------------------------------------------------------------- 地形定義
TERRAINS = {
    "plain":    {"jp": "平地", "color": "#dcebb3", "char": "平"},
    "forest":   {"jp": "森",   "color": "#79a86b", "char": "森"},
    "mountain": {"jp": "山",   "color": "#afa08e", "char": "山"},
    "water":    {"jp": "水",   "color": "#82b4dc", "char": "水"},
    "marsh":    {"jp": "沼",   "color": "#93c2b2", "char": "沼"},
}
GRADES = ["国道", "道道・県道等", "その他"]
# 線の描画スタイル: 太さはヘックス半径に対する比率 (v2で国道=従来の2倍, 他も同等に)
ROAD_STYLE = {
    "国道":       {"color": "#d94f30", "wf": 0.44},
    "道道・県道等": {"color": "#e0aa3e", "wf": 0.44},
    "その他":     {"color": "#e0aa3e", "wf": 0.44},
}
RIVER_STYLE = {"color": "#5b8fd6", "wf": 0.44}

HEX_R = 5000.0 / math.sqrt(3.0)


def hex_corners(cx, cy, r=HEX_R):
    return [
        (cx + r * math.cos(math.radians(60 * i)),
         cy + r * math.sin(math.radians(60 * i)))
        for i in range(6)
    ]


def point_in_hex(x, y, hx, hy):
    cs = hex_corners(hx, hy)
    sign = 0
    for i in range(6):
        x1, y1 = cs[i]
        x2, y2 = cs[(i + 1) % 6]
        cr = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if cr != 0:
            s = 1 if cr > 0 else -1
            if sign == 0:
                sign = s
            elif s != sign:
                return False
    return True


def find_hex_id(x, y, hexes):
    for h in hexes:
        if abs(x - h["center_x"]) <= HEX_R and abs(y - h["center_y"]) <= HEX_R:
            if point_in_hex(x, y, h["center_x"], h["center_y"]):
                return h["id"]
    return None


def road_grade(name):
    if "国道" in name:
        return "国道"
    if "道道" in name or "県道" in name or "府道" in name or "都道" in name:
        return "道道・県道等"
    return "その他"


def rgba(color, alpha_pct):
    """'#rrggbb' と不透明度% から PIL 用 (r, g, b, a) を作る"""
    a = int(max(0.0, min(100.0, alpha_pct)) / 100.0 * 255)
    return (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16), a)


def blend(color, alpha_pct):
    """色を白と混ぜて不透明度を再現する (Tkinter には項目ごとの透過が無いため)"""
    a = max(0.0, min(100.0, alpha_pct)) / 100.0
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % tuple(int(round(v * a + 255 * (1 - a))) for v in (r, g, b))


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dist_point_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))



# ---------------------------------------------------------------- ヘックス隣接と接続補正
NEIGHBOR_OFFSETS = [(4330.127018922193, 2500.0), (4330.127018922193, -2500.0),
                    (-4330.127018922193, 2500.0), (-4330.127018922193, -2500.0),
                    (0.0, 5000.0), (0.0, -5000.0)]


def build_neighbors(hexes):
    """中心座標から隣接ヘックス (6方向) の対応表を作る {id: [id, ...]}"""
    pos = {(round(h["center_x"]), round(h["center_y"])): h["id"] for h in hexes}
    neighbors = {}
    for h in hexes:
        lst = []
        for dx, dy in NEIGHBOR_OFFSETS:
            nid = pos.get((round(h["center_x"] + dx), round(h["center_y"] + dy)))
            if nid is not None:
                lst.append(nid)
        neighbors[h["id"]] = lst
    return neighbors


def bfs_path(start, goal, neighbors, max_steps=None):
    """start から goal までの最短ヘックス列 (両端含む)。見つからなければ None"""
    if start == goal:
        return [start]
    from collections import deque
    prev = {start: None}
    q = deque([(start, 0)])
    while q:
        cur, d = q.popleft()
        if max_steps is not None and d >= max_steps:
            continue
        for nb in neighbors.get(cur, []):
            if nb not in prev:
                prev[nb] = cur
                if nb == goal:
                    path = [goal]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])
                    return list(reversed(path))
                q.append((nb, d + 1))
    return None


def simplify_path(path):
    """連続重複だけを取り除く (A,B,A の往復は描画上そのまま残す)"""
    return [h for i, h in enumerate(path) if i == 0 or h != path[i - 1]]


def correct_connections(entries, neighbors):
    """ヘックス間接続のみを補正する (ヘックス内の形状は変えない)。
    1) パス内の非隣接ステップに最短経路のヘックスを補完
    2) 同名セグメント同士で、端点が2ヘックス以内なら結合 (逆転・補完あり)
    戻り値: (新しい entries, {"fills": 補完したステップ数, "merges": 結合数})"""
    import copy
    entries = copy.deepcopy(entries)
    stats = {"fills": 0, "merges": 0, "tjoins": 0, "dupes": 0}
    # 0) 同名・同じヘックス集合の重複セグメント (逆向きの複製など) を除去する。
    #    除去しないと結合時に行って戻る経路になり、描写が崩れる
    seen_keys = set()
    uniq = []
    for e in entries:
        key = (e["name"], tuple(sorted(e["path"])))
        if key in seen_keys:
            stats["dupes"] += 1
            continue
        seen_keys.add(key)
        e["path"] = simplify_path(e["path"])
        uniq.append(e)
    entries = uniq
    # 1) パス内の隙間補完
    for e in entries:
        p = e["path"]
        if len(p) < 2:
            continue
        newp = [p[0]]
        for i in range(len(p) - 1):
            a, b = p[i], p[i + 1]
            if b in neighbors.get(a, []):
                newp.append(b)
            else:
                mid = bfs_path(a, b, neighbors, max_steps=6)
                if mid:
                    newp.extend(mid[1:])
                    stats["fills"] += 1
                else:
                    newp.append(b)
        e["path"] = newp
    # 2) 同名セグメントの結合 (端点間が2ステップ以内)
    changed = True
    while changed:
        changed = False
        for i in range(len(entries)):
            if changed:
                break
            for j in range(len(entries)):
                if i == j or entries[i]["name"] != entries[j]["name"]:
                    continue
                pi, pj = entries[i]["path"], entries[j]["path"]
                if not pi or not pj:
                    continue
                merged = None
                for ei, end_i in (("end", pi[-1]), ("start", pi[0])):
                    for ej, end_j in (("start", pj[0]), ("end", pj[-1])):
                        link = bfs_path(end_i, end_j, neighbors, max_steps=2)
                        if link is None:
                            continue
                        left = pi if ei == "end" else list(reversed(pi))
                        right = pj if ej == "start" else list(reversed(pj))
                        merged = left + link[1:-1] + right
                        break
                    if merged is not None:
                        break
                if merged is not None:
                    # 連続重複を取り除く
                    dedup = [merged[0]]
                    for h in merged[1:]:
                        if h != dedup[-1]:
                            dedup.append(h)
                    entries[i]["path"] = simplify_path(dedup)
                    del entries[j]
                    stats["merges"] += 1
                    changed = True
                    break
    # 3) T字接続: 端点ヘックスが他セグメントの経路ヘックスに隣接していれば、そのヘックスまで延長して接続する
    stats["tjoins"] = 0
    changed = True
    while changed:
        changed = False
        owner = {}
        for idx, e in enumerate(entries):
            for h in e["path"]:
                owner.setdefault(h, set()).add(idx)
        for idx, e in enumerate(entries):
            if changed:
                break
            p = e["path"]
            if len(p) < 2:
                continue
            for is_end, endhex in ((True, p[-1]), (False, p[0])):
                if owner.get(endhex, set()) - {idx}:
                    continue  # 既に他セグメントと共有している = 接続済み
                for nb in neighbors.get(endhex, []):
                    if owner.get(nb, set()) - {idx}:
                        if is_end:
                            p.append(nb)
                        else:
                            p.insert(0, nb)
                        stats["tjoins"] += 1
                        changed = True
                        break
                if changed:
                    break
    for e in entries:
        e["path"] = simplify_path(e["path"])
    entries = [e for e in entries if len(e["path"]) >= 2]
    return entries, stats


def path_render_points(path, hex_by_id):
    """接続パターン描画の点列: 中心 → 隣ヘックスとの辺の中点 → 中心 → … と、
    ヘックス中心と辺の中点を必ず通る折れ線 (角度は前後の接続方向で決まる)"""
    centers = [(hex_by_id[h]["center_x"], hex_by_id[h]["center_y"])
               for h in path if h in hex_by_id]
    if len(centers) < 2:
        return centers
    pts = [centers[0]]
    for i in range(1, len(centers)):
        pts.append(((centers[i - 1][0] + centers[i][0]) / 2,
                    (centers[i - 1][1] + centers[i][1]) / 2))
        pts.append(centers[i])
    return pts


def analyze_tile_roads(pil_image):
    """タイル画像 (地理院地図) から (国道あり, その他道路あり) を判定する。
    国道 = 赤系の線 (R>150, R-G>45, R-B>45), その他道路 = 黄色の線。
    検証: 国道が通るタイルは赤 348/709px、国道の無いタイルは赤 4px"""
    a = np.asarray(pil_image.convert("RGB")).astype(int)
    alpha = np.asarray(pil_image.convert("RGBA"))[:, :, 3] > 0
    R, G, B = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    red = (R > 150) & (R - G > 45) & (R - B > 45) & alpha
    yellow = (R > 190) & (G > 160) & (B < 120) & (R - B > 80) & alpha
    return bool(red.sum() >= 60), bool(yellow.sum() >= 80)


def components_of(hex_set, neighbors):
    comps, seen = [], set()
    for h in hex_set:
        if h in seen:
            continue
        stack, comp = [h], []
        seen.add(h)
        while stack:
            u = stack.pop()
            comp.append(u)
            for nb in neighbors.get(u, []):
                if nb in hex_set and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        comps.append(comp)
    return comps


def walk_component(comp, neighbors):
    """連結成分を、隣接ステップだけからなる1本の歩行列にする (分岐は戻りで処理)"""
    comp_set = set(comp)
    start = comp[0]
    visited = {start}
    walk = [start]
    stack = [(start, iter([n for n in neighbors.get(start, []) if n in comp_set]))]
    while stack:
        node, it = stack[-1]
        advanced = False
        for nb in it:
            if nb not in visited:
                visited.add(nb)
                walk.append(nb)
                stack.append((nb, iter([n for n in neighbors.get(nb, []) if n in comp_set])))
                advanced = True
                break
        if not advanced:
            stack.pop()
            if stack:
                walk.append(stack[-1][0])
    return walk


# ---------------------------------------------------------------- アプリ本体
class HexEditor(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ヘックスマップ編集 v2")
        self.geometry("1360x860")

        self.data = None
        self.hex_by_id = {}
        self.towns_all = []
        self.towns_in_map = []
        self.town_groups = []          # ヘックス単位に集約した市町村 (人口合算・代表は最大のもの)
        self.indiv_roads = set()
        self.indiv_rivers = set()
        self.indiv_towns = set()
        self.selected_hex = None
        self.selected_line = None      # ("road"|"river", index)
        self._drag_point = None        # (kind, index, path_index) ドラッグ中の経路点
        self._drag_xy = None           # ドラッグ中のマウス位置 (画面座標)
        self.neighbors = {}
        self._orig_paths = None        # 読込直後の roads/rivers (path のコピー)。全リセット用
        self._manual_backup = {}       # {(kind, index): 元の path} 手動編集の取消用

        # 補助画像
        self._font_cache = {}
        self.tile_paths = {}           # hex_id -> タイルpngのパス
        self._tile_pil_cache = {}
        self._tile_photo_cache = {}

        # 表示変換
        self.base_scale = 0.005
        self.zoom = 1.0
        self.ox = 20.0
        self.oy = 20.0
        self.min_x = 0.0
        self.max_y = 0.0
        self.map_span = (1.0, 1.0)     # (幅m, 高さm) ヘックス全体の外接範囲
        self.map_center = (0.0, 0.0)
        self._pan_start = None
        self._rpan_start = None
        self._last_paint_id = None

        self._did_initial_fit = False
        self._build_ui()
        self._autoload()
        self.after(80, self._initial_fit)

    # ------------------------------------------------------------ UI 構築
    def _build_ui(self):
        top = ttk.Frame(self)
        top.pack(side="top", fill="x", padx=6, pady=4)
        ttk.Button(top, text="hex.json を開く", command=self.open_hex).pack(side="left")
        ttk.Button(top, text="town.json を開く", command=self.open_town).pack(side="left", padx=(4, 0))
        ttk.Button(top, text="名前を付けて保存", command=self.save_as).pack(side="left", padx=(12, 0))
        ttk.Button(top, text="全体表示", command=self.fit_view).pack(side="left", padx=(12, 0))
        ttk.Button(top, text="拡大", command=lambda: self.set_zoom(self.zoom * 1.25)).pack(side="left", padx=(4, 0))
        ttk.Button(top, text="縮小", command=lambda: self.set_zoom(self.zoom / 1.25)).pack(side="left")
        self.file_label = ttk.Label(top, text="")
        self.file_label.pack(side="left", padx=(12, 0))

        left = ttk.Frame(self, width=330)
        left.pack(side="left", fill="y", padx=6, pady=4)
        left.pack_propagate(False)

        nb = ttk.Notebook(left)
        nb.pack(fill="both", expand=True)
        tab_road = ttk.Frame(nb); nb.add(tab_road, text="道路・河川")
        tab_town = ttk.Frame(nb); nb.add(tab_town, text="市町村")
        tab_edit = ttk.Frame(nb); nb.add(tab_edit, text="地形・線形編集")
        tab_over = ttk.Frame(nb); nb.add(tab_over, text="タイル画像")

        # --- 道路・河川タブ
        self.show_roads = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_road, text="道路を表示", variable=self.show_roads,
                        command=self.redraw).pack(anchor="w", pady=(6, 0))
        ttk.Label(tab_road, text="道路: 最小の長さ (ヘックス数)").pack(anchor="w", pady=(6, 0))
        self.road_min = tk.IntVar(value=1)
        ttk.Scale(tab_road, from_=1, to=35, variable=self.road_min,
                  command=lambda _v: self.redraw()).pack(fill="x")
        self.road_min_label = ttk.Label(tab_road, text="")
        self.road_min_label.pack(anchor="w")
        ttk.Label(tab_road, text="道路の等級 (名前から判定)").pack(anchor="w", pady=(8, 0))
        self.grade_vars = {}
        for g in GRADES:
            v = tk.BooleanVar(value=(g != "その他"))  # 「その他」は既定で非表示
            self.grade_vars[g] = v
            ttk.Checkbutton(tab_road, text=g, variable=v, command=self.redraw).pack(anchor="w")
        ttk.Button(tab_road, text="道路を名前リストから個別に追加…",
                   command=self.pick_roads).pack(anchor="w", pady=(8, 0))
        self.indiv_road_label = ttk.Label(tab_road, text="個別追加: 0件")
        self.indiv_road_label.pack(anchor="w")

        ttk.Separator(tab_road).pack(fill="x", pady=10)
        self.show_rivers = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_road, text="河川を表示", variable=self.show_rivers,
                        command=self.redraw).pack(anchor="w")
        ttk.Label(tab_road, text="河川: 最小の長さ (ヘックス数) ※河川に等級データなし").pack(anchor="w", pady=(6, 0))
        self.river_min = tk.IntVar(value=15)  # 河川の最小長さの既定は15ヘックス
        ttk.Scale(tab_road, from_=1, to=35, variable=self.river_min,
                  command=lambda _v: self.redraw()).pack(fill="x")
        self.river_min_label = ttk.Label(tab_road, text="")
        self.river_min_label.pack(anchor="w")
        ttk.Button(tab_road, text="河川を名前リストから個別に追加…",
                   command=self.pick_rivers).pack(anchor="w", pady=(8, 0))
        self.indiv_river_label = ttk.Label(tab_road, text="個別追加: 0件")
        self.indiv_river_label.pack(anchor="w")

        ttk.Separator(tab_road).pack(fill="x", pady=10)
        ttk.Label(tab_road, text="線形の自動補正 (ヘックス間接続のみ: パス内の隙間を補完し、同名セグメントの端点が2ヘックス以内なら結合します)",
                  wraplength=300).pack(anchor="w")
        ttk.Button(tab_road, text="ヘックス間接続を自動補正",
                   command=self.auto_correct_lines).pack(anchor="w", pady=(4, 0))
        self.correct_label = ttk.Label(tab_road, text="")
        self.correct_label.pack(anchor="w")


        # --- 市町村タブ
        self.show_towns = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_town, text="市町村を表示", variable=self.show_towns,
                        command=self.redraw).pack(anchor="w", pady=(6, 0))
        ttk.Label(tab_town, text="人口の下限 (スライダーは対数・無段階)").pack(anchor="w", pady=(6, 0))
        self.pop_slider = tk.DoubleVar(value=0.0)
        ttk.Scale(tab_town, from_=0, to=100, variable=self.pop_slider,
                  command=lambda _v: self.redraw()).pack(fill="x")
        row = ttk.Frame(tab_town); row.pack(fill="x", pady=(2, 0))
        ttk.Label(row, text="下限:").pack(side="left")
        self.pop_entry = ttk.Entry(row, width=12)
        self.pop_entry.pack(side="left")
        ttk.Button(row, text="適用", command=self.apply_pop_entry).pack(side="left", padx=(4, 0))
        self.pop_count_label = ttk.Label(tab_town, text="")
        self.pop_count_label.pack(anchor="w", pady=(4, 0))
        ttk.Label(tab_town, text="目安: 右へ動かすと 1万人→10万人→100万人以上",
                  wraplength=300).pack(anchor="w")
        self.show_town_names = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_town, text="市町村名を表示", variable=self.show_town_names,
                        command=self.redraw).pack(anchor="w", pady=(8, 0))
        ttk.Button(tab_town, text="市町村を名前リストから個別に追加…",
                   command=self.pick_towns).pack(anchor="w", pady=(8, 0))
        self.indiv_town_label = ttk.Label(tab_town, text="個別追加: 0件")
        self.indiv_town_label.pack(anchor="w")
        ttk.Label(tab_town, text="※個別追加した市町村は人口の下限に関係なく表示されます",
                  wraplength=300).pack(anchor="w", pady=(4, 0))

        # --- 地形・線形編集タブ
        ttk.Label(tab_edit, text="操作モード").pack(anchor="w", pady=(6, 0))
        self.mode = tk.StringVar(value="select")
        for val, label in [("select", "選択 (ヘックス情報を表示)"),
                           ("paint", "地形変更 (クリック/ドラッグで塗る)"),
                           ("line", "線形編集 (経路ヘックスの追加/削除)"),
                           ("pan", "移動 (左ドラッグでスクロール)")]:
            ttk.Radiobutton(tab_edit, text=label, variable=self.mode, value=val,
                            command=self.redraw).pack(anchor="w")
        ttk.Label(tab_edit, text="※右ドラッグではどのモードでも移動できます",
                  wraplength=300).pack(anchor="w")
        ttk.Label(tab_edit, text="塗る地形").pack(anchor="w", pady=(10, 0))
        self.paint_terrain = tk.StringVar(value="plain")
        for key, t in TERRAINS.items():
            ttk.Radiobutton(tab_edit, text=f"{t['jp']} ({key})", variable=self.paint_terrain,
                            value=key).pack(anchor="w")
        self.show_terrain_char = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_edit, text="地形の文字 (平/森/山/水/沼) を表示",
                        variable=self.show_terrain_char, command=self.redraw).pack(anchor="w", pady=(10, 0))
        ttk.Separator(tab_edit).pack(fill="x", pady=10)
        ttk.Label(tab_edit, text="線形編集: 線をクリックで選択 → ヘックスをクリックで経路に追加 (最適な位置に挿入)、経路上のヘックスをクリックで削除",
                  wraplength=300).pack(anchor="w")
        ttk.Button(tab_edit, text="選択中の線形を元に戻す",
                   command=self.reset_selected_line).pack(anchor="w", pady=(4, 0))
        ttk.Button(tab_edit, text="全ての線形変更 (自動補正含む) を読込時の状態に戻す",
                   command=self.reset_all_lines).pack(anchor="w")
        ttk.Separator(tab_edit).pack(fill="x", pady=10)
        self.save_visible_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_edit, text="保存時: 道路・河川は表示中のみ保存する",
                        variable=self.save_visible_only).pack(anchor="w")
        self.save_towns = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_edit, text="保存時: 表示中の市町村を towns として保存する",
                        variable=self.save_towns).pack(anchor="w")

        # --- 補助画像タブ (フォルダ指定のタイルのみ)
        ttk.Button(tab_over, text="ヘックスタイルのフォルダを指定… (hex_0001.png 等)",
                   command=self.open_tile_folder).pack(anchor="w", pady=(6, 0))
        self.tile_label = ttk.Label(tab_over, text="タイル: 未指定")
        self.tile_label.pack(anchor="w")
        self.show_overlay = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_over, text="タイル画像を表示",
                        variable=self.show_overlay, command=self.redraw).pack(anchor="w", pady=(6, 0))
        ttk.Label(tab_over, text="※タイルは各ヘックスの外接矩形に合わせて貼るため、位置ずれが起きません",
                  wraplength=300).pack(anchor="w")
        ttk.Separator(tab_over).pack(fill="x", pady=10)
        ttk.Label(tab_over, text="レイヤーの不透明度 (右 = 不透明 / 左端で非表示)").pack(anchor="w")
        ttk.Label(tab_over, text="タイル画像").pack(anchor="w", pady=(6, 0))
        self.overlay_opacity = tk.DoubleVar(value=50.0)
        ttk.Scale(tab_over, from_=0, to=100, variable=self.overlay_opacity,
                  command=lambda _v: self.redraw()).pack(fill="x")
        ttk.Label(tab_over, text="ヘックス地形 (0 でもヘックス枠は残ります)").pack(anchor="w", pady=(6, 0))
        self.opacity_hex = tk.DoubleVar(value=100.0)
        ttk.Scale(tab_over, from_=0, to=100, variable=self.opacity_hex,
                  command=lambda _v: self.redraw()).pack(fill="x")
        ttk.Label(tab_over, text="道路・河川").pack(anchor="w", pady=(6, 0))
        self.opacity_lines = tk.DoubleVar(value=100.0)
        ttk.Scale(tab_over, from_=0, to=100, variable=self.opacity_lines,
                  command=lambda _v: self.redraw()).pack(fill="x")
        ttk.Label(tab_over, text="市町村 (都市アイコン)").pack(anchor="w", pady=(6, 0))
        self.opacity_towns = tk.DoubleVar(value=100.0)
        ttk.Scale(tab_over, from_=0, to=100, variable=self.opacity_towns,
                  command=lambda _v: self.redraw()).pack(fill="x")
        ttk.Label(tab_over, text="※地形・道路河川・市町村を 0 にすると、タイル画像とヘックス枠だけの表示になります",
                  wraplength=300).pack(anchor="w", pady=(6, 0))
        ttk.Separator(tab_over).pack(fill="x", pady=10)
        ttk.Label(tab_over, text="タイル画像の解析 (上のフォルダ指定で地理院地図のタイルを選んでから)",
                  wraplength=300).pack(anchor="w")
        ttk.Button(tab_over, text="タイルを解析して道路ヘックスを追加",
                   command=self.detect_roads_from_tiles).pack(anchor="w", pady=(4, 0))
        self.detect_label = ttk.Label(tab_over, text="", wraplength=300)
        self.detect_label.pack(anchor="w")

        # --- 十字ボタン (表示位置の微移動)
        cross = ttk.LabelFrame(left, text="表示位置の移動 (1回 = 40px)")
        cross.pack(fill="x", pady=(6, 0))
        grid = ttk.Frame(cross); grid.pack(pady=4)
        step = 40
        ttk.Button(grid, text="↑", width=3, command=lambda: self.pan_by(0, -step)).grid(row=0, column=1)
        ttk.Button(grid, text="←", width=3, command=lambda: self.pan_by(-step, 0)).grid(row=1, column=0)
        ttk.Button(grid, text="全体", width=4, command=self.fit_view).grid(row=1, column=1)
        ttk.Button(grid, text="→", width=3, command=lambda: self.pan_by(step, 0)).grid(row=1, column=2)
        ttk.Button(grid, text="↓", width=3, command=lambda: self.pan_by(0, step)).grid(row=2, column=1)

        self.info = tk.Text(left, height=8, wrap="word")
        self.info.pack(fill="x", pady=(6, 0))
        self.status = ttk.Label(left, text="", wraplength=320)
        self.status.pack(anchor="w", pady=(4, 0))

        # --- キャンバス
        self.canvas = tk.Canvas(self, bg="white")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Button-3>", self.on_rpan_start)
        self.canvas.bind("<B3-Motion>", self.on_rpan_drag)
        self.canvas.bind("<ButtonRelease-3>", lambda _e: setattr(self, "_rpan_start", None))
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

    def _initial_fit(self):
        if self.data and not self._did_initial_fit:
            self._did_initial_fit = True
            self.fit_view()

    def _on_canvas_configure(self, _e):
        if self.data and not self._did_initial_fit:
            self._did_initial_fit = True
            self.fit_view()
        else:
            self.redraw()

    # ------------------------------------------------------------ 読込
    def _autoload(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for base in (here, os.getcwd()):
            hp = os.path.join(base, "hex.json")
            if self.data is None and os.path.exists(hp):
                self.set_hex_data(load_json(hp), hp)
            tp = os.path.join(base, "town.json")
            if not self.towns_all and os.path.exists(tp):
                self.set_town_data(load_json(tp))

    def open_hex(self):
        p = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if p:
            self.set_hex_data(load_json(p), p)

    def open_town(self):
        p = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if p:
            self.set_town_data(load_json(p))
            self.redraw()

    def set_hex_data(self, data, path=""):
        self.data = data
        self.hex_by_id = {h["id"]: h for h in data["hexes"]}
        xs = [h["center_x"] for h in data["hexes"]]
        ys = [h["center_y"] for h in data["hexes"]]
        self.min_x, self.max_y = min(xs) - HEX_R, max(ys) + HEX_R
        self.map_span = ((max(xs) + HEX_R) - self.min_x, self.max_y - (min(ys) - HEX_R))
        self.map_center = (self.min_x + self.map_span[0] / 2, self.max_y - self.map_span[1] / 2)
        self.indiv_roads.clear(); self.indiv_rivers.clear()
        self.selected_line = None
        self.neighbors = build_neighbors(data["hexes"])
        import copy as _copy
        self._orig_paths = {"roads": _copy.deepcopy(data.get("roads", [])),
                            "rivers": _copy.deepcopy(data.get("rivers", []))}
        self._manual_backup = {}
        saved = data.get("towns") or []
        if saved and self.towns_all:
            self.indiv_towns = {t["jiscode"] for t in saved}
        self.file_label.config(text=os.path.basename(path) if path else "")
        self._update_towns_in_map()
        self.fit_view()
        self._update_indiv_labels()

    def set_town_data(self, towns):
        self.towns_all = towns
        if self.data and self.data.get("towns"):
            self.indiv_towns = {t["jiscode"] for t in self.data["towns"]}
        self._update_towns_in_map()
        self._update_indiv_labels()

    def _update_towns_in_map(self):
        self.towns_in_map = []
        self.town_groups = []
        if not self.data or not self.towns_all:
            return
        hexes = self.data["hexes"]
        for t in self.towns_all:
            try:
                x, y = t["epsg3857"]["x"], t["epsg3857"]["y"]
            except (KeyError, TypeError):
                continue
            hid = find_hex_id(x, y, hexes)
            if hid is not None:
                self.towns_in_map.append({**t, "hex_id": hid})
        # 同一ヘックスに複数ある場合は人口を合算し、最も人口の多い市町村だけを代表として残す
        by_hex = {}
        for t in self.towns_in_map:
            by_hex.setdefault(t["hex_id"], []).append(t)
        for hid, members in by_hex.items():
            rep_t = max(members, key=lambda t: t.get("population") or 0)
            self.town_groups.append({
                "hex_id": hid, "jiscode": rep_t["jiscode"], "name": rep_t["name"],
                "population": sum(t.get("population") or 0 for t in members),
                "members": members,
            })
        self.town_groups.sort(key=lambda g: -g["population"])

    # ------------------------------------------------------------ 補助画像 (タイル)
    def open_tile_folder(self):
        if not HAS_PIL:
            messagebox.showerror("タイル", "Pillow が無いため画像を読めません。hexmap と同じ Python 環境で実行してください")
            return
        d = filedialog.askdirectory(title="ヘックスタイルのフォルダ (hex_0001.png 等がある場所)")
        if not d:
            return
        import re as _re
        paths = {}
        for fn in os.listdir(d):
            m = _re.search(r"(\d+)\.png$", fn, _re.IGNORECASE)
            if m:
                paths[int(m.group(1))] = os.path.join(d, fn)
        if not paths:
            messagebox.showwarning("タイル", "数字を含む png ファイルが見つかりませんでした")
            return
        self.tile_paths = paths
        self._tile_pil_cache.clear()
        self._tile_photo_cache.clear()
        self.tile_label.config(text=f"タイル: {len(paths)} 件 ({os.path.basename(d)})")
        self.redraw()

    def _tile_photo_for(self, hex_id, w_px, h_px):
        alpha = int(self.overlay_opacity.get() / 100.0 * 255)
        key = (hex_id, w_px, h_px, alpha)
        if key in self._tile_photo_cache:
            return self._tile_photo_cache[key]
        if hex_id not in self._tile_pil_cache:
            self._tile_pil_cache[hex_id] = Image.open(self.tile_paths[hex_id]).convert("RGBA")
        img = self._tile_pil_cache[hex_id].resize((max(1, w_px), max(1, h_px)), Image.LANCZOS)
        if alpha < 255:
            a = img.getchannel("A").point(lambda v: v * alpha // 255)
            img.putalpha(a)
        photo = ImageTk.PhotoImage(img)
        if len(self._tile_photo_cache) > 3000:
            self._tile_photo_cache.clear()
        self._tile_photo_cache[key] = photo
        return photo

    # ------------------------------------------------------------ 表示判定
    def road_visible(self, road):
        if road["name"] in self.indiv_roads:
            return True
        if not self.show_roads.get():
            return False
        return (len(road["path"]) >= self.road_min.get()
                and self.grade_vars[road_grade(road["name"])].get())

    def river_visible(self, river):
        if river["name"] in self.indiv_rivers:
            return True
        if not self.show_rivers.get():
            return False
        return len(river["path"]) >= self.river_min.get()

    def pop_threshold(self):
        s = self.pop_slider.get()
        if s <= 0:
            return 0
        return int(round(10 ** (s / 100.0 * math.log10(6_000_000))))

    def town_visible(self, town):
        """town はヘックス単位のグループ (人口は合算値)"""
        if town["jiscode"] in self.indiv_towns:
            return True
        if not self.show_towns.get():
            return False
        return (town.get("population") or 0) >= self.pop_threshold()

    def roads_to_draw(self):
        return [(i, r) for i, r in enumerate(self.data["roads"]) if self.road_visible(r)] if self.data else []

    def rivers_to_draw(self):
        return [(i, r) for i, r in enumerate(self.data["rivers"]) if self.river_visible(r)] if self.data else []

    def visible_towns(self):
        return [g for g in self.town_groups if self.town_visible(g)]

    def extended_path(self, kind, entry, idx=None):
        """端点が表示中の別系統の経路ヘックスに隣接していれば、そのヘックスまで延長した経路 (描画用)。
        手動変更した線形には適用しない (元の描写を残さないため)"""
        if idx is not None and (kind, idx) in self._manual_backup:
            return list(entry["path"])
        path = list(entry["path"])
        drawn = getattr(self, "_drawn_hexes", {}).get(kind, set())
        if drawn and path:
            own = set(path)
            for nb in self.neighbors.get(path[0], []):
                if nb in drawn and nb not in own:
                    path.insert(0, nb)
                    break
            for nb in self.neighbors.get(path[-1], []):
                if nb in drawn and nb not in own:
                    path.append(nb)
                    break
        return path

    def _cross_connectors(self, kind, entries):
        """隣接しているのに線が引かれていない経路ヘックス同士を結ぶ接続線 (描画用)。
        entries は表示中の (index, entry) 一覧。戻り値: (hex_a, hex_b, 代表entry) のリスト。
        同じ路線ペアで接続候補が多い場合は並行路線とみなして結ばない (端点が絡む場合を除く)"""
        member = {}
        endpoints = {}
        segs = set()
        for idx, e in entries:
            p = e["path"]
            for h in p:
                member.setdefault(h, []).append((idx, e))
            if p:
                endpoints.setdefault(p[0], set()).add(idx)
                endpoints.setdefault(p[-1], set()).add(idx)
            for a, b in zip(p, p[1:]):
                segs.add(frozenset((a, b)))
            ext = self.extended_path(kind, e, idx)
            for a, b in zip(ext, ext[1:]):
                segs.add(frozenset((a, b)))

        def rep_hex(h):
            cands = member.get(h, [])
            for idx, e in cands:
                if idx in endpoints.get(h, set()):
                    return idx, e
            return cands[0] if cands else (None, None)

        groups = {}
        for a in member:
            for b in self.neighbors.get(a, []):
                if b <= a or b not in member:
                    continue
                if frozenset((a, b)) in segs:
                    continue
                ia, ea = rep_hex(a)
                ib, eb = rep_hex(b)
                if ia is None or ib is None or ia == ib:
                    continue
                key = (min(ia, ib), max(ia, ib))
                groups.setdefault(key, []).append((a, b, ia, ea, ib, eb))
        out = []
        for lst in groups.values():
            for (a, b, ia, ea, ib, eb) in lst:
                a_end = ia in endpoints.get(a, set())
                b_end = ib in endpoints.get(b, set())
                if len(lst) <= 2 or a_end or b_end:
                    out.append((a, b, ea if a_end else (eb if b_end else ea)))
        return out

    def line_points(self, kind, idx, entry):
        """線形の表示点列: ヘックス中心と接続パターン (辺の中点) で描く"""
        return path_render_points(self.extended_path(kind, entry, idx), self.hex_by_id)

    def line_centers(self, entry):
        return [(self.hex_by_id[h]["center_x"], self.hex_by_id[h]["center_y"])
                for h in entry["path"] if h in self.hex_by_id]

    # ------------------------------------------------------------ 描画
    def fit_view(self):
        if not self.data:
            return
        w = max(self.canvas.winfo_width(), 400)
        h = max(self.canvas.winfo_height(), 400)
        self.base_scale = min(w / self.map_span[0], h / self.map_span[1])
        self.zoom = 1.0
        self.ox = self.oy = 10.0
        self.redraw()

    def set_zoom(self, z):
        self.zoom = min(max(z, 0.2), 12.0)
        self.redraw()

    def pan_by(self, dx, dy):
        self.ox += dx
        self.oy += dy
        self.redraw()

    def to_screen(self, x, y):
        s = self.base_scale * self.zoom
        return ((x - self.min_x) * s + self.ox, (self.max_y - y) * s + self.oy)

    def to_world(self, px, py):
        s = self.base_scale * self.zoom
        return ((px - self.ox) / s + self.min_x, self.max_y - (py - self.oy) / s)

    def redraw(self):
        c = self.canvas
        c.delete("all")
        if not self.data:
            self.status.config(text="hex.json を開いてください (同じフォルダにあれば自動で読みます)")
            return
        s = self.base_scale * self.zoom
        r_px = HEX_R * s
        # 不透明度が 100% 未満のレイヤーは PIL で本物の透過として描く (白い跡を残さない)
        vw0, vh0 = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        a_hex, a_lines, a_towns = self.opacity_hex.get(), self.opacity_lines.get(), self.opacity_towns.get()
        pil_under = pil_over = None
        dr_under = dr_over = None
        if HAS_PIL and a_hex < 100:
            pil_under = Image.new("RGBA", (vw0, vh0), (0, 0, 0, 0))
            dr_under = ImageDraw.Draw(pil_under)
        chars_pil = bool(HAS_PIL and a_hex < 100 and self.show_terrain_char.get() and r_px >= 11)
        if HAS_PIL and (a_lines < 100 or a_towns < 100 or chars_pil):
            pil_over = Image.new("RGBA", (vw0, vh0), (0, 0, 0, 0))
            dr_over = ImageDraw.Draw(pil_over)
        self._pil_over = pil_over
        # ヘックス
        for hx in self.data["hexes"]:
            pts = []
            for (cx, cy) in hex_corners(hx["center_x"], hx["center_y"]):
                pts.extend(self.to_screen(cx, cy))
            outline = "#666666" if r_px >= 6 else ""
            if dr_under is not None:
                poly = [(pts[i], pts[i + 1]) for i in range(0, len(pts), 2)]
                dr_under.polygon(poly, fill=rgba(TERRAINS[hx["terrain"]]["color"], a_hex))
                if outline:
                    dr_under.line(poly + [poly[0]], fill=(102, 102, 102, 255), width=1)
            else:
                c.create_polygon(pts, fill=blend(TERRAINS[hx["terrain"]]["color"], a_hex),
                                 outline=outline)
        if pil_under is not None:
            self._under_photo = ImageTk.PhotoImage(pil_under)
            c.create_image(0, 0, image=self._under_photo, anchor="nw")
            # ヘックス枠は透過に関係なく常に表示する
            for hx in self.data["hexes"]:
                pts = []
                for (cx, cy) in hex_corners(hx["center_x"], hx["center_y"]):
                    pts.extend(self.to_screen(cx, cy))
                if r_px >= 6:
                    c.create_polygon(pts, fill="", outline="#666666")
        # 補助画像タイル (ヘックスの上、線・市町村の下)。拡大縮小・移動に追従
        if self.tile_paths and self.show_overlay.get():
            vw, vh = self.canvas.winfo_width(), self.canvas.winfo_height()
            tw, th = int(2 * HEX_R * s), int(2 * 2500.0 * s)
            if tw > 2 and th > 2:
                for hx in self.data["hexes"]:
                    if hx["id"] not in self.tile_paths:
                        continue
                    sx, sy = self.to_screen(hx["center_x"], hx["center_y"])
                    if sx + tw / 2 < 0 or sy + th / 2 < 0 or sx - tw / 2 > vw or sy - th / 2 > vh:
                        continue  # 画面外は描かない
                    photo = self._tile_photo_for(hx["id"], tw, th)
                    c.create_image(sx - tw / 2, sy - th / 2, image=photo, anchor="nw")
        # 地形の文字と選択ヘックス
        if self.show_terrain_char.get() and r_px >= 11:
            for hx in self.data["hexes"]:
                sx, sy = self.to_screen(hx["center_x"], hx["center_y"])
                if dr_over is not None and a_hex < 100:
                    dr_over.text((sx, sy), TERRAINS[hx["terrain"]]["char"],
                                 font=self._pil_font(r_px * 0.55), fill=rgba("#444444", a_hex), anchor="mm")
                else:
                    c.create_text(sx, sy, text=TERRAINS[hx["terrain"]]["char"],
                                  font=("Meiryo", max(6, int(r_px * 0.55))),
                                  fill=blend("#444444", a_hex))
        if self.selected_hex in self.hex_by_id:
            hx = self.hex_by_id[self.selected_hex]
            pts = []
            for (cx, cy) in hex_corners(hx["center_x"], hx["center_y"]):
                pts.extend(self.to_screen(cx, cy))
            c.create_polygon(pts, fill="", outline="#ff0000", width=2)
        # 表示中の経路ヘックス集合 (系統をまたぐ描画接続に使う)
        self._drawn_hexes = {
            "road": set().union(*[set(r["path"]) for r in self.data["roads"] if self.road_visible(r)]) if self.data else set(),
            "river": set().union(*[set(r["path"]) for r in self.data["rivers"] if self.river_visible(r)]) if self.data else set(),
        }
        # 都市のあるヘックス (道路を描かない対象)
        town_hexes = {g["hex_id"] for g in self.visible_towns()}
        # 河川: ヘックス単位で描き、水・沼ヘックスの内側は描かない
        rivers = self.rivers_to_draw()
        river_color = blend(RIVER_STYLE["color"], a_lines)
        river_w = max(1, int(r_px * RIVER_STYLE["wf"]))
        lines_pil = dr_over is not None and a_lines < 100
        for i, rv in rivers:
            path = self.extended_path("river", rv, i)
            centers = []
            for hid in path:
                hx = self.hex_by_id.get(hid)
                centers.append((hx["center_x"], hx["center_y"]) if hx else None)
            for k, hid in enumerate(path):
                hx = self.hex_by_id.get(hid)
                if hx is None or centers[k] is None:
                    continue
                if hx["terrain"] in ("water", "marsh"):
                    continue  # 水・沼ヘックス内には河川を描かない
                if hid in town_hexes:
                    continue  # 都市のあるヘックス内には河川を描かない
                cpt = centers[k]
                entry = cpt if k == 0 or centers[k - 1] is None else (
                    (centers[k - 1][0] + cpt[0]) / 2, (centers[k - 1][1] + cpt[1]) / 2)
                exit_ = cpt if k == len(path) - 1 or centers[k + 1] is None else (
                    (cpt[0] + centers[k + 1][0]) / 2, (cpt[1] + centers[k + 1][1]) / 2)
                scr = [self.to_screen(*p) for p in (entry, cpt, exit_)]
                if lines_pil:
                    dr_over.line(scr, fill=rgba(RIVER_STYLE["color"], a_lines), width=river_w, joint="curve")
                else:
                    pts = []
                    for p in scr:
                        pts.extend(p)
                    c.create_line(pts, fill=river_color, width=river_w)
        # 河川の系統間接続 (隣接しているのに線が無い箇所を中心同士で結ぶ)
        for (ha, hb, _e) in self._cross_connectors("river", rivers):
            hxa, hxb = self.hex_by_id[ha], self.hex_by_id[hb]
            if hxa["terrain"] in ("water", "marsh") or hxb["terrain"] in ("water", "marsh"):
                continue
            if ha in town_hexes or hb in town_hexes:
                continue
            scr = [self.to_screen(hxa["center_x"], hxa["center_y"]),
                   self.to_screen(hxb["center_x"], hxb["center_y"])]
            if lines_pil:
                dr_over.line(scr, fill=rgba(RIVER_STYLE["color"], a_lines), width=river_w, joint="curve")
            else:
                pts = []
                for p in scr:
                    pts.extend(p)
                c.create_line(pts, fill=river_color, width=river_w)
        # 道路: ヘックス単位で描き、都市のあるヘックスの内側は描かない (隣接ヘックスは辺まで描く)
        roads = self.roads_to_draw()
        for i, rd in roads:
            st = ROAD_STYLE[road_grade(rd["name"])]
            w = max(1, int(r_px * st["wf"]))
            path = self.extended_path("road", rd, i)
            centers = []
            for hid in path:
                hx = self.hex_by_id.get(hid)
                centers.append((hx["center_x"], hx["center_y"]) if hx else None)
            for k, hid in enumerate(path):
                if hid in town_hexes:
                    continue  # 都市のあるヘックス内には道路を描かない
                if centers[k] is None:
                    continue
                cpt = centers[k]
                entry_p = cpt if k == 0 or centers[k - 1] is None else (
                    (centers[k - 1][0] + cpt[0]) / 2, (centers[k - 1][1] + cpt[1]) / 2)
                exit_p = cpt if k == len(path) - 1 or centers[k + 1] is None else (
                    (cpt[0] + centers[k + 1][0]) / 2, (cpt[1] + centers[k + 1][1]) / 2)
                scr = [self.to_screen(*p) for p in (entry_p, cpt, exit_p)]
                if lines_pil:
                    dr_over.line(scr, fill=rgba(st["color"], a_lines), width=w, joint="curve")
                else:
                    pts = []
                    for p in scr:
                        pts.extend(p)
                    c.create_line(pts, fill=blend(st["color"], a_lines), width=w)
        # 道路の系統間接続 (隣接しているのに線が無い箇所を中心同士で結ぶ)
        for (ha, hb, se_) in self._cross_connectors("road", roads):
            if ha in town_hexes or hb in town_hexes:
                continue
            st = ROAD_STYLE[road_grade(se_["name"])]
            w = max(1, int(r_px * st["wf"]))
            hxa, hxb = self.hex_by_id[ha], self.hex_by_id[hb]
            scr = [self.to_screen(hxa["center_x"], hxa["center_y"]),
                   self.to_screen(hxb["center_x"], hxb["center_y"])]
            if lines_pil:
                dr_over.line(scr, fill=rgba(st["color"], a_lines), width=w, joint="curve")
            else:
                pts = []
                for p in scr:
                    pts.extend(p)
                c.create_line(pts, fill=blend(st["color"], a_lines), width=w)
        # 市町村: 都市アイコンを、その市町村が含まれるヘックスの中央に表示
        towns = self.visible_towns()
        towns_pil = dr_over is not None and a_towns < 100
        if pil_over is not None and not towns_pil:
            # 道路河川などの透過レイヤーをここで合成 (市町村は Tk で上に描く)
            self._over_photo = ImageTk.PhotoImage(pil_over)
            c.create_image(0, 0, image=self._over_photo, anchor="nw")
        for g in towns:
            hx = self.hex_by_id[g["hex_id"]]
            sx, sy = self.to_screen(hx["center_x"], hx["center_y"])
            if towns_pil:
                self._draw_city_icon_pil(dr_over, sx, sy, r_px, a_towns)
                if self.show_town_names.get() and r_px >= 8:
                    dr_over.text((sx + r_px * 0.75, sy), g["name"],
                                 font=self._pil_font(r_px * 0.5), fill=rgba("#7b1010", a_towns), anchor="lm")
            else:
                self._draw_city_icon(sx, sy, r_px)
                if self.show_town_names.get() and r_px >= 8:
                    c.create_text(sx + r_px * 0.75, sy, text=g["name"], anchor="w",
                                  font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                                  fill=blend("#7b1010", a_towns))
        if pil_over is not None and towns_pil:
            self._over_photo = ImageTk.PhotoImage(pil_over)
            c.create_image(0, 0, image=self._over_photo, anchor="nw")
        # 選択中の線形 (線形編集モード): ハンドル表示
        if self.mode.get() == "line" and self.selected_line:
            kind, idx = self.selected_line
            entry = self.data["roads" if kind == "road" else "rivers"][idx]
            pts = self.line_points(kind, idx, entry)
            flat = []
            for (x, y) in pts:
                flat.extend(self.to_screen(x, y))
            if len(flat) >= 4:
                c.create_line(flat, fill="#ff00aa", width=2)
            centers = self.line_centers(entry)
            for (x, y) in centers:
                sx, sy = self.to_screen(x, y)
                c.create_rectangle(sx - 4, sy - 4, sx + 4, sy + 4,
                                   fill="white", outline="#ff00aa", width=2)
            if self._drag_point and self._drag_xy:
                _, _, pi = self._drag_point
                dx, dy = self._drag_xy
                for nb_i in (pi - 1, pi + 1):
                    if 0 <= nb_i < len(centers):
                        sx, sy = self.to_screen(*centers[nb_i])
                        c.create_line(sx, sy, dx, dy, fill="#ff00aa", dash=(4, 3), width=2)
                c.create_rectangle(dx - 5, dy - 5, dx + 5, dy + 5,
                                   fill="#ff00aa", outline="white", width=2)
        # ラベル類
        self.road_min_label.config(
            text=f"{self.road_min.get()} ヘックス以上 (表示 {len(roads)} / 全 {len(self.data['roads'])} 件)")
        self.river_min_label.config(
            text=f"{self.river_min.get()} ヘックス以上 (表示 {len(rivers)} / 全 {len(self.data['rivers'])} 件)")
        thr = self.pop_threshold()
        self.pop_count_label.config(
            text=f"下限 {thr:,} 人 (表示 {len(towns)} / マップ内 {len(self.town_groups)} ヘックス)")
        if self.pop_entry.get().strip() != str(thr):
            self.pop_entry.delete(0, "end"); self.pop_entry.insert(0, str(thr))
        cnt = {}
        for hx in self.data["hexes"]:
            cnt[hx["terrain"]] = cnt.get(hx["terrain"], 0) + 1
        self.status.config(text="地形: " + " / ".join(
            f"{TERRAINS[k]['jp']} {v}" for k, v in sorted(cnt.items()))
            + f" / 道路 {len(self.data['roads'])} 件・河川 {len(self.data['rivers'])} 件")

    def _pil_font(self, size):
        size = max(8, int(size))
        if size in self._font_cache:
            return self._font_cache[size]
        font = None
        for p in (r"C:\Windows\Fonts\meiryo.ttc", r"C:\Windows\Fonts\msgothic.ttc",
                  r"C:\Windows\Fonts\YuGothM.ttc",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            if os.path.exists(p):
                try:
                    font = ImageFont.truetype(p, size)
                    break
                except Exception:
                    pass
        if font is None:
            try:
                font = ImageFont.load_default(size)
            except Exception:
                font = ImageFont.load_default()
        self._font_cache[size] = font
        return font

    def _draw_city_icon_pil(self, dr, sx, sy, r_px, alpha):
        """都市アイコン (ビル群) を PIL レイヤーに描く (本物の透過用)"""
        u = max(3.0, r_px * 0.42)
        base = sy + u * 0.85
        color = rgba("#33475b", alpha)
        win = rgba("#ffd94d", alpha)
        for (dx, w, h) in ((-0.95, 0.62, 1.05), (-0.28, 0.72, 1.55), (0.52, 0.58, 0.9)):
            x1, x2 = sx + dx * u, sx + (dx + w) * u
            y1 = base - h * u
            dr.rectangle([x1, y1, x2, base], fill=color)
            if u >= 7:
                wy = y1 + u * 0.18
                while wy < base - u * 0.12:
                    for wx in (x1 + u * 0.16, x1 + u * 0.38):
                        if wx < x2 - 1:
                            dr.rectangle([wx, wy, wx + 1.6, wy + 1.6], fill=win)
                    wy += max(2, int(u * 0.3))
        dr.line([sx - 1.15 * u, base, sx + 1.25 * u, base], fill=color, width=max(1, int(u * 0.14)))

    def _draw_city_icon(self, sx, sy, r_px):
        """都市アイコン (ビル群) を (sx, sy) 中心に描く"""
        c = self.canvas
        u = max(3.0, r_px * 0.42)          # アイコンの基準サイズ
        base = sy + u * 0.85
        color = blend("#33475b", self.opacity_towns.get())
        win_color = blend("#ffd94d", self.opacity_towns.get())
        # 3棟のビル (左・中央(高)・右)
        for (dx, w, h) in ((-0.95, 0.62, 1.05), (-0.28, 0.72, 1.55), (0.52, 0.58, 0.9)):
            x1, x2 = sx + dx * u, sx + (dx + w) * u
            y1 = base - h * u
            c.create_rectangle(x1, y1, x2, base, fill=color, outline="")
            if u >= 7:  # 窓
                for wy in range(int(y1 + u * 0.18), int(base - u * 0.12), max(2, int(u * 0.3))):
                    for wx in (x1 + u * 0.16, x1 + u * 0.38):
                        if wx < x2 - 1:
                            c.create_rectangle(wx, wy, wx + 1.6, wy + 1.6, fill=win_color, outline="")
        c.create_line(sx - 1.15 * u, base, sx + 1.25 * u, base, fill=color, width=max(1, int(u * 0.14)))

    def apply_pop_entry(self):
        try:
            thr = int(self.pop_entry.get().replace(",", "").strip() or 0)
        except ValueError:
            messagebox.showwarning("人口の下限", "数字で入力してください")
            return
        if thr <= 0:
            self.pop_slider.set(0)
        else:
            self.pop_slider.set(min(100.0, math.log10(thr) / math.log10(6_000_000) * 100.0))
        self.redraw()

    # ------------------------------------------------------------ 操作
    def hex_at(self, px, py):
        x, y = self.to_world(px, py)
        hid = find_hex_id(x, y, self.data["hexes"])
        if hid is not None:
            return hid
        best, bd = None, None
        for hx in self.data["hexes"]:
            d = (hx["center_x"] - x) ** 2 + (hx["center_y"] - y) ** 2
            if bd is None or d < bd:
                best, bd = hx["id"], d
        return best if bd is not None and bd <= HEX_R ** 2 else None

    def on_rpan_start(self, e):
        self._rpan_start = (e.x, e.y, self.ox, self.oy)

    def on_rpan_drag(self, e):
        if self._rpan_start:
            x0, y0, ox0, oy0 = self._rpan_start
            self.ox, self.oy = ox0 + (e.x - x0), oy0 + (e.y - y0)
            self.redraw()

    def on_click(self, e):
        if not self.data:
            return
        mode = self.mode.get()
        if mode == "pan":
            self._pan_start = (e.x, e.y, self.ox, self.oy)
            return
        if mode == "line":
            self._line_click(e)
            return
        hid = self.hex_at(e.x, e.y)
        if hid is None:
            return
        if mode == "paint":
            self._paint(hid)
        else:
            self.selected_hex = hid
            self._show_info(hid)
            self.redraw()

    def on_drag(self, e):
        if not self.data:
            return
        mode = self.mode.get()
        if mode == "pan" and self._pan_start:
            x0, y0, ox0, oy0 = self._pan_start
            self.ox, self.oy = ox0 + (e.x - x0), oy0 + (e.y - y0)
            self.redraw()
        elif mode == "paint":
            hid = self.hex_at(e.x, e.y)
            if hid is not None and hid != self._last_paint_id:
                self._paint(hid)
        elif mode == "line" and self._drag_point:
            self._drag_xy = (e.x, e.y)
            self.redraw()

    def on_release(self, e):
        self._last_paint_id = None
        self._pan_start = None
        if self._drag_point and self.data:
            kind, idx, pi = self._drag_point
            entry = self.data["roads" if kind == "road" else "rivers"][idx]
            path = entry["path"]
            new_hex = self.hex_at(e.x, e.y)

            def backup():
                if (kind, idx) not in self._manual_backup:
                    self._manual_backup[(kind, idx)] = list(path)

            def cleanup():
                # 削除・移動で生じた連続重複を取り除く
                i = 1
                while i < len(path):
                    if path[i] == path[i - 1]:
                        del path[i]
                    else:
                        i += 1

            if new_hex is not None and new_hex == path[pi]:
                # 同じヘックスで離した = クリックとみなし、その経路点を削除する
                if len(path) > 2:
                    backup()
                    del path[pi]
                    cleanup()
                    self._show_line_info(kind, idx)
            elif new_hex is not None and new_hex in path:
                occ = [j for j, h in enumerate(path) if h == new_hex and j != pi]
                pj = min(occ, key=lambda j: abs(j - pi))
                if pj == pi - 1 or pj == pi + 1:
                    # 隣の点の上へ落とした場合は、その点を削除して直線的につなぐ
                    if len(path) > 2:
                        backup()
                        del path[pi]
                        cleanup()
                        self._show_line_info(kind, idx)
                else:
                    # 既に経路にあるヘックスへ落とした場合は、元の出現を消して移動する
                    backup()
                    del path[pj]
                    if pj < pi:
                        pi -= 1
                    path[pi] = new_hex
                    cleanup()
                    self._show_line_info(kind, idx)
            elif new_hex is not None:
                backup()
                path[pi] = new_hex
                cleanup()
                self._show_line_info(kind, idx)
            self._drag_point = None
            self._drag_xy = None
            self.redraw()

    def on_wheel(self, e):
        self.set_zoom(self.zoom * (1.1 if e.delta > 0 else 0.9))

    def _paint(self, hid):
        self._last_paint_id = hid
        self.hex_by_id[hid]["terrain"] = self.paint_terrain.get()
        self.selected_hex = hid
        self._show_info(hid)
        self.redraw()

    def _show_info(self, hid):
        hx = self.hex_by_id[hid]
        towns = [g for g in self.town_groups if g["hex_id"] == hid]
        lines = [
            f"ヘックス id={hx['id']}  row={hx['row']}  col={hx['col']}",
            f"地形: {TERRAINS[hx['terrain']]['jp']} ({hx['terrain']})",
            f"road_score={hx.get('road_score')}  river_score={hx.get('river_score')}",
            f"中心座標: {hx['center_x']:.1f}, {hx['center_y']:.1f} (EPSG:3857)",
        ]
        if towns:
            for g in towns:
                mem = "、".join(f"{m['name']} {(m.get('population') or 0):,}人" for m in g["members"])
                lines.append(f"市町村: {g['name']} (合算 {g['population']:,}人) [{mem}]")
        roads = [r["name"] for r in self.data["roads"] if hid in r["path"]]
        if roads:
            lines.append("通過する道路: " + "、".join(sorted(set(roads))))
        rivers = [r["name"] for r in self.data["rivers"] if hid in r["path"]]
        if rivers:
            lines.append("通過する河川: " + "、".join(sorted(set(rivers))))
        self.info.delete("1.0", "end")
        self.info.insert("1.0", "\n".join(lines))

    # ------------------------------------------------------------ 線形編集
    def _line_click(self, e):
        # 0) 選択中線形の点を掴んだ場合はドラッグ開始 (点を別ヘックスへ移す)
        if self.selected_line:
            kind, idx = self.selected_line
            entry = self.data["roads" if kind == "road" else "rivers"][idx]
            centers = self.line_centers(entry)
            cands = []
            for pi, (x, y) in enumerate(centers):
                sx, sy = self.to_screen(x, y)
                d = math.hypot(e.x - sx, e.y - sy)
                if d < 14.0:
                    cands.append((d, pi))
            best_pi = None
            if cands:
                dmin = min(d for d, _pi in cands)
                near = [pi for d, pi in cands if d <= dmin + 0.5]
                # 同じヘックスが複数回出てくる場合は、先端側の点を優先して掴む
                if len(centers) - 1 in near:
                    best_pi = len(centers) - 1
                elif 0 in near:
                    best_pi = 0
                else:
                    best_pi = max(near)
            if best_pi is not None:
                self._drag_point = (kind, idx, best_pi)
                self._drag_xy = (e.x, e.y)
                return
        # 1) 線の近くをクリックした場合は、常にその線を選択する (編集より優先)
        best, bd = None, 14.0
        for kind, entries in (("road", self.roads_to_draw()), ("river", self.rivers_to_draw())):
            for idx, entry in entries:
                pts = [self.to_screen(x, y) for (x, y) in self.line_points(kind, idx, entry)]
                for i in range(len(pts) - 1):
                    d = dist_point_segment(e.x, e.y, *pts[i], *pts[i + 1])
                    if d < bd:
                        best, bd = (kind, idx), d
        if best:
            self.selected_line = best
            self._show_line_info(*best)
            self.redraw()
            return
        # 2) 線から離れたクリック: 選択中の線形の経路ヘックスを追加/削除する
        if self.selected_line:
            hid = self.hex_at(e.x, e.y)
            if hid is None:
                return
            kind, idx = self.selected_line
            entry = self.data["roads" if kind == "road" else "rivers"][idx]
            path = entry["path"]
            near = any(hid == h or hid in self.neighbors.get(h, []) for h in path)
            if not near:
                return
            if (kind, idx) not in self._manual_backup:
                self._manual_backup[(kind, idx)] = list(path)
            if hid in path:
                if len(path) > 2:
                    path.remove(hid)
            else:
                best_pos, best_len = len(path), None
                for pos in range(0, len(path) + 1):
                    cand = path[:pos] + [hid] + path[pos:]
                    L = sum(self._hex_dist(cand[i], cand[i + 1]) for i in range(len(cand) - 1))
                    if best_len is None or L < best_len:
                        best_pos, best_len = pos, L
                path.insert(best_pos, hid)
            self._show_line_info(kind, idx)
            self.redraw()

    def _hex_dist(self, a, b):
        A, B = self.hex_by_id[a], self.hex_by_id[b]
        return math.hypot(A["center_x"] - B["center_x"], A["center_y"] - B["center_y"])

    def _show_line_info(self, kind, idx):
        entry = self.data["roads" if kind == "road" else "rivers"][idx]
        self.info.delete("1.0", "end")
        self.info.insert("1.0", f"線形を選択: {'道路' if kind == 'road' else '河川'}「{entry['name']}」"
                                f" (経路 {len(entry['path'])} ヘックス)\n"
                                "白い点をドラッグ: その経路点を別ヘックスへ移動 (経路にあるヘックスへも移動可)\n"
                                "白い点をクリック、または隣の点の上へドラッグ: その経路点を削除して直線的につなぐ\n"
                                "ヘックスをクリック: 経路に追加 / 経路上のヘックスは削除")

    def reset_selected_line(self):
        if not self.selected_line:
            return
        kind, idx = self.selected_line
        if (kind, idx) in self._manual_backup:
            self.data["roads" if kind == "road" else "rivers"][idx]["path"] = \
                self._manual_backup.pop((kind, idx))
            self.redraw()

    def reset_all_lines(self):
        if not self._orig_paths:
            return
        import copy as _copy
        self.data["roads"] = _copy.deepcopy(self._orig_paths["roads"])
        self.data["rivers"] = _copy.deepcopy(self._orig_paths["rivers"])
        self._manual_backup.clear()
        self.selected_line = None
        self.correct_label.config(text="")
        self.redraw()

    # ------------------------------------------------------------ 線形の自動補正
    def auto_correct_lines(self):
        """ヘックス間接続のみを補正: パス内の隙間補完 + 同名セグメントの結合。
        ヘックス単位でズレていない線形はそのままにする"""
        if not self.data:
            return
        before_r = len(self.data["roads"])
        before_k = sum(1 for r in self.data["roads"] if "国道" in r["name"])
        self.data["roads"], sr = correct_connections(self.data["roads"], self.neighbors)
        self.data["rivers"], sv = correct_connections(self.data["rivers"], self.neighbors)
        after_k = sum(1 for r in self.data["roads"] if "国道" in r["name"])
        self._manual_backup.clear()
        self.selected_line = None
        self.correct_label.config(
            text=f"補正完了: 道路 {before_r}→{len(self.data['roads'])} 件 "
                 f"(結合 {sr['merges']}・隙間補完 {sr['fills']}・T字接続 {sr['tjoins']}・重複除去 {sr['dupes']}) / "
                 f"河川 (結合 {sv['merges']}・隙間補完 {sv['fills']}・T字接続 {sv['tjoins']}・重複除去 {sv['dupes']}) / "
                 f"国道 {before_k}→{after_k} 件")
        self.redraw()

    # ------------------------------------------------------------ タイル解析で道路追加
    def detect_roads_from_tiles(self):
        """各ヘックスのタイル画像を解析し、道があるのに roads.path に無いヘックスを追加する。
        国道 (赤線) とその他道路 (黄線) を別々に判定し、未収録ヘックスの連結成分を
        1本の経路として追加する (名前は隣接する既存路線から推定、無ければ「(画像検出)」)。
        1ヘックスだけの成分は、隣接する既存経路へ挿入する"""
        if not self.data:
            return
        if not self.tile_paths:
            messagebox.showinfo("タイル解析", "先に「タイル画像」タブで地理院地図のヘックスタイルフォルダを指定してください")
            return
        if not (HAS_PIL and HAS_NP):
            messagebox.showerror("タイル解析", "Pillow と numpy が必要です。hexmap と同じ Python 環境で実行してください")
            return
        det_k, det_o = set(), set()
        items = sorted(self.tile_paths.items())
        for n, (hid, p) in enumerate(items):
            if hid not in self.hex_by_id:
                continue
            if n % 200 == 0:
                self.detect_label.config(text=f"解析中… {n}/{len(items)}")
                self.update()
            try:
                img = Image.open(p)
            except Exception:
                continue
            k, o = analyze_tile_roads(img)
            if k:
                det_k.add(hid)
            if o:
                det_o.add(hid)
        kokudo_hex = set()
        all_hex = set()
        for e in self.data["roads"]:
            all_hex.update(e["path"])
            if "国道" in e["name"]:
                kokudo_hex.update(e["path"])
        added_entries = []
        added_hexes = 0
        inserted_hexes = 0
        kokudo_entries = [e for e in self.data["roads"] if "国道" in e["name"]]
        other_entries = [e for e in self.data["roads"] if "国道" not in e["name"]]
        jobs = [
            (det_k - kokudo_hex, kokudo_entries, "国道（画像検出）"),
            (det_o - all_hex - det_k, other_entries, "道路（画像検出）"),
        ]
        from collections import Counter
        for missing, class_entries, fallback in jobs:
            named_sets = [(e["name"], set(e["path"])) for e in class_entries]
            for comp in components_of(missing, self.neighbors):
                if len(comp) == 1:
                    h = comp[0]
                    cands = [e for e in class_entries
                             if any(nb in e["path"] for nb in self.neighbors.get(h, []))]
                    if not cands:
                        # 同じ区分の経路が隣接しない場合は、区分を問わず隣接経路へ挿入する
                        cands = [e for e in self.data["roads"]
                                 if any(nb in e["path"] for nb in self.neighbors.get(h, []))]
                    if not cands:
                        continue
                    best_e, best_pos, best_len = None, None, None
                    for e in cands:
                        path = e["path"]
                        for pos in range(0, len(path) + 1):
                            cand = path[:pos] + [h] + path[pos:]
                            L = sum(self._hex_dist(cand[i], cand[i + 1]) for i in range(len(cand) - 1))
                            if best_len is None or L < best_len:
                                best_e, best_pos, best_len = e, pos, L
                    best_e["path"].insert(best_pos, h)
                    inserted_hexes += 1
                    added_hexes += 1
                    added_entries.append(best_e["name"])
                    continue
                cnt = Counter()
                comp_set = set(comp)
                for h in comp:
                    for nb in self.neighbors.get(h, []):
                        if nb not in comp_set:
                            for name, hexset in named_sets:
                                if nb in hexset:
                                    cnt[name] += 1
                name = cnt.most_common(1)[0][0] if cnt else fallback
                walk = walk_component(comp, self.neighbors)
                self.data["roads"].append({"name": name, "path": walk})
                added_entries.append(name)
                added_hexes += len(comp)
        new_routes = len(added_entries) - inserted_hexes
        self.detect_label.config(
            text=f"検出: 国道のあるヘックス {len(det_k)} / その他道路 {len(det_o)}\n"
                 f"追加: {added_hexes} ヘックス (新規経路 {new_routes} 本・既存経路への挿入 {inserted_hexes} 件)"
                 + (f" ({', '.join(sorted(set(added_entries)))})" if added_entries else "")
                 + ("\n※検出が 0 の場合は、標高画像のタイルではなく地理院地図のタイルフォルダか確認してください"
                    if not det_k and not det_o else
                    "\n※続けて「ヘックス間接続を自動補正」を押すと、同名セグメントと結合できます"))
        self.redraw()

    # ------------------------------------------------------------ 個別追加
    def _update_indiv_labels(self):
        self.indiv_road_label.config(text=f"個別追加: {len(self.indiv_roads)}件")
        self.indiv_river_label.config(text=f"個別追加: {len(self.indiv_rivers)}件")
        self.indiv_town_label.config(text=f"個別追加: {len(self.indiv_towns)}件")

    def pick_roads(self):
        if not self.data:
            return
        names = sorted({r["name"] for r in self.data["roads"]})
        items = [(n, f"{n} ({road_grade(n)})") for n in names]
        self._checklist("道路の個別追加", items, self.indiv_roads)

    def pick_rivers(self):
        if not self.data:
            return
        names = sorted({r["name"] for r in self.data["rivers"]})
        self._checklist("河川の個別追加", [(n, n) for n in names], self.indiv_rivers)

    def pick_towns(self):
        if not self.town_groups:
            messagebox.showinfo("市町村", "マップ範囲内の市町村がありません (town.json 読込後に有効)")
            return
        items = [(g["jiscode"],
                  f"{g['name']} (合算 {g['population']:,}人" + (f" / {len(g['members'])}件を集約)" if len(g["members"]) > 1 else ")"))
                 for g in self.town_groups]
        self._checklist("市町村の個別追加", items, self.indiv_towns)

    def _checklist(self, title, items, selected):
        win = tk.Toplevel(self)
        win.title(title)
        win.geometry("380x520")
        win.transient(self)
        ttk.Label(win, text="チェックした項目は、絞り込みに関係なく常に表示されます").pack(anchor="w", padx=8, pady=6)
        search = ttk.Entry(win)
        search.pack(fill="x", padx=8)
        outer = ttk.Frame(win); outer.pack(fill="both", expand=True, padx=8, pady=6)
        canvas = tk.Canvas(outer)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        inner = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        vars_ = {}

        def rebuild(*_):
            for w in inner.winfo_children():
                w.destroy()
            q = search.get().strip()
            for key, label in items:
                if q and q not in label:
                    continue
                if key not in vars_:
                    vars_[key] = tk.BooleanVar(value=key in selected)
                ttk.Checkbutton(inner, text=label, variable=vars_[key]).pack(anchor="w")
            inner.update_idletasks()
            canvas.configure(scrollregion=canvas.bbox("all"))

        search.bind("<KeyRelease>", rebuild)
        rebuild()
        btns = ttk.Frame(win); btns.pack(fill="x", padx=8, pady=6)
        ttk.Button(btns, text="全解除", command=lambda: [v.set(False) for v in vars_.values()]).pack(side="left")

        def ok():
            for key, v in vars_.items():
                if v.get():
                    selected.add(key)
                else:
                    selected.discard(key)
            win.destroy()
            self._update_indiv_labels()
            self.redraw()

        ttk.Button(btns, text="決定", command=ok).pack(side="right")
        ttk.Button(btns, text="キャンセル", command=win.destroy).pack(side="right", padx=(0, 6))

    # ------------------------------------------------------------ 保存
    def _export_entry(self, kind, idx, entry):
        out = dict(entry)
        out.pop("points", None)  # v3 では線形は path (ヘックス列) のみで表す
        return out

    def save_as(self):
        if not self.data:
            return
        p = filedialog.asksaveasfilename(defaultextension=".json",
                                         filetypes=[("JSON", "*.json")],
                                         title="編集結果を hex.json 形式で保存")
        if not p:
            return
        if self.save_visible_only.get():
            roads = [self._export_entry("road", i, r) for i, r in self.roads_to_draw()]
            rivers = [self._export_entry("river", i, r) for i, r in self.rivers_to_draw()]
        else:
            roads = [self._export_entry("road", i, r) for i, r in enumerate(self.data["roads"])]
            rivers = [self._export_entry("river", i, r) for i, r in enumerate(self.data["rivers"])]
        out = {
            "settings": self.data.get("settings", {}),
            "hexes": self.data["hexes"],
            "roads": roads,
            "rivers": rivers,
        }
        if self.save_towns.get():
            out["towns"] = [
                {"jiscode": g["jiscode"], "name": g["name"],
                 "population": g["population"], "hex_id": g["hex_id"],
                 "members": [m["jiscode"] for m in g["members"]]}
                for g in self.visible_towns()
            ]
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        messagebox.showinfo("保存", f"保存しました: {p}\n"
                            f"ヘックス {len(out['hexes'])} / 道路 {len(out['roads'])} / "
                            f"河川 {len(out['rivers'])} / 市町村 {len(out.get('towns', []))} / "
                            f"線形は経路ヘックス列 (path) で保存")


if __name__ == "__main__":
    HexEditor().mainloop()

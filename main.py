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
  6. 編集結果を .hexmap 形式で名前を付けて保存 (hex.json の内容 + マップ名・首都・初期資金。線形は path のヘックス列で保存)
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
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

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
    "fill":     {"jp": "fill", "color": "#cfcfcf", "char": ""},
}

# ゲーム側の仕様: マップは 128x128 = 16384 ヘックス固定 (CPU AI 最適化のため)
MAP_SIZE = 128
MAP_HEX_COUNT = MAP_SIZE * MAP_SIZE
GRADES = ["高速道路", "国道", "県道", "その他"]
# 線の描画スタイル: 太さはヘックス半径に対する比率 (v2で国道=従来の2倍, 他も同等に)
ROAD_STYLE = {
    "高速道路": {"color": "#00b057", "wf": 0.44},
    "国道":     {"color": "#d94f30", "wf": 0.44},
    "県道":     {"color": "#e0aa3e", "wf": 0.44},
    "その他":   {"color": "#ffffff", "wf": 0.44},
}
RIVER_STYLE = {"color": "#5b8fd6", "wf": 0.44}

# ヘックスの大きさはファイルごとに決める (set_geometry で更新される)。
# 既定値は従来の道央マップ相当 (縦間隔 5000m)。
HEX_R = 5000.0 / math.sqrt(3.0)
HEX_DX = HEX_R * 1.5            # 横の中心間隔 = 直径 x 0.75
HEX_DY = 5000.0                 # 縦の中心間隔 = 直径 x √3/2
HEX_SHIFT = HEX_DY / 2.0        # 奇数列の縦ずれ


def set_geometry(diameter):
    """ヘックス直径 (m) からジオメトリ定数を更新する"""
    global HEX_R, HEX_DX, HEX_DY, HEX_SHIFT
    HEX_R = diameter / 2.0
    HEX_DX = diameter * 0.75
    HEX_DY = diameter * math.sqrt(3.0) / 2.0
    HEX_SHIFT = HEX_DY / 2.0


def detect_diameter(hexes, settings=None):
    """中心座標の間隔からヘックス直径 (m) を実測する。
    実測できない場合は settings の hex_diameter_km、それも無ければ従来値"""
    by = {(h["row"], h["col"]): h for h in hexes}
    ds = []
    for (r, c), h in by.items():
        if (r, c + 1) in by:
            ds.append(abs(by[(r, c + 1)]["center_x"] - h["center_x"]) / 0.75)
        if (r + 1, c) in by:
            ds.append(abs(h["center_y"] - by[(r + 1, c)]["center_y"]) / (math.sqrt(3.0) / 2.0))
    if ds:
        ds.sort()
        return ds[len(ds) // 2]
    if settings and settings.get("hex_diameter_km"):
        return float(settings["hex_diameter_km"]) * 1000.0
    return 10000.0 / math.sqrt(3.0)


def hex_corners(cx, cy, r=None):
    if r is None:
        r = HEX_R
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


def poi_xy(entry):
    """拠点データ (pref/city/port/airport) の座標を EPSG:3857 で返す。
    epsg3857 があればそれを使い、無ければ lat/lon (または epsg4326)
    から Web メルカトル変換する。座標が無ければ None"""
    e = entry.get("epsg3857") or {}
    if e.get("x") is not None and e.get("y") is not None:
        return e["x"], e["y"]
    lat = entry.get("lat")
    lon = entry.get("lon")
    if lat is None or lon is None:
        g = entry.get("epsg4326") or {}
        lat, lon = g.get("lat"), g.get("long", g.get("lon"))
    if lat is None or lon is None:
        return None
    r = 6378137.0
    x = math.radians(lon) * r
    y = r * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return x, y


# 空港の種類の格付け (大きいほど規格が高い)。スライダーの下限以上を表示する
AIRPORT_RANK = {"空港": 6, "共用空港": 5, "自衛隊・米軍基地": 4,
                "民間飛行場": 3, "水上飛行場": 2, "グライダー場": 1,
                "ヘリポート": 0}
AIRPORT_RANK_LABEL = {6: "空港のみ", 5: "共用空港以上", 4: "自衛隊・米軍基地以上",
                      3: "民間飛行場以上", 2: "水上飛行場以上",
                      1: "グライダー場以上", 0: "全て (ヘリポート含む)"}

# 港の種別 (港湾法) の格付け (大きいほど格付けが高い)
PORT_RANK = {"国際戦略港湾": 5, "国際拠点港湾": 4, "重要港湾": 3,
             "地方港湾": 2, "56条港湾": 1}
PORT_RANK_LABEL = {5: "国際戦略港湾のみ", 4: "国際拠点港湾以上",
                   3: "重要港湾以上", 2: "地方港湾以上",
                   1: "全て (56条港湾含む)"}


def road_grade(name):
    """名前から等級を推定する (type の無い旧ファイル用)"""
    if "自動車道" in name or "高速道路" in name:
        return "高速道路"
    if "国道" in name:
        return "国道"
    if "道道" in name or "県道" in name or "府道" in name or "都道" in name:
        return "県道"
    return "その他"


# hexmap が出力する roads.type と等級の対応
ROAD_TYPE_GRADES = {
    "highway": "高速道路",
    "national": "国道",
    "prefectural": "県道",
}


def road_grade_of(road):
    """道路の等級を roads の type から決める。
    type の無い旧ファイルは名前から推定する"""
    if "type" in road:
        return ROAD_TYPE_GRADES.get(road["type"] or "", "その他")
    return road_grade(road["name"])


def rgba(color, alpha_pct):
    """'#rrggbb' と不透明度% から PIL 用 (r, g, b, a) を作る"""
    a = int(max(0.0, min(100.0, alpha_pct)) / 100.0 * 255)
    return (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16), a)


def blend(color, alpha_pct):
    """色を白と混ぜて不透明度を再現する (Tkinter には項目ごとの透過が無いため)"""
    a = max(0.0, min(100.0, alpha_pct)) / 100.0
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % tuple(int(round(v * a + 255 * (1 - a))) for v in (r, g, b))


def app_base_dir():
    """アプリの基準フォルダ。exe 化 (PyInstaller) 時は exe の場所、
    通常実行時はこのファイルの場所。data/ や newmap/ はここを基準に探す"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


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
def neighbor_offsets():
    return [(HEX_DX, HEX_SHIFT), (HEX_DX, -HEX_SHIFT),
            (-HEX_DX, HEX_SHIFT), (-HEX_DX, -HEX_SHIFT),
            (0.0, HEX_DY), (0.0, -HEX_DY)]


def fill_missing_hexes(data):
    """hexes が 16384 個に満たない場合、128x128 の欠けているマスを自動生成する。
    生成したヘックスは terrain="fill"、road_score / river_score は 0。
    中心座標は既存ヘックスの格子 (現在のジオメトリの間隔、奇数列は半間隔ずれる) から計算する。
    戻り値: 生成した個数"""
    hexes = data["hexes"]
    if len(hexes) >= MAP_HEX_COUNT:
        return 0
    have = {(h["row"], h["col"]) for h in hexes}
    if not hexes:
        return 0
    ref = next((h for h in hexes if h["row"] == 0 and h["col"] == 0), hexes[0])
    DX, DY = HEX_DX, HEX_DY
    x0 = ref["center_x"] - ref["col"] * DX
    y0 = ref["center_y"] + ref["row"] * DY + (HEX_SHIFT if ref["col"] % 2 == 1 else 0.0)
    next_id = max(h["id"] for h in hexes) + 1
    added = 0
    for row in range(MAP_SIZE):
        for col in range(MAP_SIZE):
            if (row, col) in have:
                continue
            hexes.append({
                "id": next_id, "row": row, "col": col,
                "center_x": x0 + col * DX,
                "center_y": y0 - row * DY - (HEX_SHIFT if col % 2 == 1 else 0.0),
                "terrain": "fill", "road_score": 0, "river_score": 0,
            })
            next_id += 1
            added += 1
    return added


def build_neighbors(hexes):
    """中心座標から隣接ヘックス (6方向) の対応表を作る {id: [id, ...]}"""
    pos = {(round(h["center_x"]), round(h["center_y"])): h["id"] for h in hexes}
    neighbors = {}
    for h in hexes:
        lst = []
        for dx, dy in neighbor_offsets():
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


# ------------------------------------------------------------ 道路の統合・直線化
def offset_to_cube(row, col):
    x = col
    z = row - (col - (col & 1)) // 2
    return (x, -x - z, z)


def cube_to_offset(x, y, z):
    return (z + (x - (x & 1)) // 2, x)


def _cube_round(x, y, z):
    rx, ry, rz = round(x), round(y), round(z)
    dx, dy, dz = abs(rx - x), abs(ry - y), abs(rz - z)
    if dx > dy and dx > dz:
        rx = -ry - rz
    elif dy > dz:
        ry = -rx - rz
    else:
        rz = -rx - ry
    return (rx, ry, rz)


def hex_line(a_rc, b_rc):
    """(row, col) の2点間を最も直線的に結ぶ (row, col) 列 (両端含む)"""
    ax, ay, az = offset_to_cube(*a_rc)
    bx, by, bz = offset_to_cube(*b_rc)
    n = max(abs(bx - ax), abs(by - ay), abs(bz - az))
    if n == 0:
        return [a_rc]
    out = []
    for i in range(n + 1):
        t = i / n
        rc = cube_to_offset(*_cube_round(ax + (bx - ax) * t,
                                         ay + (by - ay) * t,
                                         az + (bz - az) * t))
        if not out or out[-1] != rc:
            out.append(rc)
    return out


def thin_hex_set(hex_set, neighbors, protected=frozenset()):
    """連結を保ちながら削れるヘックスを繰り返し削り、1ヘックス幅の線にする。
    端点 (隣接1以下) は削らない。protected のヘックスは同じ周回では後に回す"""
    S = set(hex_set)

    def removable(h):
        ns = [n for n in neighbors.get(h, []) if n in S]
        # 1ヘックス幅の線 (端点・直線・角) は削らない。太い部分だけを対象にする。
        # 既存路線のヘックスは保護を強め、隣接4以上の深い部分でだけ削る
        if len(ns) <= (3 if h in protected else 2):
            return False
        ns_set = set(ns)
        seen = {ns[0]}
        stack = [ns[0]]
        while stack:
            u = stack.pop()
            for nb in neighbors.get(u, []):
                if nb in ns_set and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        return seen == ns_set

    changed = True
    while changed:
        changed = False
        for h in sorted(S, key=lambda v: (v in protected, v)):
            if h in S and removable(h):
                S.discard(h)
                changed = True
    return S


def build_segments(S, neighbors):
    """ヘックス集合を、端点・分岐点で区切った区間 (ヘックス列) に分割する"""
    deg = {h: sum(1 for n in neighbors.get(h, []) if n in S) for h in S}
    nodes = {h for h in S if deg[h] != 2}
    used = set()

    def edge(a, b):
        return (a, b) if a < b else (b, a)

    segments = []
    for node in sorted(nodes):
        for nb in neighbors.get(node, []):
            if nb not in S or edge(node, nb) in used:
                continue
            path = [node, nb]
            used.add(edge(node, nb))
            prev, cur = node, nb
            while cur not in nodes:
                nxts = [n for n in neighbors.get(cur, []) if n in S and n != prev]
                if not nxts:
                    break
                used.add(edge(cur, nxts[0]))
                path.append(nxts[0])
                prev, cur = cur, nxts[0]
            segments.append(path)
    for h in sorted(S):  # 端点も分岐も無い循環成分
        for nb in neighbors.get(h, []):
            if nb in S and edge(h, nb) not in used:
                path = [h, nb]
                used.add(edge(h, nb))
                prev, cur = h, nb
                while cur != h:
                    nxts = [n for n in neighbors.get(cur, []) if n in S and n != prev]
                    if not nxts:
                        break
                    used.add(edge(cur, nxts[0]))
                    path.append(nxts[0])
                    prev, cur = cur, nxts[0]
                segments.append(path)
    for h in sorted(S):
        if deg[h] == 0:
            segments.append([h])
    return segments


def straighten_chain(chain, hex_by_id, rc_to_id, tol, keep_hexes=frozenset()):
    """区間を、直線からの偏差が tol (m) を超える点でのみ分割し、
    各区間をヘックス直線に置き換えた経路にする。
    keep_hexes に含まれるヘックス (他の路線との分岐点など) は必ず経由する"""
    if len(chain) <= 2:
        return list(chain)
    pts = [(hex_by_id[h]["center_x"], hex_by_id[h]["center_y"]) for h in chain]
    keep = {0, len(chain) - 1}
    keep.update(i for i, h in enumerate(chain) if h in keep_hexes)
    stack = [(0, len(chain) - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 < 2:
            continue
        x0, y0 = pts[i0]
        x1, y1 = pts[i1]
        dx, dy = x1 - x0, y1 - y0
        L = math.hypot(dx, dy) or 1.0
        worst, wd = None, tol
        for i in range(i0 + 1, i1):
            d = abs((pts[i][0] - x0) * dy - (pts[i][1] - y0) * dx) / L
            if d > wd:
                worst, wd = i, d
        if worst is not None:
            keep.add(worst)
            stack.append((i0, worst))
            stack.append((worst, i1))
    keep = sorted(keep)
    out = []
    for a, b in zip(keep, keep[1:]):
        ha, hb = hex_by_id[chain[a]], hex_by_id[chain[b]]
        ids = [rc_to_id[rc] for rc in hex_line((ha["row"], ha["col"]), (hb["row"], hb["col"]))]
        if out and ids and out[-1] == ids[0]:
            ids = ids[1:]
        out.extend(ids)
    return out


# ------------------------------------------------------------ 直線化・単線化
def _offset_to_cube_p(row, col, parity):
    """offset (row, col) -> cube。parity は列のずれ方向 ('odd' / 'even')"""
    x = col
    if parity == "even":
        z = row - (col + (col & 1)) // 2
    else:
        z = row - (col - (col & 1)) // 2
    return (x, -x - z, z)


def _cube_to_offset_p(x, y, z, parity):
    if parity == "even":
        return (z + (x + (x & 1)) // 2, x)
    return (z + (x - (x & 1)) // 2, x)


def detect_cube_parity(hex_by_id, neighbors):
    """データの列のずれ方向を判定する。parity ごとに、cube 距離1の
    (row, col) 集合が実際の隣接ヘックスの集合と一致するかで決める。
    hex_line の汎用変換はデータによっては実際の隣接と食い違うため、
    直線化・単線化ではこちらで判定した parity を使う"""
    cube_dirs = ((1, -1, 0), (1, 0, -1), (0, 1, -1),
                 (-1, 1, 0), (-1, 0, 1), (0, -1, 1))
    score = {"odd": 0, "even": 0}
    checked = 0
    for hid, h in hex_by_id.items():
        actual = {
            (hex_by_id[nb]["row"], hex_by_id[nb]["col"])
            for nb in neighbors.get(hid, [])
            if nb in hex_by_id
        }
        if len(actual) < 6:
            continue
        for parity in ("odd", "even"):
            x, y, z = _offset_to_cube_p(h["row"], h["col"], parity)
            rcs = {
                _cube_to_offset_p(x + dx, y + dy, z + dz, parity)
                for dx, dy, dz in cube_dirs
            }
            if rcs == actual:
                score[parity] += 1
        checked += 1
        if checked >= 200:
            break
    return "even" if score["even"] > score["odd"] else "odd"


def _hex_line_p(a_rc, b_rc, parity):
    """parity を指定できる hex_line (直線化・単線化専用)"""
    ax, ay, az = _offset_to_cube_p(*a_rc, parity)
    bx, by, bz = _offset_to_cube_p(*b_rc, parity)
    n = max(abs(bx - ax), abs(by - ay), abs(bz - az))
    if n == 0:
        return [a_rc]
    out = []
    for i in range(n + 1):
        t = i / n
        rc = _cube_to_offset_p(*_cube_round(ax + (bx - ax) * t,
                                            ay + (by - ay) * t,
                                            az + (bz - az) * t), parity)
        if not out or out[-1] != rc:
            out.append(rc)
    return out


def _dilated(hex_set, neighbors):
    """ヘックス集合と、その隣接ヘックス全てを含む集合 (回廊)"""
    out = set(hex_set)
    for h in hex_set:
        out.update(neighbors.get(h, []))
    return out


def _straighten_span(span, hex_by_id, rc_to_id, neighbors, parity="odd"):
    """区間を回廊付きで直線化する: 直線が元の区間の回廊 (元のヘックスと
    その隣接) から出ない範囲で、できるだけ遠くまでヘックス直線で結ぶ"""
    if len(span) <= 2:
        return list(span)
    corridor_rc = {
        (hex_by_id[h]["row"], hex_by_id[h]["col"])
        for h in _dilated(set(span), neighbors)
        if h in hex_by_id
    }

    def line_ids(i, j):
        ha, hb = hex_by_id[span[i]], hex_by_id[span[j]]
        rcs = _hex_line_p((ha["row"], ha["col"]), (hb["row"], hb["col"]), parity)
        if any(rc not in corridor_rc for rc in rcs):
            return None
        return [rc_to_id[rc] for rc in rcs]

    out = []
    i = 0
    while i < len(span) - 1:
        ids = line_ids(i, len(span) - 1)
        nxt = len(span) - 1
        if ids is None:
            nxt = i + 1
            ids = line_ids(i, i + 1)
            j = i + 2
            while j < len(span):
                cand = line_ids(i, j)
                if cand is None:
                    break
                nxt, ids = j, cand
                j += 1
        if ids is None:
            out.append(span[i])
            i += 1
            continue
        if out and out[-1] == ids[0]:
            ids = ids[1:]
        out.extend(ids)
        i = nxt
    return out


def straighten_corridor(path, hex_by_id, rc_to_id, neighbors, keep_hexes=frozenset(), parity="odd"):
    """回廊付き直線化。keep_hexes (分岐・合流ヘックス) と両端は必ず経由する"""
    if len(path) <= 2:
        return list(path)
    anchors = {0, len(path) - 1}
    anchors.update(i for i, h in enumerate(path) if h in keep_hexes)
    anchors = sorted(anchors)
    out = []
    for a, b in zip(anchors, anchors[1:]):
        seg = _straighten_span(path[a:b + 1], hex_by_id, rc_to_id, neighbors, parity)
        if out and seg and out[-1] == seg[0]:
            seg = seg[1:]
        out.extend(seg)
    return out


def _path_coverage(path_set, other_set, neighbors):
    """path_set のヘックスのうち、other_set 自体かその隣接にある割合"""
    if not path_set:
        return 0.0
    near = 0
    for h in path_set:
        if h in other_set or any(n in other_set for n in neighbors.get(h, [])):
            near += 1
    return near / len(path_set)


def _join_segments(segments):
    """build_segments の区間列を、端点の共有でつないで最も長い1本にする"""
    segs = [list(s) for s in segments if len(s) >= 2]
    if not segs:
        single = [list(s) for s in segments if s]
        return single[0] if single else None
    segs.sort(key=len, reverse=True)
    chain = segs.pop(0)
    progressed = True
    while segs and progressed:
        progressed = False
        for end in (0, -1):
            tip = chain[end]
            cands = [s for s in segs if s[0] == tip or s[-1] == tip]
            if not cands:
                continue
            cands.sort(key=len, reverse=True)
            s = cands[0]
            segs.remove(s)
            if end == -1:
                chain = chain + (s[1:] if s[0] == tip else s[-2::-1])
            else:
                chain = (s[:-1] if s[-1] == tip else list(reversed(s))[:-1]) + chain
            progressed = True
    return chain


def merge_parallel_routes(entries, neighbors, hex_by_id, rc_to_id, hex_names, parity="odd"):
    """同名路線の平行重複 (上下線など) を、帯の中心線1本に単線化する。
    hex_names: ヘックス -> そのヘックスを通る路線名の集合 (接合判定用)。
    接合ヘックスを失う組や、元の経路が中心線の回廊に収まらない組は
    単線化しない (元のまま残す)。戻り値: (new_entries, 単線化した組数)"""
    from collections import Counter
    by_name = {}
    for idx, e in enumerate(entries):
        by_name.setdefault(e["name"], []).append(idx)

    replaced = {}
    dropped = set()
    merged_groups = 0

    for name, idxs in by_name.items():
        if len(idxs) < 2:
            continue
        sets = {i: set(entries[i]["path"]) for i in idxs}
        parent = {i: i for i in idxs}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for pos, i in enumerate(idxs):
            for j in idxs[pos + 1:]:
                if (_path_coverage(sets[i], sets[j], neighbors) >= 0.8
                        and _path_coverage(sets[j], sets[i], neighbors) >= 0.8):
                    parent[find(i)] = find(j)
        clusters = {}
        for i in idxs:
            clusters.setdefault(find(i), []).append(i)

        for cluster in clusters.values():
            if len(cluster) < 2:
                continue
            cluster_sets = [sets[i] for i in cluster]
            union_set = set().union(*cluster_sets)
            # 接合ヘックス: 別名の路線とも共有しているヘックス
            junction = {
                h for h in union_set
                if len(hex_names.get(h, ())) >= 2
            }
            # 帯: 経路同士の間にあるヘックス (2つ以上の経路に隣接) も含める
            band = set(union_set)
            adj_count = Counter()
            for s in cluster_sets:
                for h in _dilated(s, neighbors) - s:
                    adj_count[h] += 1
            band.update(h for h, c in adj_count.items() if c >= 2)
            thin = thin_hex_set(band, neighbors, protected=frozenset(junction))
            thin |= junction
            chain = _join_segments(build_segments(thin, neighbors))
            if chain is None or len(chain) < 2:
                continue
            if not junction <= set(chain):
                continue
            if not union_set <= _dilated(set(chain), neighbors):
                continue
            chain = straighten_corridor(
                chain, hex_by_id, rc_to_id, neighbors,
                keep_hexes=frozenset(junction), parity=parity)
            if not junction <= set(chain):
                continue
            first = entries[cluster[0]]
            new_entry = {"name": name, "path": chain}
            if "type" in first:
                new_entry["type"] = first["type"]
            replaced[cluster[0]] = new_entry
            dropped.update(cluster[1:])
            merged_groups += 1

    out = []
    for idx, e in enumerate(entries):
        if idx in dropped:
            continue
        out.append(replaced.get(idx, e))
    return out, merged_groups


def integrate_detected_roads(existing_entries, det_kokudo, det_other, neighbors, hex_by_id, tol):
    """既存路線は欠損させず、画像検出ヘックスを取り込む。
    - 既存路線: 各経路を個別に直線化するだけ (端点と、他の路線と共有する分岐点は必ず経由)
    - 検出ヘックス: 既存と重なる分は取り込み済みとして除外。残りを成分ごとに処理する。
      1〜2ヘックスの成分は隣接する既存経路へ挿入、それ以外は
      「1つの既存路線に沿う平行な影」なら重複として捨て、
      そうでなければ成分内だけで細線化・直線化して新規路線として追加する。
    戻り値: (new_entries, stats)"""
    from collections import Counter
    rc_to_id = {(h["row"], h["col"]): hid for hid, h in hex_by_id.items()}
    existing_hex = set()
    for e in existing_entries:
        existing_hex.update(e["path"])
    # 他の路線と共有されているヘックス = 分岐点 (直線化でも必ず経由する)
    shared = {h for h, c in Counter(h for e in existing_entries for h in e["path"]).items() if c >= 2}
    entries = []
    for e in existing_entries:
        entry = {"name": e["name"], "path": list(e["path"])}
        if "type" in e:
            entry["type"] = e["type"]
        entries.append(entry)
    type_by_name = {}
    for e in entries:
        if "type" in e:
            type_by_name.setdefault(e["name"], e["type"])
    has_types = bool(type_by_name)
    hex_names = {}
    for e in entries:
        for h in e["path"]:
            hex_names.setdefault(h, set()).add(e["name"])
    stats = {"inserted": 0, "shadow_dropped": 0, "noise_dropped": 0, "new_routes": 0}

    def insert_single(h, class_entries):
        """1ヘックスを、隣接する既存経路の最適な位置へ挿入する。成功したら True"""
        cands = [e for e in class_entries
                 if any(nb in e["path"] for nb in neighbors.get(h, []))]
        if not cands:
            cands = [e for e in entries
                     if any(nb in e["path"] for nb in neighbors.get(h, []))]
        if not cands:
            return False

        def plen(p):
            return sum(math.hypot(hex_by_id[a]["center_x"] - hex_by_id[b]["center_x"],
                                  hex_by_id[a]["center_y"] - hex_by_id[b]["center_y"])
                       for a, b in zip(p, p[1:]))
        best_e, best_pos, best_len = None, None, None
        for e in cands:
            path = e["path"]
            for pos in range(1, len(path)):  # 両端には挿入しない (端点を変えないため)
                L = plen(path[:pos] + [h] + path[pos:])
                if best_len is None or L < best_len:
                    best_e, best_pos, best_len = e, pos, L
        best_e["path"].insert(best_pos, h)
        return True

    jobs = [
        (set(det_kokudo) - existing_hex, [e for e in entries if "国道" in e["name"]], "国道（画像検出）", "national"),
        (set(det_other) - existing_hex, [e for e in entries if "国道" not in e["name"]], "道路（画像検出）", ""),
    ]
    for det, class_entries, fallback, fallback_type in jobs:
        for comp in components_of(det, neighbors):
            comp_set = set(comp)
            if len(comp) <= 2:
                ok = False
                for h in comp:
                    if h not in existing_hex and insert_single(h, class_entries):
                        existing_hex.add(h)
                        stats["inserted"] += 1
                        ok = True
                if not ok:
                    stats["noise_dropped"] += len(comp)
                continue
            # 平行な影の判定: 全ヘックスが既存に隣接し、その大半が同一名の路線に沿う
            adj_names = Counter()
            n_adj = 0
            for h in comp:
                names_h = set()
                for nb in neighbors.get(h, []):
                    names_h |= hex_names.get(nb, set())
                if names_h:
                    n_adj += 1
                    for nm in names_h:
                        adj_names[nm] += 1
            if (n_adj == len(comp) and adj_names
                    and adj_names.most_common(1)[0][1] >= 0.7 * len(comp)):
                stats["shadow_dropped"] += len(comp)
                continue
            # 新規路線: 成分内だけで細線化し、区間ごとに直線化する
            thin = thin_hex_set(comp_set, neighbors)
            for chain in build_segments(thin, neighbors):
                if len(chain) < 2:
                    continue
                path = straighten_chain(chain, hex_by_id, rc_to_id, tol)
                if len(path) < 2:
                    continue
                cnt = Counter()
                chain_set = set(chain)
                for h in chain:
                    for nb in neighbors.get(h, []):
                        if nb not in chain_set:
                            for nm in hex_names.get(nb, ()):
                                cnt[nm] += 1
                name = cnt.most_common(1)[0][0] if cnt else fallback
                new_entry = {"name": name, "path": path}
                if has_types:
                    new_entry["type"] = type_by_name.get(name, fallback_type)
                entries.append(new_entry)
                stats["new_routes"] += 1
    # 既存路線 (+挿入分) を直線化する。分岐点は必ず経由させる
    shared_now = {h for h, c in Counter(h for e in entries for h in e["path"]).items() if c >= 2}
    for e in entries[:len(existing_entries)]:
        if len(e["path"]) >= 3:
            e["path"] = straighten_chain(e["path"], hex_by_id, rc_to_id, tol,
                                         keep_hexes=shared | shared_now)
    return entries, stats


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
        self.airports = []             # [{"name": str, "hex_id": int, "type": str}] 手動登録・読込分
        self.prefs = []                # pref.json (都道府県庁所在地) 座標正規化済み
        self.cities = []               # city.json (都市) 座標正規化済み
        self.ports_src = []            # port.json (港) 座標正規化済み
        self.airports_src = []         # airport.json (空港) 座標正規化済み
        self.ports = []                # 手動登録・読込分の港 [{"name": str, "hex_id": int, "type": str}]
        self._place_listboxes = {}     # ポップアップ表示中の空港/港リスト (kind -> Listbox)
        self.map_cfg = {}              # .hexmap から読み込んだマップ設定 (name/cities/gold)
        self.selected_line = None      # ("road"|"river", index)
        self._drag_point = None        # (kind, index, path_index) ドラッグ中の経路点
        self._drag_xy = None           # ドラッグ中のマウス位置 (画面座標)
        self.neighbors = {}
        self._orig_paths = None        # 読込直後の roads/rivers (path のコピー)。全リセット用
        self._manual_backup = {}       # {(kind, index): 元の path} 手動編集の取消用
        self._undo_stack = []          # 線形編集の Undo 履歴 (最大5回分)
        self._redo_stack = []          # 線形編集の Redo 履歴
        self._edit_groups = []         # 1回の編集で触った (kind, index) の集合 (同期リセット用)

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
        ttk.Button(top, text="ヘックスマップを開く", command=self.open_hex).pack(side="left")
        ttk.Button(top, text="新規地図作成", command=self.open_newmap).pack(side="left", padx=(4, 0))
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
        tab_town = ttk.Frame(nb); nb.add(tab_town, text="拠点")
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
        ttk.Label(tab_road, text="道路の等級 (type から判定)").pack(anchor="w", pady=(8, 0))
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
        ttk.Label(tab_road, text="直線化・単線化 (道路と河川に適用。同名の平行な重複を中心線1本にまとめ、全線を元の経路から1ヘックス以内の回廊で直線化します。分岐・合流ヘックスは保持し、接合が崩れる側は実行しません)",
                  wraplength=300).pack(anchor="w")
        ttk.Button(tab_road, text="直線化・単線化",
                   command=self.simplify_roads).pack(anchor="w", pady=(4, 0))
        self.simplify_label = ttk.Label(tab_road, text="")
        self.simplify_label.pack(anchor="w")
        ttk.Label(tab_road, text="線形の自動補正 (ヘックス間接続のみ: パス内の隙間を補完し、同名セグメントの端点が2ヘックス以内なら結合します)",
                  wraplength=300).pack(anchor="w")
        ttk.Button(tab_road, text="ヘックス間接続を自動補正",
                   command=self.auto_correct_lines).pack(anchor="w", pady=(4, 0))
        self.correct_label = ttk.Label(tab_road, text="")
        self.correct_label.pack(anchor="w")


        # --- 拠点タブ
        self.show_prefs = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_town, text="都道府県を表示", variable=self.show_prefs,
                        command=self.redraw).pack(anchor="w", pady=(6, 0))
        self.show_cities = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_town, text="都市を表示", variable=self.show_cities,
                        command=self.redraw).pack(anchor="w")
        self.show_towns = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_town, text="市町村を表示", variable=self.show_towns,
                        command=self.redraw).pack(anchor="w", pady=(6, 0))
        ttk.Label(tab_town, text="人口の下限").pack(anchor="w", pady=(6, 0))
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
        self.show_town_names = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_town, text="市町村名を表示", variable=self.show_town_names,
                        command=self.redraw).pack(anchor="w", pady=(8, 0))
        ttk.Button(tab_town, text="市町村を名前リストから個別に追加…",
                   command=self.pick_towns).pack(anchor="w", pady=(8, 0))
        self.indiv_town_label = ttk.Label(tab_town, text="個別追加: 0件")
        self.indiv_town_label.pack(anchor="w")
        ttk.Separator(tab_town).pack(fill="x", pady=10)
        ttk.Label(tab_town, text="空港").pack(anchor="w")
        self.show_airports_poi = tk.BooleanVar(value=True)
        ttk.Checkbutton(tab_town, text="空港を表示する", variable=self.show_airports_poi,
                        command=self.redraw).pack(anchor="w", pady=(4, 0))
        ttk.Label(tab_town, text="空港の種類").pack(anchor="w")
        self.airport_rank = tk.DoubleVar(value=5)
        ttk.Scale(tab_town, from_=0, to=6, variable=self.airport_rank,
                  command=self._on_airport_rank).pack(fill="x")
        self.airport_rank_label = ttk.Label(tab_town, text="")
        self.airport_rank_label.pack(anchor="w")
        ttk.Button(tab_town, text="選択中のヘックスに空港を追加…",
                   command=self.add_airport).pack(anchor="w", pady=(4, 0))
        ttk.Button(tab_town, text="空港リスト…",
                   command=lambda: self._open_place_list("airport")).pack(anchor="w", pady=(4, 0))
        ttk.Separator(tab_town).pack(fill="x", pady=10)
        ttk.Label(tab_town, text="港").pack(anchor="w")
        self.show_ports = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_town, text="港を表示する", variable=self.show_ports,
                        command=self.redraw).pack(anchor="w", pady=(4, 0))
        ttk.Label(tab_town, text="港の種類").pack(anchor="w")
        self.port_rank = tk.DoubleVar(value=3)
        ttk.Scale(tab_town, from_=1, to=5, variable=self.port_rank,
                  command=self._on_port_rank).pack(fill="x")
        self.port_rank_label = ttk.Label(tab_town, text="")
        self.port_rank_label.pack(anchor="w")
        ttk.Button(tab_town, text="選択中のヘックスに港を追加…",
                   command=self.add_port).pack(anchor="w", pady=(4, 0))
        ttk.Button(tab_town, text="港リスト…",
                   command=lambda: self._open_place_list("port")).pack(anchor="w", pady=(4, 0))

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
            if key == "fill":
                continue  # fill は自動生成専用で、塗り替え対象にしない
            ttk.Radiobutton(tab_edit, text=f"{t['jp']} ({key})", variable=self.paint_terrain,
                            value=key).pack(anchor="w")
        self.show_terrain_char = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab_edit, text="地形の文字 (平/森/山/水/沼) を表示",
                        variable=self.show_terrain_char, command=self.redraw).pack(anchor="w", pady=(10, 0))
        ttk.Separator(tab_edit).pack(fill="x", pady=10)
        ttk.Label(tab_edit, text="線形編集: 線をクリックで選択 → ヘックスをクリックで経路に追加 (最適な位置に挿入)、経路上のヘックスをクリックで削除",
                  wraplength=300).pack(anchor="w")
        row_undo = ttk.Frame(tab_edit)
        row_undo.pack(anchor="w", pady=(4, 0))
        self.undo_button = ttk.Button(row_undo, text="元に戻す (Undo)",
                                      command=self.undo_line_edit)
        self.undo_button.pack(side="left")
        self.redo_button = ttk.Button(row_undo, text="やり直す (Redo)",
                                      command=self.redo_line_edit)
        self.redo_button.pack(side="left", padx=(4, 0))
        self.undo_label = ttk.Label(tab_edit, text="")
        self.undo_label.pack(anchor="w")
        self._refresh_undo_buttons()
        ttk.Button(tab_edit, text="選択中の線形を元に戻す",
                   command=self.reset_selected_line).pack(anchor="w", pady=(4, 0))
        ttk.Button(tab_edit, text="全ての線形変更 (自動補正含む) を読込時の状態に戻す",
                   command=self.reset_all_lines).pack(anchor="w")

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
        ttk.Button(tab_over, text="タイルを解析して道路を統合・直線化",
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
        """起動時: data/ フォルダ (無ければアプリと同じフォルダ / カレント)
        から hex.json と拠点ファイル (town/city/pref/port/airport) を自動読込"""
        here = app_base_dir()
        bases = []
        for root in (here, os.getcwd()):
            for sub in ("data", ""):
                b = os.path.join(root, sub) if sub else root
                if b not in bases:
                    bases.append(b)

        def find(name):
            for b in bases:
                p = os.path.join(b, name)
                if os.path.exists(p):
                    return p
            return None

        hp = find("hex.json")
        if self.data is None and hp:
            self.set_hex_data(load_json(hp), hp)
        tp = find("town.json")
        if not self.towns_all and tp:
            self.set_town_data(load_json(tp))
        self.prefs = self._load_pois(find("pref.json"))
        self.cities = self._load_pois(find("city.json"))
        self.ports_src = self._load_pois(find("port.json"))
        self.airports_src = self._load_pois(find("airport.json"))

    @staticmethod
    def _load_pois(path):
        """拠点ファイル (pref/city/port/airport) を読み、座標を EPSG:3857 の
        x, y に正規化したエントリのリストを返す (airport.json の lat/lon 形式にも対応)"""
        if not path:
            return []
        try:
            raw = load_json(path)
        except Exception:
            return []
        out = []
        for e in raw if isinstance(raw, list) else []:
            xy = poi_xy(e)
            if xy is None:
                continue
            out.append({**e, "x": xy[0], "y": xy[1]})
        return out

    def open_hex(self):
        p = filedialog.askopenfilename(
            filetypes=[("ヘックスマップ", "*.hexmap *.json"),
                       ("JSON", "*.json"), ("全てのファイル", "*.*")])
        if p:
            self.set_hex_data(load_json(p), p)

    def open_newmap(self):
        """新規地図作成: newmap フォルダの hexmap を別ウィンドウ (別プロセス)
        で開く。hexmap 側で「マップを生成」を押すと生成データが
        newmap/data/output/hex.json に保存されてウィンドウが閉じるので、
        終了を検知してそのデータを読み込む"""
        import subprocess
        import sys
        if getattr(self, "_newmap_proc", None) is not None \
                and self._newmap_proc.poll() is None:
            messagebox.showinfo("新規地図作成",
                                "新規地図作成ウィンドウは既に開いています")
            return
        here = app_base_dir()
        self._newmap_out = os.path.join(
            here, "newmap", "data", "output", "hex.json")
        self._newmap_mtime = (os.path.getmtime(self._newmap_out)
                              if os.path.exists(self._newmap_out) else None)
        if getattr(sys, "frozen", False):
            # exe 化時: hexmap のコードは exe 内にあるため、
            # 自分自身を newmap モードで起動する
            cmd = [sys.executable, "--run-newmap"]
            cwd = None
        else:
            app_py = os.path.join(here, "newmap", "app.py")
            if not os.path.exists(app_py):
                messagebox.showerror(
                    "新規地図作成",
                    f"newmap フォルダに hexmap が見つかりません。\n{app_py}")
                return
            cmd = [sys.executable, app_py, "--handoff"]
            cwd = os.path.join(here, "newmap")
        try:
            self._newmap_proc = subprocess.Popen(cmd, cwd=cwd)
        except OSError as exc:
            messagebox.showerror(
                "新規地図作成", f"hexmap を起動できませんでした。\n{exc}")
            return
        self._watch_newmap()

    def _watch_newmap(self):
        proc = getattr(self, "_newmap_proc", None)
        if proc is None:
            return
        if proc.poll() is None:
            self.after(800, self._watch_newmap)
            return
        self._newmap_proc = None
        out = getattr(self, "_newmap_out", None)
        if out and os.path.exists(out):
            # 起動前からあった古いファイルは読み込まない (更新された場合のみ)
            if self._newmap_mtime is None \
                    or os.path.getmtime(out) != self._newmap_mtime:
                self.set_hex_data(load_json(out), out)

    def set_hex_data(self, data, path=""):
        self._hex_path = path
        # .hexmap の場合はマップ設定 (マップ名・首都・初期資金) も保持する
        mc = {}
        if data.get("name"):
            mc["name"] = data["name"]
        if isinstance(data.get("cities"), dict):
            mc["p"] = data["cities"].get("p", "")
            mc["e"] = data["cities"].get("e", "")
        if isinstance(data.get("gold"), dict):
            mc["gold_p"] = data["gold"].get("p", 2000)
            mc["gold_e"] = data["gold"].get("e", 2000)
        self.map_cfg = mc
        set_geometry(detect_diameter(data["hexes"], data.get("settings") or {}))
        self._filled_count = fill_missing_hexes(data)
        self.data = data
        self.hex_by_id = {h["id"]: h for h in data["hexes"]}
        # 全体表示の範囲は fill を除いた実ヘックスのみで決める
        real_hexes = [h for h in data["hexes"] if h.get("terrain") != "fill"] or data["hexes"]
        self.real_hexes = real_hexes
        xs = [h["center_x"] for h in real_hexes]
        ys = [h["center_y"] for h in real_hexes]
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
        self._clear_history()
        self.airports = [{"name": a.get("name", ""), "hex_id": a.get("hex_id"),
                          "type": a.get("type", "")}
                         for a in (data.get("airports") or [])]
        self._refresh_airport_list()
        self.ports = [{"name": p.get("name", ""), "hex_id": p.get("hex_id"),
                       "type": p.get("type", "")}
                      for p in (data.get("ports") or [])]
        self._refresh_place_list("port")
        # ファイルに保存されていた市町村は通常の市町村として扱う
        # (個別追加には入れない: 入れると人口の下限で絞り込めなくなる)
        label = os.path.basename(path) if path else ""
        if getattr(self, "_filled_count", 0):
            label += f"  (fill自動生成 {self._filled_count} 件 → 16384ヘックス)"
        self.file_label.config(text=label)
        self._update_towns_in_map()
        self.fit_view()
        self._update_indiv_labels()

    def set_town_data(self, towns):
        self.towns_all = towns
        self._update_towns_in_map()
        self._update_indiv_labels()

    def _update_towns_in_map(self):
        self.towns_in_map = []
        self.town_groups = []
        if not self.data or not self.towns_all:
            return
        # 市町村の所属判定は実ヘックスのみ (fill 領域の市町村は表示しない)
        hexes = getattr(self, "real_hexes", None) or self.data["hexes"]
        for t in self.towns_all:
            try:
                x, y = t["epsg3857"]["x"], t["epsg3857"]["y"]
            except (KeyError, TypeError):
                continue
            hid = find_hex_id(x, y, hexes)
            if hid is not None:
                self.towns_in_map.append({**t, "hex_id": hid})
        # 空港は市町村と同一ヘックスに置けない: 重なる空港は除外する
        if getattr(self, "airports", None):
            town_hexes = {t["hex_id"] for t in self.towns_in_map}
            kept = [a for a in self.airports if a["hex_id"] not in town_hexes]
            if len(kept) != len(self.airports):
                self.airports = kept
                self._refresh_airport_list()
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
                and self.grade_vars[road_grade_of(road)].get())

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

    # ------------------------------------------------------------ 拠点 (都道府県・都市・空港・港)
    def _on_airport_rank(self, _v=None):
        self.airport_rank.set(int(round(self.airport_rank.get())))
        self.redraw()

    def _view_world_rect(self):
        """現在の表示範囲をワールド座標 (EPSG:3857) の矩形で返す"""
        vw = max(1, self.canvas.winfo_width())
        vh = max(1, self.canvas.winfo_height())
        xa, ya = self.to_world(0, 0)
        xb, yb = self.to_world(vw, vh)
        return min(xa, xb), min(ya, yb), max(xa, xb), max(ya, yb)

    def _pois_in_view(self, entries):
        if not entries or not self.data:
            return []
        x0, y0, x1, y1 = self._view_world_rect()
        return [e for e in entries
                if x0 <= e["x"] <= x1 and y0 <= e["y"] <= y1]

    def visible_prefs(self):
        if not self.show_prefs.get():
            return []
        return self._pois_in_view(self.prefs)

    def visible_cities(self):
        if not self.show_cities.get():
            return []
        return self._pois_in_view(self.cities)

    def visible_airport_pois(self):
        if not self.show_airports_poi.get():
            return []
        rmin = int(round(self.airport_rank.get()))
        return [e for e in self._pois_in_view(self.airports_src)
                if AIRPORT_RANK.get(e.get("type"), 0) >= rmin]

    def _on_port_rank(self, _v=None):
        self.port_rank.set(int(round(self.port_rank.get())))
        self.redraw()

    def visible_port_pois(self):
        if not self.show_ports.get():
            return []
        rmin = int(round(self.port_rank.get()))
        return [e for e in self._pois_in_view(self.ports_src)
                if PORT_RANK.get(e.get("type"), 1) >= rmin]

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
            self.status.config(text="ヘックスマップを開いてください (同じフォルダにあれば自動で読みます)")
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
        # ヘックス (fill は表示しない)
        for hx in self.data["hexes"]:
            if hx.get("terrain") == "fill":
                continue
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
                if hx.get("terrain") == "fill":
                    continue
                pts = []
                for (cx, cy) in hex_corners(hx["center_x"], hx["center_y"]):
                    pts.extend(self.to_screen(cx, cy))
                if r_px >= 6:
                    c.create_polygon(pts, fill="", outline="#666666")
        # 補助画像タイル (ヘックスの上、線・市町村の下)。拡大縮小・移動に追従
        if self.tile_paths and self.show_overlay.get():
            vw, vh = self.canvas.winfo_width(), self.canvas.winfo_height()
            tw, th = int(2 * HEX_R * s), int(HEX_DY * s)
            if tw > 2 and th > 2:
                for hx in self.data["hexes"]:
                    if hx.get("terrain") == "fill" or hx["id"] not in self.tile_paths:
                        continue
                    sx, sy = self.to_screen(hx["center_x"], hx["center_y"])
                    if sx + tw / 2 < 0 or sy + th / 2 < 0 or sx - tw / 2 > vw or sy - th / 2 > vh:
                        continue  # 画面外は描かない
                    photo = self._tile_photo_for(hx["id"], tw, th)
                    c.create_image(sx - tw / 2, sy - th / 2, image=photo, anchor="nw")
        # 地形の文字と選択ヘックス
        if self.show_terrain_char.get() and r_px >= 11:
            for hx in self.data["hexes"]:
                if hx.get("terrain") == "fill":
                    continue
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
            st = ROAD_STYLE[road_grade_of(rd)]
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
            st = ROAD_STYLE[road_grade_of(se_)]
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
        # 空港: 滑走路アイコンをヘックス中央に表示 (市町村とは同一ヘックスに置けない)
        for a in self.airports:
            hx = self.hex_by_id.get(a["hex_id"])
            if hx is None or hx.get("terrain") == "fill":
                continue
            sx, sy = self.to_screen(hx["center_x"], hx["center_y"])
            if towns_pil:
                self._draw_airport_icon_pil(dr_over, sx, sy, r_px, a_towns)
                if r_px >= 8:
                    dr_over.text((sx + r_px * 0.85, sy), a["name"],
                                 font=self._pil_font(r_px * 0.5), fill=rgba("#14406b", a_towns), anchor="lm")
            else:
                self._draw_airport_icon(sx, sy, r_px)
                if r_px >= 8:
                    c.create_text(sx + r_px * 0.85, sy, text=a["name"], anchor="w",
                                  font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                                  fill=blend("#14406b", a_towns))
        if pil_over is not None and towns_pil:
            self._over_photo = ImageTk.PhotoImage(pil_over)
            c.create_image(0, 0, image=self._over_photo, anchor="nw")
        # 拠点 (都道府県・都市・空港・港): ファイル記載の座標位置に、
        # 表示範囲内にあるものだけ名称とアイコンを表示する
        for e in self.visible_prefs():
            sx, sy = self.to_screen(e["x"], e["y"])
            self._draw_pref_icon(sx, sy, r_px)
            if r_px >= 8:
                c.create_text(sx + r_px * 0.85, sy, text=e["name"], anchor="w",
                              font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                              fill="#b03a2e")
        for e in self.visible_cities():
            sx, sy = self.to_screen(e["x"], e["y"])
            self._draw_city_icon(sx, sy, r_px)
            if r_px >= 8:
                c.create_text(sx + r_px * 0.75, sy, text=e["name"], anchor="w",
                              font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                              fill=blend("#7b1010", a_towns))
        airport_pois = self.visible_airport_pois()
        for e in airport_pois:
            sx, sy = self.to_screen(e["x"], e["y"])
            self._draw_airport_icon(sx, sy, r_px)
            if r_px >= 8:
                c.create_text(sx + r_px * 0.85, sy, text=e["name"], anchor="w",
                              font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                              fill=blend("#14406b", a_towns))
        # 手動登録した港: ヘックス中央に表示
        for p in self.ports:
            hx = self.hex_by_id.get(p["hex_id"])
            if hx is None or hx.get("terrain") == "fill":
                continue
            sx, sy = self.to_screen(hx["center_x"], hx["center_y"])
            self._draw_port_icon(sx, sy, r_px)
            if r_px >= 8:
                c.create_text(sx + r_px * 0.85, sy, text=p["name"], anchor="w",
                              font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                              fill=blend("#14406b", a_towns))
        port_pois = self.visible_port_pois()
        for e in port_pois:
            sx, sy = self.to_screen(e["x"], e["y"])
            self._draw_port_icon(sx, sy, r_px)
            if r_px >= 8:
                c.create_text(sx + r_px * 0.85, sy, text=e["name"], anchor="w",
                              font=("Meiryo", max(6, int(r_px * 0.5)), "bold"),
                              fill=blend("#14406b", a_towns))
        rmin = int(round(self.airport_rank.get()))
        self.airport_rank_label.config(
            text=f"{AIRPORT_RANK_LABEL[rmin]} (表示 {len(airport_pois)} 件)")
        prmin = int(round(self.port_rank.get()))
        self.port_rank_label.config(
            text=f"{PORT_RANK_LABEL[prmin]} (表示 {len(port_pois)} 件)")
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

    def _draw_airport_icon_pil(self, dr, sx, sy, r_px, alpha):
        """空港アイコン (滑走路) を PIL レイヤーに描く"""
        u = max(3.0, r_px * 0.42)
        body = rgba("#3a3f44", alpha)
        line = rgba("#ffffff", alpha)
        dr.rectangle([sx - 1.15 * u, sy - 0.3 * u, sx + 1.15 * u, sy + 0.3 * u], fill=body)
        for dx in (-0.8, -0.27, 0.27, 0.8):
            dr.rectangle([sx + (dx - 0.14) * u, sy - 0.05 * u,
                          sx + (dx + 0.14) * u, sy + 0.05 * u], fill=line)
        dr.rectangle([sx + 0.62 * u, sy - 0.85 * u, sx + 0.78 * u, sy - 0.3 * u], fill=body)

    def _draw_airport_icon(self, sx, sy, r_px):
        """空港アイコン (滑走路+管制塔) を (sx, sy) 中心に描く"""
        c = self.canvas
        u = max(3.0, r_px * 0.42)
        a = self.opacity_towns.get()
        body = blend("#3a3f44", a)
        line = blend("#ffffff", a)
        c.create_rectangle(sx - 1.15 * u, sy - 0.3 * u, sx + 1.15 * u, sy + 0.3 * u,
                           fill=body, outline="")
        for dx in (-0.8, -0.27, 0.27, 0.8):
            c.create_rectangle(sx + (dx - 0.14) * u, sy - 0.05 * u,
                               sx + (dx + 0.14) * u, sy + 0.05 * u, fill=line, outline="")
        c.create_rectangle(sx + 0.62 * u, sy - 0.85 * u, sx + 0.78 * u, sy - 0.3 * u,
                           fill=body, outline="")

    def _draw_pref_icon(self, sx, sy, r_px):
        """都道府県アイコン (旗) を (sx, sy) 中心に描く"""
        c = self.canvas
        u = max(3.0, r_px * 0.42)
        col = "#b03a2e"
        c.create_line(sx, sy - u, sx, sy + u, fill=col,
                      width=max(1, int(u * 0.16)))
        c.create_polygon(sx, sy - u, sx + 1.15 * u, sy - u * 0.62,
                         sx, sy - u * 0.24, fill=col, outline="")

    def _draw_port_icon(self, sx, sy, r_px):
        """港アイコン (錨) を (sx, sy) 中心に描く"""
        c = self.canvas
        u = max(3.0, r_px * 0.42)
        col = blend("#14406b", self.opacity_towns.get())
        w = max(1, int(u * 0.16))
        r = u * 0.28
        c.create_oval(sx - r, sy - u, sx + r, sy - u + 2 * r, outline=col, width=w)
        c.create_line(sx, sy - u + 2 * r, sx, sy + u * 0.8, fill=col, width=w)
        c.create_line(sx - u * 0.55, sy - u * 0.25, sx + u * 0.55, sy - u * 0.25,
                      fill=col, width=w)
        c.create_arc(sx - u * 0.85, sy - u * 0.1, sx + u * 0.85, sy + u * 1.05,
                     start=200, extent=140, style="arc", outline=col, width=w)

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

    # ------------------------------------------------------------ 空港・港 (手動登録)
    def _refresh_airport_list(self):
        self._refresh_place_list("airport")

    def _refresh_place_list(self, kind):
        """ポップアップの空港/港リストが開いていれば表示を更新する"""
        lb = self._place_listboxes.get(kind)
        if lb is None:
            return
        try:
            lb.delete(0, "end")
            for a in (self.airports if kind == "airport" else self.ports):
                lb.insert("end", f"{a['name']} (hex {a['hex_id']})")
        except tk.TclError:
            self._place_listboxes.pop(kind, None)

    def _open_place_list(self, kind):
        """手動登録した空港/港の一覧ポップアップ (個別削除つき)"""
        label = "空港" if kind == "airport" else "港"
        win = tk.Toplevel(self)
        win.title(f"{label}リスト")
        win.geometry("340x300")
        win.transient(self)
        lb = tk.Listbox(win, width=40)
        lb.pack(fill="both", expand=True, padx=8, pady=8)
        self._place_listboxes[kind] = lb
        self._refresh_place_list(kind)

        def do_delete():
            sel = lb.curselection()
            if not sel:
                messagebox.showwarning(f"{label}の削除",
                                       f"リストで削除する{label}を選択してください",
                                       parent=win)
                return
            items = self.airports if kind == "airport" else self.ports
            del items[sel[0]]
            self._refresh_place_list(kind)
            self.redraw()

        ttk.Button(win, text=f"選択した{label}を削除",
                   command=do_delete).pack(anchor="w", padx=8, pady=(0, 4))
        ttk.Button(win, text="閉じる",
                   command=win.destroy).pack(anchor="w", padx=8, pady=(0, 8))

        def on_close():
            self._place_listboxes.pop(kind, None)
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", on_close)

    def add_airport(self):
        if not self.data:
            return
        if self.selected_hex is None or self.selected_hex not in self.hex_by_id:
            messagebox.showwarning("空港の追加", "先にマップでヘックスを選択してください")
            return
        hx = self.hex_by_id[self.selected_hex]
        if hx.get("terrain") == "fill":
            messagebox.showwarning("空港の追加", "fill のヘックスには空港を追加できません")
            return
        if any(a["hex_id"] == self.selected_hex for a in self.airports):
            messagebox.showwarning("空港の追加", "このヘックスには既に空港があります")
            return
        if any(g["hex_id"] == self.selected_hex for g in self.town_groups):
            messagebox.showwarning("空港の追加", "市町村のあるヘックスには空港を置けません")
            return
        name = None
        while name is None:
            v = simpledialog.askstring("空港の追加", "空港の名称を入力してください (必須)",
                                       parent=self)
            if v is None:
                return  # キャンセル
            if v.strip():
                name = v.strip()
            else:
                messagebox.showwarning("空港の追加", "名称は必須です。入力してください")
        self.airports.append({"name": name, "hex_id": self.selected_hex, "type": ""})
        self._refresh_airport_list()
        self.redraw()

    def add_port(self):
        if not self.data:
            return
        if self.selected_hex is None or self.selected_hex not in self.hex_by_id:
            messagebox.showwarning("港の追加", "先にマップでヘックスを選択してください")
            return
        hx = self.hex_by_id[self.selected_hex]
        if hx.get("terrain") == "fill":
            messagebox.showwarning("港の追加", "fill のヘックスには港を追加できません")
            return
        if any(p["hex_id"] == self.selected_hex for p in self.ports):
            messagebox.showwarning("港の追加", "このヘックスには既に港があります")
            return
        name = None
        while name is None:
            v = simpledialog.askstring("港の追加", "港の名称を入力してください (必須)",
                                       parent=self)
            if v is None:
                return  # キャンセル
            if v.strip():
                name = v.strip()
            else:
                messagebox.showwarning("港の追加", "名称は必須です。入力してください")
        self.ports.append({"name": name, "hex_id": self.selected_hex, "type": ""})
        self._refresh_place_list("port")
        self.redraw()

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
        targets = getattr(self, "real_hexes", None) or self.data["hexes"]
        hid = find_hex_id(x, y, targets)
        if hid is not None:
            return hid
        best, bd = None, None
        for hx in targets:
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
            old_hex = path[pi]
            acted = []
            sync_touched = []

            def backup():
                if (kind, idx) not in self._manual_backup:
                    self._manual_backup[(kind, idx)] = list(path)
                self._push_undo()
                acted.append(True)

            def cleanup():
                # 削除・移動で生じた連続重複を取り除く
                i = 1
                while i < len(path):
                    if path[i] == path[i - 1]:
                        del path[i]
                    else:
                        i += 1

            if new_hex is not None and new_hex == old_hex:
                # 同じヘックスで離した = クリックとみなし、その経路点を削除する
                if len(path) > 2:
                    backup()
                    del path[pi]
                    cleanup()
                    sync_touched += self._sync_delete_vertex(kind, idx, old_hex)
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
                        sync_touched += self._sync_delete_vertex(kind, idx, old_hex)
                        self._show_line_info(kind, idx)
                else:
                    # 既に経路にあるヘックスへ落とした場合は、元の出現を消して移動する
                    backup()
                    del path[pj]
                    if pj < pi:
                        pi -= 1
                    path[pi] = new_hex
                    cleanup()
                    sync_touched += self._sync_move_vertex(kind, idx, old_hex, new_hex)
                    self._show_line_info(kind, idx)
            elif new_hex is not None:
                backup()
                path[pi] = new_hex
                cleanup()
                sync_touched += self._sync_move_vertex(kind, idx, old_hex, new_hex)
                self._show_line_info(kind, idx)
            if acted:
                self._record_edit_group(kind, idx, sync_touched)
                if sync_touched:
                    self._show_line_info(kind, idx)
                    self.info.insert(
                        "end", f"\n同名の別エントリ {len(sync_touched)} 件にも同期しました")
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
            self._push_undo()
            sync_touched = []
            if hid in path:
                if len(path) > 2:
                    path.remove(hid)
                    sync_touched = self._sync_delete_vertex(kind, idx, hid)
            else:
                best_pos, best_len = len(path), None
                for pos in range(0, len(path) + 1):
                    cand = path[:pos] + [hid] + path[pos:]
                    L = sum(self._hex_dist(cand[i], cand[i + 1]) for i in range(len(cand) - 1))
                    if best_len is None or L < best_len:
                        best_pos, best_len = pos, L
                path.insert(best_pos, hid)
            self._record_edit_group(kind, idx, sync_touched)
            self._show_line_info(kind, idx)
            if sync_touched:
                self.info.insert(
                    "end", f"\n同名の別エントリ {len(sync_touched)} 件にも同期しました")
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
                                "ヘックスをクリック: 経路に追加 / 経路上のヘックスは削除\n"
                                "頂点の削除・移動は同名の別エントリにも同期します (別エントリ側で端点の点は除く)")

    # ------------------------------------------------------------ 線形編集の Undo/Redo
    def _snapshot_lines(self):
        import copy as _copy
        return (_copy.deepcopy(self.data["roads"]),
                _copy.deepcopy(self.data["rivers"]))

    def _push_undo(self):
        """手動編集の直前に、現在の道路・河川を履歴へ保存する (最大5回分)。
        新しい編集をしたら Redo 履歴は消える"""
        if not self.data:
            return
        self._undo_stack.append(self._snapshot_lines())
        del self._undo_stack[:-5]
        self._redo_stack.clear()
        self._refresh_undo_buttons()

    def undo_line_edit(self):
        if not self.data or not self._undo_stack:
            return
        self._redo_stack.append(self._snapshot_lines())
        del self._redo_stack[:-5]
        self.data["roads"], self.data["rivers"] = self._undo_stack.pop()
        self.selected_line = None
        self._refresh_undo_buttons()
        self.redraw()

    def redo_line_edit(self):
        if not self.data or not self._redo_stack:
            return
        self._undo_stack.append(self._snapshot_lines())
        del self._undo_stack[:-5]
        self.data["roads"], self.data["rivers"] = self._redo_stack.pop()
        self.selected_line = None
        self._refresh_undo_buttons()
        self.redraw()

    def _clear_history(self):
        if hasattr(self, "_undo_stack"):
            self._undo_stack.clear()
            self._redo_stack.clear()
        if hasattr(self, "_edit_groups"):
            self._edit_groups.clear()
        self._refresh_undo_buttons()

    def _refresh_undo_buttons(self):
        if not hasattr(self, "undo_button"):
            return
        self.undo_button.state(
            ["!disabled"] if self._undo_stack else ["disabled"])
        self.redo_button.state(
            ["!disabled"] if self._redo_stack else ["disabled"])
        self.undo_label.config(
            text=f"Undo {len(self._undo_stack)} 回 / Redo {len(self._redo_stack)} 回")

    # ------------------------------------------------------------ 同名エントリへの同期編集
    def _record_edit_group(self, kind, idx, sync_touched):
        """1回の編集で触ったエントリ集合を記録する (リセット時に一緒に
        戻すため)。sync_touched は同期した別エントリの index リスト"""
        group = {(kind, idx)} | {(kind, j) for j in sync_touched}
        self._edit_groups.append(group)
        del self._edit_groups[:-50]

    @staticmethod
    def _dedupe_consecutive(path):
        i = 1
        while i < len(path):
            if path[i] == path[i - 1]:
                del path[i]
            else:
                i += 1

    def _sync_delete_vertex(self, kind, idx, hex_id):
        """頂点 hex_id の削除を、同種・同名の別エントリにも同期する。
        別エントリ側で端点の位置にある場合は削除しない (路線が短くなる
        のを防ぐ)。別名エントリには触らない。
        戻り値: 同期したエントリの index リスト"""
        entries = self.data["roads" if kind == "road" else "rivers"]
        name = entries[idx]["name"]
        touched = []
        for j, e in enumerate(entries):
            if j == idx or e["name"] != name:
                continue
            p = e["path"]
            occ = [k for k, h in enumerate(p)
                   if h == hex_id and 0 < k < len(p) - 1]
            if not occ or len(p) - len(occ) < 2:
                continue
            if (kind, j) not in self._manual_backup:
                self._manual_backup[(kind, j)] = list(p)
            for k in reversed(occ):
                del p[k]
            self._dedupe_consecutive(p)
            touched.append(j)
        return touched

    def _sync_move_vertex(self, kind, idx, old_hex, new_hex):
        """頂点 old_hex → new_hex の移動を、同種・同名の別エントリにも
        同期する。new_hex が既にその経路にあるエントリは触らない。
        戻り値: 同期したエントリの index リスト"""
        entries = self.data["roads" if kind == "road" else "rivers"]
        name = entries[idx]["name"]
        touched = []
        for j, e in enumerate(entries):
            if j == idx or e["name"] != name:
                continue
            p = e["path"]
            if old_hex not in p or new_hex in p:
                continue
            if (kind, j) not in self._manual_backup:
                self._manual_backup[(kind, j)] = list(p)
            for k, h in enumerate(p):
                if h == old_hex:
                    p[k] = new_hex
            self._dedupe_consecutive(p)
            touched.append(j)
        return touched

    def reset_selected_line(self):
        if not self.selected_line:
            return
        kind, idx = self.selected_line
        # 同期編集で一緒に変更した同名エントリもまとめて戻す
        targets = {(kind, idx)}
        for g in reversed(self._edit_groups):
            if (kind, idx) in g:
                targets = g
                break
        restored = False
        for (k2, i2) in targets:
            if (k2, i2) in self._manual_backup:
                self.data["roads" if k2 == "road" else "rivers"][i2]["path"] = \
                    self._manual_backup.pop((k2, i2))
                restored = True
        if restored:
            self._clear_history()
            self.redraw()

    def reset_all_lines(self):
        if not self._orig_paths:
            return
        import copy as _copy
        self.data["roads"] = _copy.deepcopy(self._orig_paths["roads"])
        self.data["rivers"] = _copy.deepcopy(self._orig_paths["rivers"])
        self._manual_backup.clear()
        self._clear_history()
        self.selected_line = None
        self.correct_label.config(text="")
        self.redraw()

    # ------------------------------------------------------------ 直線化・単線化
    def simplify_roads(self):
        """道路と河川の両方に、単線化と回廊付き直線化を適用する。
        分岐・合流ヘックス (同種の複数線が共有) は必ず残し、処理後に
        隣接と接合を検証して、崩れる側は変更しない"""
        if not self.data:
            return
        rc_to_id = {(h["row"], h["col"]): hid
                    for hid, h in self.hex_by_id.items()}
        parity = detect_cube_parity(self.hex_by_id, self.neighbors)
        reports = []
        changed = False
        for kind, key in (("道路", "roads"), ("河川", "rivers")):
            entries = self.data.get(key) or []
            if not entries:
                continue
            new_entries, groups, ok = self._simplify_entries(
                entries, rc_to_id, parity)
            if not ok:
                reports.append(f"{kind}は接合が崩れるため中止 (変更なし)")
                continue
            before_hex = sum(len(e["path"]) for e in entries)
            after_hex = sum(len(e["path"]) for e in new_entries)
            self.data[key] = new_entries
            changed = True
            reports.append(
                f"{kind} {len(entries)}→{len(new_entries)} 本 "
                f"(単線化 {groups} 組) / 経由ヘックス {before_hex}→{after_hex}")
        if changed:
            self._manual_backup.clear()
            self._clear_history()
            self.selected_line = None
            self.redraw()
        if reports:
            self.simplify_label.config(
                text="直線化・単線化: " + " / ".join(reports))

    def _simplify_entries(self, entries, rc_to_id, parity):
        """1レイヤー分の単線化+直線化。戻り値: (new_entries, 単線化組数, ok)"""
        hex_names = {}
        for r in entries:
            for h in r["path"]:
                hex_names.setdefault(h, set()).add(r["name"])

        merged, groups = merge_parallel_routes(
            entries, self.neighbors, self.hex_by_id, rc_to_id, hex_names,
            parity=parity)

        # 直線化では、分岐・合流ヘックスを必ず経由させる
        hex_names2 = {}
        for r in merged:
            for h in r["path"]:
                hex_names2.setdefault(h, set()).add(r["name"])
        keep = {h for h, ns in hex_names2.items() if len(ns) >= 2}
        new_entries = []
        for r in merged:
            entry = dict(r)
            entry["path"] = straighten_corridor(
                r["path"], self.hex_by_id, rc_to_id, self.neighbors,
                keep_hexes=frozenset(keep), parity=parity)
            new_entries.append(entry)

        # 検証: 元々あった非隣接ステップ (元データの隙間) 以外に
        # 新しい非隣接ステップが増えていないことと、元の分岐・合流
        # ヘックスに元の名前が全て残っていること
        orig_gaps = set()
        for r in entries:
            for a, b in zip(r["path"], r["path"][1:]):
                if b not in self.neighbors.get(a, []):
                    orig_gaps.add((a, b) if a < b else (b, a))
        ok = all(
            r["path"] and all(
                b in self.neighbors.get(a, [])
                or ((a, b) if a < b else (b, a)) in orig_gaps
                for a, b in zip(r["path"], r["path"][1:]))
            for r in new_entries)
        if ok:
            after_names = {}
            for r in new_entries:
                for h in r["path"]:
                    after_names.setdefault(h, set()).add(r["name"])
            for h, ns in hex_names.items():
                if len(ns) >= 2 and not ns <= after_names.get(h, set()):
                    ok = False
                    break
        return new_entries, groups, ok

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
        self._clear_history()
        self.selected_line = None
        self.correct_label.config(
            text=f"補正完了: 道路 {before_r}→{len(self.data['roads'])} 件 "
                 f"(結合 {sr['merges']}・隙間補完 {sr['fills']}・T字接続 {sr['tjoins']}・重複除去 {sr['dupes']}) / "
                 f"河川 (結合 {sv['merges']}・隙間補完 {sv['fills']}・T字接続 {sv['tjoins']}・重複除去 {sv['dupes']}) / "
                 f"国道 {before_k}→{after_k} 件")
        self.redraw()

    # ------------------------------------------------------------ タイル解析で道路追加
    def detect_roads_from_tiles(self):
        """各ヘックスのタイル画像を解析し (国道=赤線、その他=黄線)、検出ヘックスを取り込む。
        既存路線は各経路を直線化するだけで欠損させない。検出分は、既存路線に沿う平行な
        重複 (影) を除き、新規路線として追加する (名前は隣接する既存路線から推定)"""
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
        if not det_k and not det_o:
            self.detect_label.config(
                text=f"検出: 国道のあるヘックス {len(det_k)} / その他道路 {len(det_o)}\n"
                     "※検出が 0 の場合は、標高画像のタイルではなく地理院地図のタイルフォルダか確認してください")
            return
        before_entries = len(self.data["roads"])
        new_entries, stats = integrate_detected_roads(
            self.data["roads"], det_k, det_o, self.neighbors, self.hex_by_id, HEX_DY)
        self.data["roads"] = new_entries
        self._manual_backup.clear()
        self._clear_history()
        self.selected_line = None
        self.indiv_roads.clear()
        self._update_indiv_labels()
        self.detect_label.config(
            text=f"検出: 国道のあるヘックス {len(det_k)} / その他道路 {len(det_o)}\n"
                 f"取り込み: 新規路線 {stats['new_routes']} 本・既存経路への挿入 {stats['inserted']} 件 / "
                 f"重複として除外 {stats['shadow_dropped']} ヘックス・ノイズ {stats['noise_dropped']} 件\n"
                 f"路線 {before_entries} 本 → {len(new_entries)} 本 (既存路線は直線化のみで、欠損しないようにしました)")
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
        grade_by_name = {}
        for r in self.data["roads"]:
            grade_by_name.setdefault(r["name"], road_grade_of(r))
        items = [(n, f"{n} ({grade_by_name[n]})") for n in names]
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

    def _map_config_dialog(self, town_names):
        """保存時のマップ設定 (マップ名・両陣営の首都・初期資金) を入力する
        ポップアップ。首都は表示中の towns から選択する。
        戻り値: {"name", "p", "e", "gold_p", "gold_e"} または None (キャンセル)"""
        win = tk.Toplevel(self)
        win.title("マップ設定")
        win.transient(self)
        result = {}
        # .hexmap から読み込んだマップ設定があれば、それを初期値として表示する
        mc = getattr(self, "map_cfg", {}) or {}
        default_name = mc.get("name", "")
        if not default_name and getattr(self, "_hex_path", ""):
            default_name = os.path.splitext(os.path.basename(self._hex_path))[0]
        name_var = tk.StringVar(value=default_name)
        p0 = mc.get("p") if mc.get("p") in town_names else (
            town_names[0] if town_names else "")
        e0 = mc.get("e") if mc.get("e") in town_names else (
            town_names[1] if len(town_names) > 1 else town_names[0])
        p_var = tk.StringVar(value=p0)
        e_var = tk.StringVar(value=e0)
        gp_var = tk.StringVar(value=str(mc.get("gold_p", 2000)))
        ge_var = tk.StringVar(value=str(mc.get("gold_e", 2000)))
        rows = [("マップ名", ttk.Entry(win, textvariable=name_var, width=32)),
                ("プレイヤーの首都", ttk.Combobox(
                    win, textvariable=p_var, values=town_names,
                    state="readonly", width=30)),
                ("CPUの首都", ttk.Combobox(
                    win, textvariable=e_var, values=town_names,
                    state="readonly", width=30)),
                ("初期資金 (プレイヤー)", ttk.Entry(win, textvariable=gp_var, width=32)),
                ("初期資金 (CPU)", ttk.Entry(win, textvariable=ge_var, width=32))]
        for i, (label, widget) in enumerate(rows):
            ttk.Label(win, text=label).grid(row=i, column=0, sticky="w",
                                            padx=8, pady=3)
            widget.grid(row=i, column=1, padx=8, pady=3)

        def ok():
            name = name_var.get().strip()
            if not name:
                messagebox.showwarning("マップ設定", "マップ名を入力してください",
                                       parent=win)
                return
            try:
                gp = int(gp_var.get().replace(",", "").strip())
                ge = int(ge_var.get().replace(",", "").strip())
                if gp < 0 or ge < 0:
                    raise ValueError
            except ValueError:
                messagebox.showwarning(
                    "マップ設定", "初期資金は0以上の整数で入力してください",
                    parent=win)
                return
            result.update(name=name, p=p_var.get(), e=e_var.get(),
                          gold_p=gp, gold_e=ge)
            win.destroy()

        btns = ttk.Frame(win)
        btns.grid(row=len(rows), column=0, columnspan=2, pady=8)
        ttk.Button(btns, text="保存する", command=ok).pack(side="left")
        ttk.Button(btns, text="キャンセル",
                   command=win.destroy).pack(side="left", padx=(8, 0))
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.grab_set()
        self.wait_window(win)
        return result or None

    def save_as(self):
        if not self.data:
            return
        # 原則: ビューアーで見えている内容 (チェック・スライダーの絞り込み結果) をそのまま出力する
        roads = [self._export_entry("road", i, r) for i, r in self.roads_to_draw()]
        rivers = [self._export_entry("river", i, r) for i, r in self.rivers_to_draw()]
        hexes = getattr(self, "real_hexes", None) or self.data["hexes"]
        towns_out = [
            {"jiscode": g["jiscode"], "name": g["name"],
             "population": g["population"], "hex_id": g["hex_id"],
             "members": [m["jiscode"] for m in g["members"]]}
            for g in self.visible_towns()
        ]
        # 都道府県・都市 (表示中のもの) を市町村と同じ形式で towns に追加
        seen_jis = {t["jiscode"] for t in towns_out}
        for e in self.visible_prefs() + self.visible_cities():
            if e.get("jiscode") in seen_jis:
                continue
            hid = find_hex_id(e["x"], e["y"], hexes)
            if hid is None:
                continue
            seen_jis.add(e["jiscode"])
            towns_out.append({"jiscode": e["jiscode"], "name": e["name"],
                              "population": e.get("population") or 0,
                              "hex_id": hid, "members": [e["jiscode"]]})
        # 空港: 手動登録分 + 表示中の airport.json 分
        # (市町村のあるヘックスと、既に空港のあるヘックスは除外)
        airports_out = [{"name": a["name"], "hex_id": a["hex_id"],
                         "type": a.get("type", "")}
                        for a in self.airports]
        used_hex = {a["hex_id"] for a in airports_out}
        town_hexes = {t["hex_id"] for t in self.towns_in_map}
        for e in sorted(self.visible_airport_pois(),
                        key=lambda e: -AIRPORT_RANK.get(e.get("type"), 0)):
            hid = find_hex_id(e["x"], e["y"], hexes)
            if hid is None or hid in used_hex or hid in town_hexes:
                continue
            used_hex.add(hid)
            airports_out.append({"name": e["name"], "hex_id": hid,
                                 "type": e.get("type", "")})
        # 港: 手動登録分 + 表示中の port.json 分
        ports_out = [{"name": p["name"], "hex_id": p["hex_id"],
                      "type": p.get("type", "")}
                     for p in self.ports]
        seen_port = {(p["name"], p["hex_id"]) for p in ports_out}
        for e in self.visible_port_pois():
            hid = find_hex_id(e["x"], e["y"], hexes)
            if hid is None or (e["name"], hid) in seen_port:
                continue
            seen_port.add((e["name"], hid))
            ports_out.append({"name": e["name"], "hex_id": hid,
                              "type": e.get("type", "")})
        # マップ設定 (マップ名・首都・初期資金) をポップアップで入力する。
        # 首都は表示中の towns から選ぶため、towns が無い場合は保存できない
        if not towns_out:
            messagebox.showwarning(
                "保存", "表示中の市町村がないため首都を選択できません。"
                        "市町村を表示してから保存してください")
            return
        cfg = self._map_config_dialog([t["name"] for t in towns_out])
        if cfg is None:
            return
        p = filedialog.asksaveasfilename(
            defaultextension=".hexmap",
            initialfile=f"{cfg['name']}.hexmap",
            filetypes=[("ヘックスマップ", "*.hexmap"), ("JSON", "*.json")],
            title="編集結果を .hexmap 形式で保存")
        if not p:
            return
        # hex.json の内容に map.json の内容 (name/cities/gold/units) を加える
        out = {
            "name": cfg["name"],
            "cities": {"p": cfg["p"], "e": cfg["e"]},
            "gold": {"p": cfg["gold_p"], "e": cfg["gold_e"]},
            "units": [],
            "settings": self.data.get("settings", {}),
            "hexes": [h for h in self.data["hexes"]
                      if h.get("terrain") != "fill"],
            "roads": roads,
            "rivers": rivers,
            "airports": airports_out,
            "ports": ports_out,
        }
        out["towns"] = towns_out
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        messagebox.showinfo("保存", f"保存しました: {p}\n"
                            f"マップ「{cfg['name']}」 首都: プレイヤー {cfg['p']} / CPU {cfg['e']}\n"
                            f"ヘックス {len(out['hexes'])} / 道路 {len(out['roads'])} / "
                            f"河川 {len(out['rivers'])} / 市町村 {len(out['towns'])} / "
                            f"空港 {len(out['airports'])} / 港 {len(out['ports'])} / "
                            f"線形は経路ヘックス列 (path) で保存")


if __name__ == "__main__":
    if "--run-newmap" in sys.argv:
        # exe 化時の連携: この exe 自身が hexmap (newmap) として
        # 起動された場合。newmap のコードを読み込み、連携モード
        # (--handoff) で実行する (通常実行時も同じ引数で動作確認できる)
        _nm_dir = os.path.join(app_base_dir(), "newmap")
        if os.path.isdir(_nm_dir) and _nm_dir not in sys.path:
            sys.path.insert(0, _nm_dir)
        sys.argv = [a for a in sys.argv if a != "--run-newmap"]
        if "--handoff" not in sys.argv:
            sys.argv.append("--handoff")
        import app as _newmap_app
        _newmap_app.main()
    else:
        HexEditor().mainloop()

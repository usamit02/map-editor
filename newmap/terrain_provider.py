from PIL import Image
import numpy as np


# ==================================================
# 判定の考え方
#
# 旧方式は「ヘックス内の平均色」だけで決めていたため、
# 低地の緑(段彩色)の平均が森と区別できず、
# 関東平野の大部分が forest になっていた。
#
# 新方式は色の「割合」で判定し、
# OSM 由来の road_score / river_score も併用する。
#
#   water : 水色ピクセルの割合が高い
#   marsh : 水色が一定割合あり、主要河川が通る(湖岸・湿地)
#           + 後処理で「海とつながっていない水ヘックス群=湖」も沼にする
#   mountain: 高峰色が多い、または山脈内部のコア
#             (仮判定+後処理 apply_mountain_rules で絞る)
#   plain : 道路密度が高い=開発された平地。
#           平坦で主要道路が通る低地(農地)も平地
#   forest: 残り
#
# 色の判定は、従来の RGB ルールに色相(HSV)ルールを足した
# 合成にする。元画像の濃淡(パレット)が変わると、
# 海が水色(ティール)寄りになったり、中標高がオリーブ色に
# なったりして、RGB の絶対値ルールだけでは取りこぼすため。
#
# road_score は道路密度 (km/km2) に換算して使うので、
# ヘックスの大きさに依らない。river_score の閾値は、
# osm_provider.estimate_hex_diameter_km が返す
# そのマップのヘックス直径に対する割合で決める。
# ==================================================

# 水色ピクセルの割合がこれ以上なら「水」
WATER_FRAC = 0.50

# 水色がこの割合以上あり、主要河川が通っていれば「沼」
# 河川スコアの閾値はヘックス直径の MARSH_RIVER_RATIO 倍
MARSH_FRAC = 0.15
MARSH_RIVER_RATIO = 0.26

# 補助画像 (地理院地図など、水面が青く描かれる画像) の
# 水色ピクセルの割合。これ以上なら「水」、
# SUB_MARSH_FRAC 以上なら湖岸として「沼」
SUB_WATER_FRAC = 0.50
SUB_MARSH_FRAC = 0.20

# 標高段彩色の割合がこれ以上なら「山」(仮判定)
# 後処理 apply_mountain_rules で山脈のコア以外は森に落とす
ELEV_FRAC = 0.20

# 道路密度 (主要道路の総延長 km / ヘックス面積 km2) が
# これ以上なら「平地」。基準直径では道路スコア約40kmに相当
PLAIN_DENSITY = 0.45

# 平坦 (標高色がこの割合未満) で、道路密度がこれ以上なら
# 農地の「平地」
FARM_ELEV_MAX = 0.10
FARM_DENSITY = 0.12

# 高峰色 (赤が緑より大きく勝つ画素) の割合がこれ以上なら
# 山脈の周縁でも「山」
PEAK_RED_FRAC = 0.25

# 山脈コアとみなす標高色・暖色の割合と、低地からの距離
CORE_ELEV_FRAC = 0.95
CORE_WARM_FRAC = 0.60
CORE_DEPTH = 3

# ヘックス面積 = HEX_AREA_FACTOR × 直径^2 (正六角形)
HEX_AREA_FACTOR = 0.6495


def _color_fractions(image_file):
    """ヘックス画像から色の割合を返す

    (水色, 標高色, 暖色, 高峰色) のタプル
    """

    img = Image.open(
        image_file
    ).convert("RGBA")

    arr = np.array(img)

    valid = arr[
        arr[:, :, 3] > 0
    ]

    if len(valid) == 0:
        return 0.0, 0.0, 0.0, 0.0

    r = valid[:, 0].astype(int)
    g = valid[:, 1].astype(int)
    b = valid[:, 2].astype(int)

    # 色相も使うため HSV を用意する (PIL: H は 0-255)
    hsv = np.array(
        Image.fromarray(
            valid[:, :3].astype("uint8").reshape(-1, 1, 3)
        ).convert("HSV")
    ).reshape(-1, 3)

    h = hsv[:, 0].astype(int)
    s_ = hsv[:, 1].astype(int)
    v = hsv[:, 2].astype(int)

    # 水色(青): 青が緑より十分大きく、赤より大きく大きい
    water_blue = (
        (b > g + 15)
        & (b > r + 35)
    )

    # 水色(ティール): 緑と青が近く、赤より青い浅海・湖の色
    # (濃淡変更で海がこの色になると、上の青ルールでは拾えない)
    # 明るい水色は低地の段彩色にも現れるため、
    # 明度が高すぎるものは水に数えない
    water_teal = (
        (h >= 118)
        & (h <= 140)
        & (s_ >= 50)
        & (v >= 80)
        & (v <= 192)
        & (b >= g - 3)
    )

    water = (
        water_blue | water_teal
    ).mean()

    # 暖色: 赤>緑>青(茶・オレンジ系の段彩色)
    warm = (
        (r > g)
        & (g > b)
        & (r - b > 25)
    ).mean()

    # 黄色: 赤・緑が高く青が低い(中標高の段彩色)
    yellow = (
        (r > 175)
        & (g > 175)
        & (b < 175)
        & (np.abs(r - g) < 35)
    ).mean()

    # オリーブ色: 彩度が高く青だけ低い(濃淡変更後の中標高色)
    # 黄色ルール(緑>175)とは重ならないよう緑は175以下に限る
    olive = (
        (h <= 52)
        & (s_ >= 100)
        & (v >= 80)
        & (g <= 175)
        & (b < g - 60)
    ).mean()

    elev = warm + yellow + olive

    # 高峰色: 赤が緑より大きく勝つ画素
    # (最も高い標高帯の段彩色)
    peak = (
        (r - g > 30)
        & (r > g)
        & (g > b)
    ).mean()

    return (
        float(water),
        float(min(elev, 1.0)),
        float(warm),
        float(peak),
    )


def _sub_water_fraction(image_file):
    """補助画像から水色ピクセルの割合を返す

    地理院地図系の画像を想定し、
    水面の淡い青 (青が高く、赤・緑より青い) を数える。
    標高段彩色の画像では検出できない内陸の湖沼を
    拾うために使う。
    """

    img = Image.open(
        image_file
    ).convert("RGBA")

    arr = np.array(img)

    valid = arr[
        arr[:, :, 3] > 0
    ]

    if len(valid) == 0:
        return 0.0

    r = valid[:, 0].astype(int)
    g = valid[:, 1].astype(int)
    b = valid[:, 2].astype(int)

    water = (
        (b >= 240)
        & (b - r >= 30)
        & (b - g >= 20)
    )

    return float(water.mean())


def classify_hex_image(
    image_file,
    road_score=0.0,
    river_score=0.0,
    hex_diameter_km=10.0,
    sub_image_file=None
):
    """タイル画像と道路・河川スコアから地形を決める

    山は仮判定で、後処理 apply_mountain_rules で
    山脈のコア以外を森に落とす。

    hex_diameter_km はそのマップのヘックス直径で、
    osm_provider.estimate_hex_diameter_km の値を渡す。
    (マップごとに変わるので固定値にしない)
    """

    # 河川スコアの閾値はヘックス直径に対する割合で決める
    marsh_river_score = (
        MARSH_RIVER_RATIO * hex_diameter_km
    )

    # 道路密度 (km/km2)
    # ヘックスの大きさに依らない指標にする
    hex_area_km2 = (
        HEX_AREA_FACTOR
        * hex_diameter_km ** 2
    )

    road_density = (
        road_score / hex_area_km2
        if hex_area_km2 > 0
        else 0.0
    )

    (
        water_frac,
        elev_frac,
        warm_frac,
        peak_frac,
    ) = _color_fractions(image_file)

    # 補助画像の水色の割合 (なければ 0)
    sub_water_frac = (
        _sub_water_fraction(
            sub_image_file
        )
        if sub_image_file
        else 0.0
    )

    if water_frac >= WATER_FRAC:
        return "water"

    # 補助画像で水面が大半なら水
    # (内陸の湖沼は段彩色では検出できないため)
    if sub_water_frac >= SUB_WATER_FRAC:
        return "water"

    # 道路密度が高い市街地・谷筋は平地
    if road_density >= PLAIN_DENSITY:
        return "plain"

    # 高峰色が多ければ山
    if peak_frac >= PEAK_RED_FRAC:
        return "mountain"

    # 補助画像で水面が一定割合あれば湖岸の沼
    if sub_water_frac >= SUB_MARSH_FRAC:
        return "marsh"

    # 標高色が多ければ仮の山
    if elev_frac >= ELEV_FRAC:
        return "mountain"

    if (
        water_frac >= MARSH_FRAC
        and river_score >= marsh_river_score
    ):
        return "marsh"

    # 平坦で主要道路が通る低地は農地の平地
    if (
        elev_frac < FARM_ELEV_MAX
        and road_density >= FARM_DENSITY
    ):
        return "plain"

    return "forest"


def apply_marsh_rules(results, hexes):
    """後処理: 海とつながっていない水ヘックス群(湖)を沼に変える。

    results: app.py の results リスト(各要素は id / terrain を持つ dict)
    hexes:   GPKG の GeoDataFrame(id, row_index, col_index, geometry)
    """

    terrain_by_id = {
        r["id"]: r["terrain"]
        for r in results
    }

    water_ids = {
        hid
        for hid, t in terrain_by_id.items()
        if t == "water"
    }

    if not water_ids:
        return

    row_min = hexes["row_index"].min()
    row_max = hexes["row_index"].max()
    col_min = hexes["col_index"].min()
    col_max = hexes["col_index"].max()

    # ヘックス同士の隣接表を作る
    sindex = hexes.sindex
    neighbors = {}

    for _, row in hexes.iterrows():

        hid = int(row["id"])

        cand = list(
            sindex.intersection(
                row.geometry.bounds
            )
        )

        ns = set()

        for c in cand:

            other = hexes.iloc[c]

            oid = int(other["id"])

            if oid == hid:
                continue

            if row.geometry.touches(
                other.geometry
            ) or row.geometry.intersects(
                other.geometry
            ):
                ns.add(oid)

        neighbors[hid] = ns

    border_ids = {
        int(row["id"])
        for _, row in hexes.iterrows()
        if row["row_index"] in (row_min, row_max)
        or row["col_index"] in (col_min, col_max)
    }

    # 水ヘックスの連結成分ごとに、海(盤端)に届くか判定する
    visited = set()

    for start in water_ids:

        if start in visited:
            continue

        stack = [start]
        component = set()

        while stack:

            cur = stack.pop()

            if cur in component:
                continue

            component.add(cur)

            stack.extend(
                n
                for n in neighbors.get(cur, set())
                if n in water_ids
            )

        visited |= component

        if component & border_ids:
            continue  # 海なので water のまま

        # 海につながっていない = 湖・沼
        for r in results:
            if r["id"] in component:
                r["terrain"] = "marsh"


def apply_mountain_rules(
    results,
    hexes,
    image_files
):
    """仮の山ヘックスを山脈のコアだけに絞る

    山と仮判定されたヘックスのうち、
    ・高峰色が多いもの
    ・標高色がほぼ全面で、低地から CORE_DEPTH 以上
      離れた山脈内部のもの
    だけを山に残し、山脈の周縁(山麓)は森にする。
    """

    from collections import deque

    info = {}

    for result in results:

        image_file = image_files.get(
            result["id"]
        )

        if image_file is None:
            continue

        info[result["id"]] = (
            _color_fractions(image_file)
        )

    # 標高色が多いヘックスの集合
    elev_ids = {
        hex_id
        for hex_id, (
            water_frac,
            elev_frac,
            warm_frac,
            peak_frac,
        ) in info.items()
        if elev_frac >= ELEV_FRAC
        and water_frac < WATER_FRAC
    }

    # 隣接関係
    hex_by_id = {}

    for _, row in hexes.iterrows():
        hex_by_id[int(row["id"])] = (
            row.geometry
        )

    neighbors = {
        hex_id: set()
        for hex_id in hex_by_id
    }

    sindex = hexes.sindex

    for _, row in hexes.iterrows():

        hex_id = int(row["id"])

        for cand in sindex.intersection(
            row.geometry.bounds
        ):

            other = hexes.iloc[cand]

            other_id = int(other["id"])

            if other_id == hex_id:
                continue

            if row.geometry.touches(
                other.geometry
            ):
                neighbors[hex_id].add(
                    other_id
                )

    # 低地からの距離 (BFS)
    depth = {
        hex_id: 0
        for hex_id in hex_by_id
        if hex_id not in elev_ids
    }

    queue = deque(depth.keys())

    while queue:

        current = queue.popleft()

        for nxt in neighbors[current]:

            if nxt not in depth:

                depth[nxt] = (
                    depth[current] + 1
                )

                queue.append(nxt)

    for result in results:

        if result["terrain"] != "mountain":
            continue

        hex_id = result["id"]

        if hex_id not in info:
            continue

        (
            water_frac,
            elev_frac,
            warm_frac,
            peak_frac,
        ) = info[hex_id]

        # 高峰色が多いものは山のまま
        if peak_frac >= PEAK_RED_FRAC:
            continue

        # 山脈内部のコアは山のまま
        if (
            elev_frac >= CORE_ELEV_FRAC
            and warm_frac >= CORE_WARM_FRAC
            and depth.get(hex_id, 0)
            >= CORE_DEPTH
        ):
            continue

        result["terrain"] = "forest"

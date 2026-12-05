import hashlib
import json
import os
from pathlib import Path

import osmnx as ox
import geopandas as gpd
import requests

from collections import Counter
from dataclasses import dataclass
from shapely.geometry import LineString, MultiLineString
from shapely.ops import linemerge, unary_union
from progress import start_task, end_task, check_cancel


OVERPASS_API_URL = "https://overpass-api.de/api/interpreter"

# ==================================================
# 設定
# ==================================================

def estimate_hex_diameter_km(hexes):

    sample = hexes.iloc[0]

    diameter_m = (
        sample["right"]
        - sample["left"]
    )

    return round(
        diameter_m / 1000.0,
        2
    )

# ==================================================
# ヘックスの大きさに応じた、道路・河川の取得条件
# ==================================================
# ヘックスの直径(estimate_hex_diameter_km。角から角まで)で、区分が自動で決まる。
# 区分: 全国(30km以上) / 広域(8km以上。関東は11.55km) / 県(2.5km以上) / 市(0.8km以上) / 市街地

@dataclass(frozen=True)
class ScaleProfile:
    label: str
    min_diameter_km: float      # この大きさ以上なら、この区分
    road_highway: tuple         # 取得する道路の種類(OSM の highway)
    road_named_only: bool       # True なら、名前のある道路だけ
    road_min_hex_count: int     # この数以上のマスを通る道路だけ残す
    river_waterway: tuple       # 取得する川の種類(OSM の waterway)
    river_named_only: bool
    river_min_hex_count: int
    river_merge_by_name: bool   # True なら、同じ名前の区間をつなげて1本にしてから数える


SCALE_PROFILES = (
    ScaleProfile("全国", 30.0,
                 ("motorway",), True, 3,
                 ("river",), True, 3, True),
    ScaleProfile("広域", 8.0,
                 ("motorway", "trunk", "primary"), True, 5,
                 ("river",), True, 5, False),   # 河川: 区間ごとに数える(関東で4本になる、いまの処理)
    ScaleProfile("県", 2.5,
                 ("motorway", "trunk", "primary", "secondary"), True, 4,
                 ("river",), True, 3, True),
    ScaleProfile("市", 0.8,
                 ("motorway", "trunk", "primary", "secondary", "tertiary"), False, 4,
                 ("river", "canal", "stream"), True, 3, True),
    ScaleProfile("市街地", 0.0,
                 ("motorway", "trunk", "primary", "secondary", "tertiary",
                  "unclassified", "residential"), False, 4,
                 ("river", "canal", "stream", "drain", "ditch"), False, 3, True),
)


def profile_for(hex_diameter_km):
    """ヘックスの直径(km)から区分を決める。境目の値は、大きい方の区分に入る"""
    if not hex_diameter_km > 0:
        raise ValueError(
            f"hex_diameter_km が正しくありません: {hex_diameter_km}"
        )

    for p in SCALE_PROFILES:
        if hex_diameter_km >= p.min_diameter_km:
            return p

    return SCALE_PROFILES[-1]


def get_profile(hexes):
    return profile_for(estimate_hex_diameter_km(hexes))


def get_road_types(hexes):
    return list(get_profile(hexes).road_highway)


def get_river_types(hexes):
    return list(get_profile(hexes).river_waterway)

# ==================================================
# utility
# ==================================================

def _empty_gdf(crs):

    return gpd.GeoDataFrame(
        geometry=[],
        crs=crs
    )


PREFECTURAL_MARKERS = (
    "都道", "道道", "府道", "県道", "主要地方道", "一般県道",
)


def _route_type(network, name, official_name="", ref="", operator=""):
    network = str(network or "").lower()
    name = str(name or "").strip()
    official_name = str(official_name or "").strip()
    ref = str(ref or "").strip()
    operator = str(operator or "").strip()

    if (
        "jp:national" in network
        or name.startswith("国道")
        or official_name.startswith(("国道", "一般国道"))
    ):
        return "national"
    if (
        "jp:prefectural" in network
        or "prefectural" in network
        or network in ("一般県道", "主要地方道")
        or operator.endswith(("都", "道", "府", "県"))
        or any(
            marker in name or marker in official_name
            for marker in PREFECTURAL_MARKERS
        )
    ):
        return "prefectural"
    if (
        "expressway" in network
        or "highway" in network
        or network.startswith("jp:e")
        or (ref.startswith("E") and ref[1:].isdigit())
        or "自動車道" in name
        or "自動車道" in official_name
    ):
        return "highway"
    return None


def _strip_up_down(name):
    """高速道路の「上り」「下り」表記を落として、上下線を1路線にまとめる"""
    name = str(name or "").strip()
    for suffix in ("（上り）", "（下り）", "(上り)", "(下り)", "上り", "下り"):
        if name.endswith(suffix):
            name = name[: -len(suffix)].strip()
    return name


def _canonical_route_name(road_type, name, ref, official_name=""):
    name = str(name or "").strip()
    ref = str(ref or "").strip().split(";")[0].strip()
    official_name = str(official_name or "").strip()

    if road_type == "national":
        # バイパス等の別名も、ref から一律「国道○号」に統合する
        if ref:
            return f"国道{ref}号"
        return name or official_name
    if road_type == "highway":
        base = name or official_name or (f"高速道路{ref}" if ref else "")
        return _strip_up_down(base)
    if road_type == "prefectural":
        # 県道は番号だけでは他県と衝突するため、正式名称を正規名にする
        if official_name:
            return official_name
        if name and name != ref:
            return name
        if ref:
            return f"県道{ref}号"
        return name
    return name or official_name or ref


def _parse_road_route_members(payload):
    way_routes = {}
    priority = {
        "national": 0,
        "prefectural": 1,
        "highway": 2,
        None: 3,
    }

    for relation in payload.get("elements", []):
        if relation.get("type") != "relation":
            continue
        tags = relation.get("tags", {})
        if tags.get("route") != "road":
            continue

        name = tags.get("name", "")
        official_name = tags.get("official_name", "")
        road_type = _route_type(
            tags.get("network"),
            name,
            official_name,
            tags.get("ref"),
            tags.get("operator"),
        )
        route_name = _canonical_route_name(
            road_type,
            name,
            tags.get("ref"),
            official_name,
        )
        if not route_name:
            continue

        route = {
            "name": route_name,
            "type": road_type,
            "network": tags.get("network", ""),
            "ref": tags.get("ref", ""),
            "official_name": official_name,
        }
        for member in relation.get("members", []):
            if member.get("type") != "way":
                continue
            try:
                way_id = int(member["ref"])
            except (KeyError, TypeError, ValueError):
                continue

            existing = way_routes.get(way_id)
            if (
                existing is None
                or priority[road_type] < priority[existing["type"]]
            ):
                way_routes[way_id] = route

    return way_routes


def _load_road_route_members(bbox, cache_dir=None):
    west, south, east, north = bbox
    cache_path = None
    if cache_dir:
        cache_key = ",".join(f"{coordinate:.7f}" for coordinate in bbox)
        cache_name = hashlib.sha256(
            cache_key.encode("ascii")
        ).hexdigest()
        cache_path = Path(cache_dir) / f"road_routes_v2_{cache_name}.json"
        if cache_path.exists():
            cached_routes = json.loads(
                cache_path.read_text(encoding="utf-8")
            )
            return {
                int(way_id): route
                for way_id, route in cached_routes.items()
            }

    query = (
        "[out:json][timeout:180];"
        f'relation["route"="road"]'
        f"({south:.7f},{west:.7f},{north:.7f},{east:.7f});"
        "out body;"
    )
    response = requests.post(
        OVERPASS_API_URL,
        data={"data": query},
        headers={"User-Agent": "hexmap/1.0"},
        timeout=180,
    )
    response.raise_for_status()
    way_routes = _parse_road_route_members(response.json())

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(way_routes, ensure_ascii=False),
            encoding="utf-8",
        )
    return way_routes


def _way_id_from_feature(index, row):
    osmid = row.get("osmid")
    if isinstance(osmid, (int, str)):
        try:
            return int(osmid)
        except ValueError:
            pass

    if isinstance(index, tuple):
        index = index[-1]
    try:
        return int(index)
    except (TypeError, ValueError):
        return None


def _highway_road_type(highway):
    if isinstance(highway, (list, tuple, set)):
        is_motorway = any(
            value in ("motorway", "motorway_link")
            for value in highway
        )
    else:
        is_motorway = highway in ("motorway", "motorway_link")
    return "highway" if is_motorway else ""


def _text(value):
    """タグ値を文字列にそろえる(NaN は空文字、リストは最初の要素)"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        for item in value:
            text = _text(item)
            if text:
                return text
        return ""
    if isinstance(value, float) and value != value:
        return ""
    return str(value).strip()


def _classify_way(original_name, official_name, ref, highway):
    """リレーションに属さないウェイを、ウェイ自身のタグから分類する。
    (名前, road_type) を返す"""
    name = _text(original_name)
    official_name = _text(official_name)
    ref = _text(ref).split(";")[0].strip()
    highway_type = _highway_road_type(highway)

    if official_name.startswith(("国道", "一般国道")):
        if ref.isdigit():
            return f"国道{ref}号", "national"
        return official_name, "national"
    if any(
        marker in official_name
        for marker in PREFECTURAL_MARKERS
    ):
        return official_name, "prefectural"
    if "自動車道" in official_name:
        return _strip_up_down(official_name), "highway"
    if highway_type == "highway":
        return _strip_up_down(name), "highway"
    if ref.isdigit():
        highway_values = (
            highway
            if isinstance(highway, (list, tuple, set))
            else [highway]
        )
        highway_values = {
            _text(value) for value in highway_values if _text(value)
        }
        if highway_values and highway_values <= {"trunk"}:
            return f"国道{ref}号", "national"
        if name.endswith("線"):
            return name, "prefectural"
    return name, highway_type


def _apply_road_route_members(roads, way_routes):
    roads = roads.copy()

    # 置き換え前の名前は name_orig に残す
    if "name_orig" not in roads.columns:
        roads["name_orig"] = (
            roads["name"] if "name" in roads.columns else ""
        )

    if roads.empty:
        if "road_type" not in roads.columns:
            roads["road_type"] = ""
        return roads

    if not way_routes:
        way_routes = {}

    had_name = "name" in roads.columns

    names = []
    road_types = []
    for index, row in roads.iterrows():
        route = way_routes.get(_way_id_from_feature(index, row))
        original_name = row.get("name")
        if route is not None:
            route_name = route["name"] or original_name
            route_type = (
                route["type"] or _highway_road_type(row.get("highway"))
            )
            if route_type == "prefectural":
                # リレーション名より、ウェイの正式名称を正規名にする
                official_name = _text(row.get("official_name"))
                if official_name and any(
                    marker in official_name
                    for marker in PREFECTURAL_MARKERS
                ):
                    route_name = official_name
            if route_type == "highway":
                route_name = _strip_up_down(route_name)
            names.append(route_name)
            road_types.append(route_type)
        else:
            way_name, way_type = _classify_way(
                original_name,
                row.get("official_name"),
                row.get("ref"),
                row.get("highway"),
            )
            names.append(way_name if way_name else original_name)
            road_types.append(way_type)

    # 元々 name 列が無い場合は、名前が付いた行があるときだけ列を作る
    if had_name or any(
        isinstance(name, str) and name for name in names
    ):
        roads["name"] = names
    roads["road_type"] = road_types
    return roads

# ==================================================
# OSM取得
# ==================================================

def load_osm_features(
    hexes_gdf,
    cache_dir=None,
    cancel_event=None
):

    if hexes_gdf.empty:
        raise ValueError(
            "ヘックスGeoDataFrameが空です"
        )

    ox.settings.log_console = True
    ox.settings.use_cache = True

    if cache_dir:

        os.makedirs(
            cache_dir,
            exist_ok=True
        )

        ox.settings.cache_folder = (
            cache_dir
        )
    ox.settings.overpass_rate_limit = False
    ox.settings.requests_timeout = 180

    original_crs = hexes_gdf.crs

    start_task(
        "OSM取得範囲の座標変換"
    )

    hexes_4326 = (
        hexes_gdf.to_crs(
            epsg=4326
        )
    )

    west, south, east, north = (
        hexes_4326.total_bounds
    )

    end_task(
        "OSM取得範囲の座標変換"
    )

    bbox = (
        west,
        south,
        east,
        north
    )

    # ----------------------------------

    road_types = get_road_types(hexes_gdf)

    print(
        "対象道路:",
        ", ".join(road_types)
    )

    check_cancel(cancel_event)

    start_task(
        "OSM主要道路取得"
    )

    try:

        roads = (
            ox.features_from_bbox(
                bbox=bbox,
                tags={
                    "highway":
                    road_types
                }
            )
        )

        roads = roads[
            roads.geometry.geom_type.isin(
                [
                    "LineString",
                    "MultiLineString"
                ]
            )
        ].copy()

        roads = roads.to_crs(
            original_crs
        )

        if not roads.empty:
            try:
                route_members = _load_road_route_members(
                    bbox,
                    cache_dir=cache_dir,
                )
                roads = _apply_road_route_members(
                    roads,
                    route_members,
                )
            except (requests.RequestException, ValueError, OSError) as exc:
                print(
                    "道路ルートリレーション取得失敗。"
                    "ウェイ名と highway タグで続行します:",
                    exc,
                )
                roads = _apply_road_route_members(roads, {})

    except Exception as exc:

        print(
            "道路取得失敗:",
            exc
        )

        roads = _empty_gdf(
            original_crs
        )

    end_task(
        "OSM主要道路取得"
    )

    # ----------------------------------

    profile = get_profile(hexes_gdf)

    river_types = get_river_types(hexes_gdf)

    print(
        "対象河川:",
        ", ".join(river_types)
    )

    check_cancel(cancel_event)

    start_task(
        "OSM主要河川取得"
    )

    try:

        rivers = (
            ox.features_from_bbox(
                bbox=bbox,
                tags={
                    "waterway":
                    river_types
                }
            )
        )

        rivers = rivers[
            rivers.geometry.geom_type.isin(
                [
                    "LineString",
                    "MultiLineString"
                ]
            )
        ].copy()

        if (
            profile.river_named_only
            and "name" in rivers.columns
        ):

            rivers = rivers[
                rivers["name"].notna()
            ]

        rivers = rivers.to_crs(
            original_crs
        )

    except Exception as exc:

        print(
            "河川取得失敗:",
            exc
        )

        rivers = _empty_gdf(
            original_crs
        )

    end_task(
        "OSM主要河川取得"
    )

    check_cancel(cancel_event)

    return roads, rivers

# ==================================================
# score
# ==================================================

def calc_linear_score(
    hex_geom,
    features
):

    if features.empty:
        return 0.0

    clipped = gpd.clip(
        features,
        gpd.GeoSeries(
            [hex_geom],
            crs=features.crs
        )
    )

    if clipped.empty:
        return 0.0

    return round(
        clipped.length.sum()
        / 1000.0,
        2
    )

def calc_road_score(
    hex_geom,
    roads
):
    return calc_linear_score(
        hex_geom,
        roads
    )

def calc_river_score(
    hex_geom,
    rivers
):
    return calc_linear_score(
        hex_geom,
        rivers
    )

# ==================================================
# network
# ==================================================
def _line_parts(geom) -> list[LineString]:
    """geometry から LineString だけを取り出す(点・面・空は捨てる)"""
    if geom is None or geom.is_empty:
        return []
    t = geom.geom_type
    if t == "LineString":
        return [geom]
    if t in ("MultiLineString", "GeometryCollection"):
        return [p for g in geom.geoms for p in _line_parts(g)]
    return []


def _merge_geoms(geoms):
    """つながる線をまとめて、LineString のリストで返す"""
    lines = [p for g in geoms for p in _line_parts(g)]
    if not lines:
        return []
    u = unary_union(lines)
    parts = _line_parts(u)
    if len(parts) <= 1:      # 線が1本だけのとき linemerge は使えない
        return parts
    return _line_parts(linemerge(MultiLineString(parts)))


def merge_lines(lines_gdf, name_col=None):
    """同じ名前の線と、名前のない線を、それぞれつなげて長い線にする。
    結果は (name, geometry) の GeoDataFrame"""
    rows = []

    name_columns = (
        [name_col] if isinstance(name_col, str)
        else list(name_col or ["name"])
    )

    def add(values, geoms):
        attributes = dict(zip(name_columns, values))
        rows.extend(
            {**attributes, "geometry": part}
            for part in _merge_geoms(geoms)
        )

    grouped_lines = lines_gdf.copy()
    for column in name_columns:
        if column not in grouped_lines.columns:
            grouped_lines[column] = None

    named_mask = grouped_lines[name_columns].notna().any(axis=1)
    if named_mask.any():
        for key, group in grouped_lines[named_mask].groupby(
            name_columns,
            dropna=False,
        ):
            values = key if isinstance(key, tuple) else (key,)
            add(values, group.geometry)
    unnamed = grouped_lines[~named_mask]
    if not unnamed.empty:
        add((None,) * len(name_columns), unnamed.geometry)
    return gpd.GeoDataFrame(
        rows,
        columns=[*name_columns, "geometry"],
        geometry="geometry",
        crs=lines_gdf.crs,
    )

def build_paths(
    lines_gdf,
    hexes_gdf,
    min_hex_count,
    names=None,
    road_types=None,
):

    paths = []

    if lines_gdf.empty:
        return paths

    hex_index = (
        hexes_gdf.sindex
    )

    for idx, geom in enumerate(
        lines_gdf.geometry
    ):

        candidate_ids = list(
            hex_index.intersection(
                geom.bounds
            )
        )

        if not candidate_ids:
            continue

        candidates = (
            hexes_gdf.iloc[
                candidate_ids
            ]
        )

        crossed = candidates[
            candidates.intersects(
                geom
            )
        ]

        if crossed.empty:
            continue

        tmp = []

        for _, row in crossed.iterrows():

            center = (
                row.geometry.centroid
            )

            tmp.append(
                (
                    geom.project(
                        center
                    ),
                    int(
                        row["id"]
                    )
                )
            )

        tmp.sort()

        path = []

        for _, hid in tmp:

            if (
                not path
                or path[-1] != hid
            ):
                path.append(hid)

        if len(path) < min_hex_count:
            continue

        if names is None:

            paths.append(path)

        else:

            road = {"name": names[idx]}
            if road_types is not None:
                road["type"] = road_types[idx]
            road["path"] = path
            paths.append(road)

    return paths

# ==================================================
# public
# ==================================================

def _names(gdf):
    """名前のない線は、空文字にする"""

    if "name" not in gdf.columns:
        return [""] * len(gdf)

    return [
        n if isinstance(n, str) else ""
        for n in gdf["name"]
    ]

def build_road_paths(roads, hexes):

    p = get_profile(hexes)

    if roads.empty:
        return []

    roads = roads.copy()
    if "road_type" not in roads.columns:
        highway_tags = (
            roads["highway"]
            if "highway" in roads
            else [""] * len(roads)
        )
        roads["road_type"] = [
            _highway_road_type(highway)
            for highway in highway_tags
        ]

    if p.road_named_only and "name" in roads.columns:

        roads = roads[roads["name"].notna()]

        if roads.empty:
            return []

    merged = merge_lines(roads, name_col=["name", "road_type"])

    paths = build_paths(
        merged,
        hexes,
        p.road_min_hex_count,
        names=_names(merged),
        road_types=merged["road_type"].tolist(),
    )

    unique_paths = []
    seen_paths = set()

    for road in paths:
        path = tuple(road["path"])
        path_key = min(path, path[::-1])

        if path_key in seen_paths:
            continue

        seen_paths.add(path_key)
        unique_paths.append(road)

    return unique_paths

def build_river_paths(
    rivers,
    hexes
):

    p = get_profile(hexes)

    if rivers.empty:
        return []

    if p.river_named_only and "name" in rivers.columns:

        rivers = rivers[rivers["name"].notna()]

        if rivers.empty:
            return []

    if p.river_merge_by_name:

        rivers = merge_lines(
            rivers,
            name_col="name"
        )

    paths = build_paths(
        rivers,
        hexes,
        p.river_min_hex_count,
        names=_names(rivers)
    )

    # 同じ河川名が複数ある場合は
    # 利根川1、利根川2 のように番号を付ける
    # (1つだけの場合と、名前のない場合は何も付けない)

    counts = Counter(
        p_["name"] for p_ in paths
    )

    seen = Counter()

    for p_ in paths:

        if p_["name"] and counts[p_["name"]] > 1:

            seen[p_["name"]] += 1

            p_["name"] = (
                f"{p_['name']}{seen[p_['name']]}"
            )

    return paths

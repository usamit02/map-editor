import json
from pathlib import Path

# 元のJSONファイルパス（ローカルのファイル名に合わせて変更してください）
INPUT_FILE = Path("town.json")

# 出力ファイルパス
OUT_PREF = Path("pref.json")
OUT_CITY = Path("city.json")
OUT_TOWN = Path("town_cleaned.json")

# 政令指定都市（20市）のJISコード一覧
DESIGNATED_CITIES = {
    "1100",   # 札幌市
    "4100",   # 仙台市
    "11100",  # さいたま市
    "12100",  # 千葉市
    "14100",  # 横浜市
    "14130",  # 川崎市
    "14150",  # 相模原市
    "15100",  # 新潟市
    "22100",  # 静岡市
    "22130",  # 浜松市
    "23100",  # 名古屋市
    "26100",  # 京都市
    "27100",  # 大阪市
    "27140",  # 堺市
    "28100",  # 神戸市
    "33100",  # 岡山市
    "34100",  # 広島市
    "40100",  # 北九州市
    "40130",  # 福岡市
    "43100",  # 熊本市
}

def main():
    with INPUT_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)

    prefs = []
    cities = []
    towns = []

    for item in data:
        code = str(item.get("jiscode", ""))
        # 都道府県（末尾が000、かつ4〜5桁）
        if code.endswith("000") and len(code) in (4, 5):
            prefs.append(item)
        # 政令指定都市の親レコード
        elif code in DESIGNATED_CITIES:
            cities.append(item)
        # 市町村および政令指定都市の行政区（特別区含む）
        else:
            towns.append(item)

    for path, content in [
        (OUT_PREF, prefs),
        (OUT_CITY, cities),
        (OUT_TOWN, towns),
    ]:
        with path.open("w", encoding="utf-8") as f:
            json.dump(content, f, ensure_ascii=False, indent=2)

    print(f"完了しました:")
    print(f"  - {OUT_PREF}: {len(prefs)} 件")
    print(f"  - {OUT_CITY}: {len(cities)} 件")
    print(f"  - {OUT_TOWN}: {len(towns)} 件")

    # 人口合計の検算
    pref_pop = sum(x["population"] or 0 for x in prefs)
    town_pop = sum(x["population"] or 0 for x in towns)
    print(f"都道府県 人口合計: {pref_pop:,}")
    print(f"市町村   人口合計: {town_pop:,}（浜松市3区の人口入力前）")
    print(f"差分             : {pref_pop - town_pop:,}")

if __name__ == "__main__":
    main()

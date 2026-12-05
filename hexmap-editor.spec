# -*- mode: python ; coding: utf-8 -*-
# ヘックスマップ編集アプリの PyInstaller 設定 (onefolder 形式・exe は1本)
#
# 編集アプリ (main.py) を入口とし、newmap (hexmap) のコードも同じ exe に
# 含める。exe が --run-newmap 引数で起動された場合は hexmap として動作する
# (main.py の __main__ ブロックで振り分け)。
#
# ビルド: build.bat を実行するか、リポジトリのルートで
#   python -m PyInstaller --noconfirm hexmap-editor.spec
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = [
    # newmap のモジュール群 (main.py から動的に import するため明示する)
    "app",
    "grid_provider",
    "gsi_provider",
    "osm_provider",
    "progress",
    "terrain_provider",
    "tile_exporter",
]

# 地理空間系パッケージはデータファイル (座標変換用の DB 等) や
# ネイティブライブラリを同梱しないと実行時に動かないため、丸ごと収集する
for _pkg in ("geopandas", "osmnx", "pyogrio", "fiona", "shapely",
             "pyproj", "certifi"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception:
        pass

a = Analysis(
    ["main.py"],
    pathex=["newmap"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="hexmap-editor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="hexmap-editor",
)

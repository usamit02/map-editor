@echo off
chcp 65001 > nul
cd /d %~dp0
setlocal

rem ============================================================
rem  ヘックスマップ編集アプリのビルド
rem  このファイルをダブルクリックすると、PyInstaller で
rem  exe 化し、配布用フォルダと hexmap-editor.zip を作ります。
rem  成果物: dist\hexmap-editor\ (配布フォルダ一式)
rem          hexmap-editor.zip  (Releases へ置く zip)
rem ============================================================

echo 依存パッケージをインストールします...
python -m pip install -r newmap\requirements.txt pillow pyinstaller
if errorlevel 1 goto :error

echo.
echo PyInstaller でビルドします (数分かかります)...
python -m PyInstaller --noconfirm --clean hexmap-editor.spec
if errorlevel 1 goto :error

echo.
echo 配布フォルダを整えます...
rem 拠点データ (data\) を exe の隣へコピーする
xcopy /E /I /Y data dist\hexmap-editor\data
if errorlevel 1 goto :error
rem newmap のデータ置き場 (生成結果・キャッシュ用フォルダ) を作る
if not exist dist\hexmap-editor\newmap\data\output mkdir dist\hexmap-editor\newmap\data\output
if not exist dist\hexmap-editor\newmap\cache mkdir dist\hexmap-editor\newmap\cache

echo.
echo zip 化します...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\hexmap-editor' -DestinationPath 'hexmap-editor.zip' -Force"
if errorlevel 1 goto :error

echo.
echo 完了しました: hexmap-editor.zip
echo dist\hexmap-editor\hexmap-editor.exe を起動して動作を確認してください。
pause
exit /b 0

:error
echo.
echo エラーが発生しました。上の表示を確認してください。
pause
exit /b 1

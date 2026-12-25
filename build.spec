# PyInstaller 스펙 (onedir). 빌드: pyinstaller build.spec
# 산출물: dist/screen-translater/screen-translater.exe
#
# 주의: jamdict DB(~325MB)는 번들 안 함 — 런타임에 ~/.jamdict 에서 받음
# (`python tools/setup_jamdict_db.py` 1회 실행).

from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []
datas += [("dictionary/hanja_kr.json", "dictionary")]

# 데이터/네이티브 의존성 수집 (PySide6/PIL 은 PyInstaller 기본 훅에 위임)
for pkg in (
    "fugashi",
    "unidic_lite",
    "jamdict",
    "chirptext",
    "puchikarui",
    "jaconv",
):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as e:  # 미설치 패키지는 건너뜀
        print(f"[build.spec] collect_all skipped {pkg}: {e}")

hiddenimports += ["pynput.keyboard._win32", "pynput.mouse._win32"]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PyQt6", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="screen-translater",
    console=True,        # 콘솔에 "준비 완료"/오류 로그 표시
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="screen-translater",
)

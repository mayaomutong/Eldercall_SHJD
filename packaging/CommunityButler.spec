# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).parent
speech_data, speech_binaries, speech_imports = collect_all('sherpa_onnx')
a = Analysis(
    [str(ROOT / 'run_butler.py')],
    pathex=[str(ROOT)], binaries=speech_binaries,
    datas=[(str(ROOT / 'community_butler/assets'), 'community_butler/assets')]
          + speech_data + collect_data_files('tzdata') + collect_data_files('certifi'),
    hiddenimports=speech_imports + ['uvicorn.logging', 'uvicorn.loops.auto',
        'uvicorn.protocols.http.auto', 'uvicorn.protocols.http.h11_impl',
        'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan.on'],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
              'PySide6.QtWebEngineQuick', 'PySide6.QtQml', 'PySide6.QtQuick', 'pytest'],
    noarchive=False, optimize=0,
)
# The builder's PATH can contain Poppler's ICU 78, which has a different ABI
# from the Windows ICU imported by Qt. Qt uses the OS library; ship neither
# Poppler's icuuc.dll nor its orphaned data DLL. check_bundle.py checks imports.
a.binaries = [entry for entry in a.binaries
              if Path(entry[0]).name.lower() not in {'icuuc.dll', 'icuin.dll', 'icudt78.dll'}]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='CommunityButler',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='CommunityButler')

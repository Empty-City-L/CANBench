# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：单文件、无控制台、内置图标。"""

block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('assets/app.ico', 'assets'), ('assets/app.png', 'assets')],
    hiddenimports=[
        'bench', 'bench.theme', 'bench.canbus', 'bench.link', 'bench.codecs',
        'bench.serialscan', 'bench.bitrate', 'bench.decoders', 'bench.demo',
        'bench.stats',
        'bench.ui', 'bench.ui.widgets', 'bench.ui.main_window', 'bench.ui.can_page',
        'bench.ui.serial_page', 'bench.ui.tools_page',
        'serial.tools.list_ports',
        'serial.serialwin32', 'serial.urlhandler.protocol_loop',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'unittest', 'pydoc', 'doctest', 'test', 'distutils',
        'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtQuick',
        'PySide6.QtQml', 'PySide6.Qt3DCore', 'PySide6.QtMultimedia',
        'PySide6.QtCharts', 'PySide6.QtDataVisualization', 'PySide6.QtPdf',
        'PySide6.QtSql', 'PySide6.QtTest', 'PySide6.QtBluetooth',
        'PySide6.QtNetworkAuth', 'PySide6.QtSensors', 'PySide6.QtSerialBus',
        'PySide6.QtPositioning', 'PySide6.QtTextToSpeech', 'PySide6.QtOpenGL',
        'PySide6.QtDesigner', 'PySide6.QtHelp', 'PySide6.QtUiTools',
    ] + ['numpy', 'pandas', 'matplotlib', 'PIL'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='CANBench',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets\\app.ico'],
)

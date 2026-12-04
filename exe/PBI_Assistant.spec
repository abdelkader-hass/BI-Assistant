# PyInstaller spec for PBI Assistant.
# ONEFILE=1 (env) -> single PBI_Assistant.exe ; otherwise a one-folder build.
import os
import re
from PyInstaller.utils.hooks import collect_submodules

ONEFILE = os.environ.get("ONEFILE") == "1"

# Qt parts the app never uses (it only needs Widgets + WebEngine + WebChannel).
DROP = re.compile(
    r"Qt6(Quick3D|QuickControls2|QuickDialogs2|QuickTest|QuickTimeline|QuickVectorImage|QuickParticles|"
    r"QuickEffects|QuickLayouts|Multimedia|Sensors|SerialPort|SpatialAudio|TextToSpeech|RemoteObjects|"
    r"StateMachine|ShaderTools|Test|Pdf|Bluetooth|Nfc|Charts|DataVisualization|Graphs|Designer|Help|Sql|"
    r"Svg|WebEngineQuick|WebSockets)"
    r"|[\\/]qml[\\/]|__pycache__"
    r"|[\\/]translations[\\/](?!qtwebengine_locales[\\/](en-US|en-GB|fr)\.pak)"
    r"|[\\/]plugins[\\/](multimedia|sqldrivers|sensors|position|texttospeech|qmltooling|designer|canbus|"
    r"generic|networkinformation|tls[\\/]qopensslbackend)",
    re.I,
)


def keep(entry):
    return not DROP.search(entry[0])


a = Analysis(
    ["run.py"],
    pathex=[],
    datas=[("app/web", "web"), ("assets/icon.png", "assets"), ("kit", "kit")],
    hiddenimports=collect_submodules("markdown"),
    excludes=["tkinter", "PyQt6.QtQml", "PyQt6.QtQuick", "PyQt6.QtMultimedia", "PyQt6.QtSql",
              "PyQt6.QtTest", "PyQt6.QtPdf", "PyQt6.Qt3DCore", "PyQt6.QtBluetooth"],
    noarchive=False,
)
a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]

pyz = PYZ(a.pure)

if ONEFILE:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
              name="PBI_Assistant", icon="assets/icon.ico", console=False,
              upx=False, runtime_tmpdir=None)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
              name="PBI_Assistant", icon="assets/icon.ico", console=False, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="PBI_Assistant", upx=False)

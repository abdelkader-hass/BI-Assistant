"""Draws the app icon (sky-blue tile with a bar chart) to assets/icon.png and icon.ico."""
import sys
from pathlib import Path
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter

app = QGuiApplication(sys.argv)
out = Path(__file__).parent
img = QImage(256, 256, QImage.Format.Format_ARGB32)
img.fill(Qt.GlobalColor.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.RenderHint.Antialiasing)
g = QLinearGradient(0, 0, 256, 256)
g.setColorAt(0, QColor("#38BDF8")); g.setColorAt(1, QColor("#0284C7"))
p.setBrush(g); p.setPen(Qt.PenStyle.NoPen)
p.drawRoundedRect(QRectF(8, 8, 240, 240), 56, 56)
p.setBrush(QColor("white"))
for x, top in ((52, 136), (110, 88), (168, 44)):
    p.drawRoundedRect(QRectF(x, top, 38, 212 - top), 10, 10)
p.end()
img.save(str(out / "icon.png"))
img.save(str(out / "icon.ico"))
print("ok", (out / "icon.ico").stat().st_size)

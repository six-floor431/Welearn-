"""应用图标与内置矢量 SVG 图标集(优先加载全新高清应用图标，兼容源码运行与单文件 EXE 打包)。"""
from __future__ import annotations

import struct
import sys
from pathlib import Path
from typing import Dict, Optional

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# 兜底矢量 Logo(与全新高清图标视觉一致: 深蓝极光渐变书页 + 对勾 + 翡翠星芒)
APP_LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <defs>
    <linearGradient id="bg" x1="0%" y1="100%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#1E1B4B"/>
      <stop offset="52%" stop-color="#2563EB"/>
      <stop offset="100%" stop-color="#06B6D4"/>
    </linearGradient>
    <linearGradient id="page" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#FFFFFF"/>
      <stop offset="100%" stop-color="#DBEAFE"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="26" fill="url(#bg)"/>
  <path d="M28 42 C28 38 32 36 37 37 L61 45 L61 88 L35 81 C30 80 28 77 28 73 Z" fill="url(#page)" opacity="0.96"/>
  <path d="M100 48 L100 73 C100 77 98 80 93 81 L67 88 L67 60" fill="none" stroke="#BFDBFE" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M51 64 L66 82 L101 44" fill="none" stroke="#FFFFFF" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M92 26 L94.5 32.5 L101 35 L94.5 37.5 L92 44 L89.5 37.5 L83 35 L89.5 32.5 Z" fill="#34D399"/>
</svg>"""

ICONS_SVG: Dict[str, str] = {
    "workbench": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <rect x="3" y="3" width="7" height="7" rx="1.5"/>
      <rect x="14" y="3" width="7" height="7" rx="1.5"/>
      <rect x="3" y="14" width="7" height="7" rx="1.5"/>
      <rect x="14" y="14" width="7" height="7" rx="1.5"/>
    </svg>""",
    "homework": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/>
      <rect x="9" y="3" width="6" height="4" rx="1"/>
      <path d="M9 14l2 2 4-4"/>
    </svg>""",
    "shield": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
      <path d="M9 12l2 2 4-4"/>
    </svg>""",
    "history": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="12" cy="12" r="9"/>
      <polyline points="12 7 12 12 15.5 14"/>
    </svg>""",
    "external_link": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>
      <polyline points="15 3 21 3 21 9"/>
      <line x1="10" y1="14" x2="21" y2="3"/>
    </svg>""",
    "repo": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="12" cy="12" r="10"/>
      <line x1="2" y1="12" x2="22" y2="12"/>
      <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>
    </svg>""",
    "play": """<svg viewBox="0 0 24 24" fill="{color}" stroke="{color}" stroke-width="1.5" stroke-linejoin="round">
      <polygon points="6 4 20 12 6 20 6 4"/>
    </svg>""",
    "pause": """<svg viewBox="0 0 24 24" fill="{color}" stroke="{color}" stroke-width="1.5">
      <rect x="6" y="4" width="4" height="16" rx="1"/>
      <rect x="14" y="4" width="4" height="16" rx="1"/>
    </svg>""",
    "stop": """<svg viewBox="0 0 24 24" fill="{color}" stroke="{color}" stroke-width="1.5">
      <rect x="5" y="5" width="14" height="14" rx="2"/>
    </svg>""",
    "skip": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <polygon points="5 4 15 12 5 20 5 4" fill="{color}"/>
      <line x1="19" y1="5" x2="19" y2="19"/>
    </svg>""",
    "refresh": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="23 4 23 10 17 10"/>
      <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
    </svg>""",
    "user": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/>
      <circle cx="12" cy="7" r="4"/>
    </svg>""",
    "logout": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>
      <polyline points="16 17 21 12 16 7"/>
      <line x1="21" y1="12" x2="9" y2="12"/>
    </svg>""",
    "sliders": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <line x1="4" y1="21" x2="4" y2="14"/>
      <line x1="4" y1="10" x2="4" y2="3"/>
      <line x1="12" y1="21" x2="12" y2="12"/>
      <line x1="12" y1="8" x2="12" y2="3"/>
      <line x1="20" y1="21" x2="20" y2="16"/>
      <line x1="20" y1="12" x2="20" y2="3"/>
      <line x1="1" y1="14" x2="7" y2="14"/>
      <line x1="9" y1="8" x2="15" y2="8"/>
      <line x1="17" y1="16" x2="23" y2="16"/>
    </svg>""",
    "download": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
      <polyline points="7 10 12 15 17 10"/>
      <line x1="12" y1="15" x2="12" y2="3"/>
    </svg>""",
    "trash": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="3 6 5 6 21 6"/>
      <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>
      <path d="M10 11v6"/>
      <path d="M14 11v6"/>
    </svg>""",
    "check": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="20 6 9 17 4 12"/>
    </svg>""",
    "book": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>
      <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>
    </svg>""",
    "eye": """<svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
      <circle cx="12" cy="12" r="3"/>
    </svg>""",
}


def _find_asset(filename: str) -> Optional[Path]:
    """定位内置静态资源文件(兼容 PyInstaller 解包目录与本地源码目录)。"""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / filename)
    candidates.append(Path(__file__).resolve().parent.parent / "assets" / filename)
    for path in candidates:
        if path.is_file():
            return path
    return None


def render_svg_pixmap(svg_text: str, size: int = 24) -> QPixmap:
    pixmap = QPixmap(QSize(size, size))
    pixmap.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return pixmap


def svg_icon(name: str, color: str = "#64748B", size: int = 18) -> QIcon:
    template = ICONS_SVG.get(name, ICONS_SVG["workbench"])
    svg_text = template.format(color=color)
    return QIcon(render_svg_pixmap(svg_text, size=size))


def app_logo_pixmap(size: int = 40) -> QPixmap:
    png_path = _find_asset("app_icon.png")
    if png_path is not None:
        pm = QPixmap(str(png_path))
        if not pm.isNull():
            return pm.scaled(
                size,
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
    return render_svg_pixmap(APP_LOGO_SVG, size=size)


def app_icon() -> QIcon:
    ico_path = _find_asset("app_icon.ico")
    if ico_path is not None:
        ic = QIcon(str(ico_path))
        if not ic.isNull():
            return ic
    png_path = _find_asset("app_icon.png")
    if png_path is not None:
        src = QPixmap(str(png_path))
        if not src.isNull():
            icon = QIcon()
            for sz in (16, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(
                    src.scaled(
                        sz,
                        sz,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            return icon
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128):
        icon.addPixmap(render_svg_pixmap(APP_LOGO_SVG, size=sz))
    return icon


def export_app_ico(output_path: Path) -> Path:
    """将应用高清图标导出为多尺寸 Windows .ico 文件，供打包 EXE 使用。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    prebuilt_ico = _find_asset("app_icon.ico")
    if prebuilt_ico is not None and prebuilt_ico.resolve() != output_path.resolve():
        output_path.write_bytes(prebuilt_ico.read_bytes())
        return output_path

    png_path = _find_asset("app_icon.png")
    src_img = QImage(str(png_path)) if png_path is not None else QImage()

    sizes = [16, 24, 32, 48, 64, 128, 256]
    images_bytes = []
    for sz in sizes:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not src_img.isNull():
            scaled = src_img.scaled(
                sz,
                sz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.save(buf, "PNG")
        else:
            render_svg_pixmap(APP_LOGO_SVG, size=sz).save(buf, "PNG")
        images_bytes.append((sz, bytes(buf.data())))

    header = struct.pack("<HHH", 0, 1, len(images_bytes))
    offset = 6 + 16 * len(images_bytes)
    entries = bytearray()
    payload = bytearray()
    for sz, png in images_bytes:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    output_path.write_bytes(header + bytes(entries) + bytes(payload))
    return output_path

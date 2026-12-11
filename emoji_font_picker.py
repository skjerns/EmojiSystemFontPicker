#!/usr/bin/env python3
"""
Emoji Font Picker – choose the system-wide emoji font (fontconfig) on Linux/KDE Plasma.

Shows a row of frequently used emojis for every installed colour-emoji font and
for a set of popular fonts that are *not* installed (Apple, Discord/Twemoji,
WhatsApp, Microsoft Fluent, …). Previews of those are fetched ad hoc into
~/.cache/emoji-font-picker and only loaded into this app – nothing is installed
until you click "Install" or apply a font that isn't installed yet.

Applying writes a single fontconfig snippet:
    ~/.config/fontconfig/conf.d/99-emoji-font-picker.conf
"Reset" deletes it. Installed fonts go to ~/.local/share/fonts/emoji-font-picker/.

Works with PySide6 or PyQt6.
"""

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.sax.saxutils import escape

try:
    from PySide6.QtCore import Qt, QThread, QTimer, Signal, qInstallMessageHandler
    from PySide6.QtGui import (QBitmap, QFont, QFontDatabase, QImage, QPainter,
                               QPixmap, QRegion)
    from PySide6.QtWidgets import (
        QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit,
        QMessageBox, QProgressBar, QPushButton, QRadioButton, QScrollArea,
        QSpinBox, QVBoxLayout, QWidget,
    )
except ImportError:  # fall back to PyQt6 (e.g. distro python)
    from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal as Signal, qInstallMessageHandler
    from PyQt6.QtGui import (QBitmap, QFont, QFontDatabase, QImage, QPainter,
                             QPixmap, QRegion)
    from PyQt6.QtWidgets import (
        QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit,
        QMessageBox, QProgressBar, QPushButton, QRadioButton, QScrollArea,
        QSpinBox, QVBoxLayout, QWidget,
    )

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

# Most frequently used emojis (Unicode Consortium frequency data), plus a few
# sequences (skin tone, ZWJ, flag) that show how well a font handles them.
DEFAULT_EMOJIS = (
    "😂 ❤️ 🤣 👍 😭 🙏 😘 🥰 😍 😊 🎉 😁 💕 🥺 😅 🔥 🤔 🙄 😎 👀 ✨ 💯 "
    "👍🏽 🤦‍♀️ 🏳️‍🌈"
)

# Every font is scaled so that this emoji fills the same box -> equal sizes.
REFERENCE_EMOJI = "\U0001F600"  # 😀

# Popular emoji fonts that can be fetched on demand. Either `url` (direct) or
# `repo` + `asset` (regex, looked up in the latest GitHub release).
# `preview_img`: per-emoji PNG URL used for the preview instead of downloading
# the (large) font; {seq} = lowercase hex codepoints joined by "-".
# `rename`: rewrite the font's family name (WhatsApp ships as "Apple Color Emoji").
FONT_SPECS = [
    {
        "key": "apple", "family": "Apple Color Emoji", "label": "Apple (iOS / macOS)",
        "repo": "samuelngs/apple-emoji-linux", "asset": r"^AppleColorEmoji-Linux\.ttf$",
        "size": "115 MB",
        "preview_img": "https://cdn.jsdelivr.net/npm/emoji-datasource-apple/img/apple/64/{seq}.png",
    },
    {
        "key": "twemoji", "family": "Twemoji", "label": "Discord / Twitter (Twemoji)",
        "repo": "JoeBlakeB/ttf-twemoji-aur", "asset": r"^Twemoji-.*\.ttf$", "size": "4 MB",
    },
    {
        "key": "whatsapp", "family": "WhatsApp Emoji", "label": "WhatsApp",
        "repo": "dmlls/whatsapp-emoji-linux", "asset": r"^WhatsAppEmoji\.ttf$",
        "size": "28 MB", "rename": True,
    },
    {
        "key": "fluent", "family": "Carbone Emoji", "label": "Microsoft Fluent (Windows 11 / Teams)",
        "repo": "carboneio/carbone-emoji", "asset": r"^CarboneEmoji-Color\.ttf$", "size": "4 MB",
    },
    {
        "key": "blobmoji", "family": "Blobmoji", "label": "Blobmoji (classic Android blobs)",
        "repo": "C1710/blobmoji", "asset": r"^Blobmoji\.ttf$", "size": "13 MB",
    },
    {
        "key": "openmoji", "family": "OpenMoji Color", "label": "OpenMoji",
        "url": "https://raw.githubusercontent.com/hfg-gmuend/openmoji/master/font/"
               "OpenMoji-color-glyf_colr_0/OpenMoji-color-glyf_colr_0.ttf",
        "size": "3 MB",
    },
]

# Friendly labels for fonts that are usually installed by the distro.
EXTRA_LABELS = {
    "Noto Color Emoji": "Google (Android / Chrome / Gmail)",
    "Twemoji Mozilla": "Twemoji (Firefox build)",
    "JoyPixels": "JoyPixels",
}

# Families that apps sometimes request by name; requests for any of these
# (other than the chosen one) get redirected to the chosen font.
KNOWN_EMOJI_FAMILIES = {
    "Noto Color Emoji", "Apple Color Emoji", "Twemoji", "Twemoji Mozilla",
    "Segoe UI Emoji", "EmojiOne Color", "Emoji One", "JoyPixels", "Blobmoji",
    "OpenMoji", "OpenMoji Color", "Fluent Emoji Color", "Samsung Color Emoji",
    "WhatsApp Emoji", "Carbone Emoji",
} | {s["family"] for s in FONT_SPECS}

HOME = Path.home()
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local/share"))
XDG_CACHE = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache"))
CONF_FILE = XDG_CONFIG / "fontconfig/conf.d/99-emoji-font-picker.conf"
FONT_DIR = XDG_DATA / "fonts/emoji-font-picker"
CACHE_DIR = XDG_CACHE / "emoji-font-picker"
UA = {"User-Agent": "emoji-font-picker"}


# --------------------------------------------------------------------------- #
# fontconfig helpers
# --------------------------------------------------------------------------- #

def run(*args):
    return subprocess.run(args, capture_output=True, text=True).stdout


def installed_emoji_fonts():
    """Return {family: file} of installed colour fonts that contain 😀."""
    out = run("fc-list", ":color=true:charset=1f600", "family", "file")
    fonts = {}
    for line in out.splitlines():
        if ": " not in line:
            continue
        path, fam = line.split(": ", 1)
        fonts.setdefault(fam.split(",")[0].strip(), path.strip())
    return dict(sorted(fonts.items()))


def current_emoji_family():
    return run("fc-match", "-f", "%{family[0]}", "emoji").strip()


def write_config(family, other_families):
    fam = escape(family)
    parts = [
        '<?xml version="1.0"?>',
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">',
        "<!-- Generated by emoji_font_picker.py – delete this file to reset. -->",
        "<fontconfig>",
        "  <!-- the generic 'emoji' family (used by Qt, GTK, browsers) -->",
        '  <match target="pattern">',
        '    <test name="family"><string>emoji</string></test>',
        f'    <edit name="family" mode="prepend" binding="strong"><string>{fam}</string></edit>',
        "  </match>",
        "  <!-- emoji fallback for the generic text families -->",
    ]
    for generic in ("sans-serif", "serif", "monospace", "system-ui"):
        parts += [
            '  <match target="pattern">',
            f'    <test name="family"><string>{generic}</string></test>',
            f'    <edit name="family" mode="append" binding="weak"><string>{fam}</string></edit>',
            "  </match>",
        ]
    parts.append("  <!-- redirect explicit requests for other emoji fonts -->")
    for other in sorted(other_families - {family}):
        parts += [
            '  <match target="pattern">',
            f'    <test name="family"><string>{escape(other)}</string></test>',
            f'    <edit name="family" mode="assign" binding="strong"><string>{fam}</string></edit>',
            "  </match>",
        ]
    parts.append("</fontconfig>\n")
    CONF_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONF_FILE.write_text("\n".join(parts), encoding="utf-8")


def rename_font(path, family):
    """Set the family name of a TrueType font (name IDs 1, 4, 6, 16).

    The rebuilt name table is appended to the file and the table directory is
    pointed at it, so no other table has to move.
    """
    data = bytearray(Path(path).read_bytes())
    num_tables = struct.unpack_from(">H", data, 4)[0]
    for i in range(num_tables):
        entry = 12 + 16 * i
        if data[entry:entry + 4] == b"name":
            _, off, _length = struct.unpack_from(">III", data, entry + 4)
            break
    else:
        raise ValueError("font has no name table")

    _fmt, count, str_off = struct.unpack_from(">HHH", data, off)
    new = {1: family, 4: family, 16: family, 6: re.sub(r"[^A-Za-z0-9-]", "", family)}
    records = []
    for j in range(count):
        pid, eid, lid, nid, ln, o = struct.unpack_from(">6H", data, off + 6 + 12 * j)
        s = bytes(data[off + str_off + o: off + str_off + o + ln])
        if nid in new:
            s = new[nid].encode("utf-16-be" if pid in (0, 3) else "latin-1")
        records.append((pid, eid, lid, nid, s))

    recs, storage = b"", b""
    for pid, eid, lid, nid, s in records:
        recs += struct.pack(">6H", pid, eid, lid, nid, len(s), len(storage))
        storage += s
    table = struct.pack(">HHH", 0, len(records), 6 + 12 * len(records)) + recs + storage

    data += b"\0" * (-len(data) % 4)
    new_off = len(data)
    padded = table + b"\0" * (-len(table) % 4)
    data += padded
    checksum = sum(struct.unpack(f">{len(padded) // 4}I", padded)) & 0xFFFFFFFF
    struct.pack_into(">III", data, entry + 4, checksum, new_off, len(table))
    Path(path).write_bytes(data)


# --------------------------------------------------------------------------- #
# Downloading
# --------------------------------------------------------------------------- #

def http_get(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout)


def resolve_font_url(spec):
    if "url" in spec:
        return spec["url"]
    api = f"https://api.github.com/repos/{spec['repo']}/releases/latest"
    with http_get(api, 30) as r:
        release = json.load(r)
    for a in release.get("assets", []):
        if re.search(spec["asset"], a["name"]):
            return a["browser_download_url"]
    raise RuntimeError(f"No matching file in the latest release of {spec['repo']}")


def cached_font(spec):
    return CACHE_DIR / "fonts" / f"{spec['key']}.ttf"


def fetch_font(spec, progress):
    """Download a font into the cache (once) and return its path."""
    dest = cached_font(spec)
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.part")
    try:
        with http_get(resolve_font_url(spec)) as r, open(tmp, "wb") as f:
            total, got = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(1 << 16):
                f.write(chunk)
                got += len(chunk)
                progress(got, total)
        if spec.get("rename"):
            rename_font(tmp, spec["family"])
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def install_font(spec, progress):
    src = fetch_font(spec, progress)
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    target = FONT_DIR / f"{spec['key']}.ttf"
    shutil.copyfile(src, target)
    subprocess.run(["fc-cache", "-f", str(FONT_DIR)], capture_output=True)
    return str(target)


def emoji_seq(emoji, keep_fe0f=True):
    return "-".join(f"{ord(c):x}" for c in emoji if keep_fe0f or ord(c) != 0xFE0F)


def image_path(spec, emoji):
    return CACHE_DIR / "img" / spec["key"] / f"{emoji_seq(emoji)}.png"


def fetch_images(spec, emojis):
    """Download preview PNGs; returns the set of emojis that don't exist."""
    missing = set()

    def one(e):
        dest = image_path(spec, e)
        if dest.exists():
            return
        for seq in dict.fromkeys([emoji_seq(e), emoji_seq(e, keep_fe0f=False)]):
            try:
                with http_get(spec["preview_img"].format(seq=seq), 30) as r:
                    data = r.read()
            except urllib.error.HTTPError:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return
        missing.add(e)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, emojis))
    return missing


class Task(QThread):
    """Run fn(progress_callback) in a thread."""
    progress = Signal(int, int)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn(self.progress.emit))
        except Exception as e:  # noqa: BLE001 – shown to the user
            self.failed.emit(str(e))


def on(signal, slot):
    signal.connect(slot, Qt.ConnectionType.QueuedConnection)


# --------------------------------------------------------------------------- #
# Rendering (normalised sizes)
# --------------------------------------------------------------------------- #

RENDER_PX = 128


def crop_to_content(img):
    if img is None or img.isNull():
        return None
    img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    rect = QRegion(QBitmap.fromImage(img.createAlphaMask())).boundingRect()
    return None if rect.isEmpty() else img.copy(rect)


def render_with_font(family, text):
    font = QFont(family)
    font.setPixelSize(RENDER_PX)
    # strictly this font – no fallback to the system emoji font
    font.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
    img = QImage(RENDER_PX * 4, RENDER_PX * 2, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setFont(font)
    p.drawText(img.rect(), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return crop_to_content(img)


def cell_pixmap(img, scale, size, dpr):
    """Place a cropped glyph image, scaled by `scale`, centred in a size×size cell."""
    px = max(1, round(size * dpr))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    if img is not None:
        w, h = img.width() * scale * dpr, img.height() * scale * dpr
        fit = min(1.0, px / max(w, h))  # wide sequences must not overflow
        w, h = max(1, round(w * fit)), max(1, round(h * fit))
        scaled = img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        p = QPainter(pm)
        p.drawImage((px - w) // 2, (px - h) // 2, scaled)
        p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #

class FontRow(QFrame):
    """One font: radio button + description on top, emoji row below."""

    def __init__(self, family, title, subtitle, group, spec=None):
        super().__init__()
        self.family = family          # fontconfig family (what gets applied)
        self.spec = spec              # set when the font is not installed yet
        self.preview_family = None    # app-local family used for previewing
        self.missing = set()          # emojis without preview image
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self.radio = QRadioButton(title)
        f = self.radio.font()
        f.setBold(True)
        self.radio.setFont(f)
        group.addButton(self.radio)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setEnabled(False)
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(220)
        self.bar.hide()

        self.head = QHBoxLayout()
        self.head.addWidget(self.radio)
        self.head.addWidget(self.subtitle)
        self.head.addStretch()
        self.head.addWidget(self.bar)

        self.emoji_box = QHBoxLayout()
        self.emoji_box.setSpacing(6)
        self.message = QLabel()
        self.message.setEnabled(False)
        self.emoji_box.addWidget(self.message)
        self.cells = []

        lay = QVBoxLayout(self)
        lay.addLayout(self.head)
        lay.addLayout(self.emoji_box)

    @property
    def installed(self):
        return self.spec is None

    def mousePressEvent(self, ev):
        self.radio.setChecked(True)
        super().mousePressEvent(ev)

    def show_progress(self, got, total):
        self.bar.show()
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(got)
            self.bar.setFormat(f"{got / 1e6:.1f} / {total / 1e6:.1f} MB")
        else:
            self.bar.setRange(0, 0)

    def show_message(self, text, size):
        for c in self.cells:
            c.deleteLater()
        self.cells = []
        self.message.setText(text)
        self.message.setMinimumHeight(size)
        self.message.show()

    def show_cells(self, pixmaps, tooltips, size):
        self.message.hide()
        while len(self.cells) < len(pixmaps):
            lbl = QLabel()
            self.emoji_box.insertWidget(len(self.cells), lbl)
            self.cells.append(lbl)
        while len(self.cells) > len(pixmaps):
            self.cells.pop().deleteLater()
        for lbl, pm, tip in zip(self.cells, pixmaps, tooltips):
            lbl.setFixedSize(size, size)
            lbl.setPixmap(pm)
            lbl.setToolTip(tip)


class Picker(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Emoji Font Picker")
        self.resize(1100, 720)
        self.rows = {}
        self.tasks = []           # keep running QThreads alive
        self.preview_queue = []   # preview downloads run one after another
        self.preview_busy = False
        self.glyphs = {}          # (source, emoji) -> cropped QImage | None
        self.group = QButtonGroup(self)

        # preview controls
        self.text = QLineEdit(DEFAULT_EMOJIS)
        self.text.setPlaceholderText("Emojis to preview, separated by spaces")
        self.debounce = QTimer(self, singleShot=True, interval=400)
        self.debounce.timeout.connect(self.on_text_changed)
        self.text.textChanged.connect(self.debounce.start)
        self.size = QSpinBox()
        self.size.setRange(12, 128)
        self.size.setValue(32)
        self.size.setSuffix(" px")
        self.size.valueChanged.connect(self.refresh_previews)
        top = QHBoxLayout()
        top.addWidget(QLabel("Preview:"))
        top.addWidget(self.text, 1)
        top.addWidget(self.size)

        # font list
        self.list_widget = QWidget()
        self.list_layout = QVBoxLayout(self.list_widget)
        self.list_layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.list_widget)

        # bottom bar
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.install_btn = QPushButton("Install")
        self.install_btn.clicked.connect(lambda: self.install(self.selected_row()))
        reset = QPushButton("Reset to system default")
        reset.clicked.connect(self.reset)
        apply_btn = QPushButton("Apply")
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(self.apply)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.install_btn)
        bottom.addWidget(reset)
        bottom.addWidget(apply_btn)
        self.group.buttonToggled.connect(self.update_buttons)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(scroll, 1)
        lay.addLayout(bottom)

        self.build_rows()

    # -------------------------------------------------------------- helpers --
    def emojis(self):
        return self.text.text().split()

    def selected_row(self):
        b = self.group.checkedButton()
        return next((r for r in self.rows.values() if r.radio is b), None)

    def update_buttons(self, *_):
        row = self.selected_row()
        self.install_btn.setVisible(bool(row and not row.installed))
        if row and not row.installed:
            self.install_btn.setText(f"Install {row.radio.text()} ({row.spec['size']})")

    def start(self, fn, row=None, done=None, failed=None, queued=False):
        task = Task(fn)
        if row is not None:
            on(task.progress, row.show_progress)
        if done:
            on(task.done, done)
        on(task.failed, failed or (lambda msg: QMessageBox.warning(self, "Download failed", msg)))

        def finished():
            if row is not None:
                row.bar.hide()
            self.tasks.remove(task)
            if queued:
                self.preview_busy = False
                self.pump_previews()
        on(task.finished, finished)
        self.tasks.append(task)
        if queued:
            self.preview_queue.append(task)
            self.pump_previews()
        else:
            task.start()

    def pump_previews(self):
        if not self.preview_busy and self.preview_queue:
            self.preview_busy = True
            self.preview_queue.pop(0).start()

    # ----------------------------------------------------------------- rows --
    def build_rows(self):
        for row in self.rows.values():
            self.group.removeButton(row.radio)
            row.setParent(None)
            row.deleteLater()
        self.rows.clear()

        self.installed = installed_emoji_fonts()
        self.current = current_emoji_family()
        labels = EXTRA_LABELS | {s["family"]: s["label"] for s in FONT_SPECS}

        for fam, path in self.installed.items():
            sub = f"{fam}  ·  {path.replace(str(HOME), '~', 1)}"
            if fam == self.current:
                sub = "✔ current system emoji font  ·  " + sub
            self.add_row(FontRow(fam, labels.get(fam, fam), sub, self.group))

        for spec in FONT_SPECS:
            if spec["family"] in self.installed:
                cached_font(spec).unlink(missing_ok=True)  # no longer needed
                continue
            sub = f"{spec['family']}  ·  not installed ({spec['size']})"
            row = FontRow(spec["family"], spec["label"], sub, self.group, spec)
            self.add_row(row)
            self.load_preview(row)

        if self.current in self.rows:
            self.rows[self.current].radio.setChecked(True)
        self.update_buttons()
        self.refresh_previews()
        cfg = "set by this tool" if CONF_FILE.exists() else "system default"
        self.status.setText(f"Current emoji font: <b>{self.current or '?'}</b> ({cfg})")

    def add_row(self, row):
        self.rows[row.family] = row
        self.list_layout.insertWidget(self.list_layout.count() - 1, row)

    # -------------------------------------------------------------- preview --
    def load_preview(self, row):
        """Make a not-installed font previewable (images or cached font file)."""
        spec = row.spec
        if "preview_img" in spec:
            todo = [e for e in self.emojis() + [REFERENCE_EMOJI]
                    if not image_path(spec, e).exists() and e not in row.missing]
            if todo:
                def got_images(missing, row=row):
                    row.missing |= missing
                    self.forget_glyphs(("img", spec["key"]))
                    self.refresh_row(row)
                self.start(lambda _p: fetch_images(spec, todo), row, got_images,
                           failed=lambda msg, r=row: r.subtitle.setText(f"preview failed: {msg}"),
                           queued=True)
        elif cached_font(spec).exists():
            self.register_preview_font(row, cached_font(spec))
        else:
            def got_font(path, row=row):
                self.register_preview_font(row, path)
                self.refresh_row(row)
            self.start(lambda p: fetch_font(spec, p), row, got_font,
                       failed=lambda msg, r=row: r.subtitle.setText(f"preview failed: {msg}"),
                       queued=True)

    def register_preview_font(self, row, path):
        fid = QFontDatabase.addApplicationFont(str(path))
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        row.preview_family = fams[0] if fams else None

    def source_of(self, row):
        if row.installed:
            return ("font", row.family)
        if "preview_img" in row.spec:
            return ("img", row.spec["key"])
        if row.preview_family:
            return ("font", row.preview_family)
        return None

    def glyph(self, source, emoji, row):
        key = (source, emoji)
        if key not in self.glyphs:
            if source[0] == "font":
                self.glyphs[key] = render_with_font(source[1], emoji)
            else:
                path = image_path(row.spec, emoji)
                if not path.exists():
                    return None  # not downloaded yet – don't cache
                self.glyphs[key] = crop_to_content(QImage(str(path)))
        return self.glyphs[key]

    def forget_glyphs(self, source):
        for k in [k for k in self.glyphs if k[0] == source]:
            del self.glyphs[k]

    def refresh_previews(self):
        for row in self.rows.values():
            self.refresh_row(row)

    def refresh_row(self, row):
        size = self.size.value()
        source = self.source_of(row)
        if source is None:
            row.show_message("Loading preview…", size)
            return
        ref = self.glyph(source, REFERENCE_EMOJI, row)
        if ref is None:
            row.show_message("Loading preview…", size)
            return
        scale = 0.92 * size / max(ref.width(), ref.height())
        dpr = self.devicePixelRatioF()
        pms, tips = [], []
        for e in self.emojis():
            img = self.glyph(source, e, row)
            pms.append(cell_pixmap(img, scale, size, dpr))
            tip = " ".join(f"U+{ord(c):04X}" for c in e)
            if img is None:
                tip += "  (not available)" if e in row.missing or source[0] == "font" else "  (loading…)"
            tips.append(tip)
        row.show_cells(pms, tips, size)

    def on_text_changed(self):
        for row in self.rows.values():
            if not row.installed and "preview_img" in row.spec:
                self.load_preview(row)
        self.refresh_previews()

    # -------------------------------------------------------- install/apply --
    def install(self, row, then=None):
        if row is None or row.installed:
            return
        spec = row.spec
        self.install_btn.setEnabled(False)
        self.status.setText(f"Installing <b>{spec['label']}</b>…")

        def done(path):
            self.install_btn.setEnabled(True)
            QFontDatabase.addApplicationFont(path)
            self.build_rows()
            if spec["family"] in self.rows:
                self.rows[spec["family"]].radio.setChecked(True)
            self.status.setText(f"Installed <b>{spec['family']}</b> to {path}")
            if then:
                then()

        def failed(msg):
            self.install_btn.setEnabled(True)
            QMessageBox.warning(self, "Install failed", msg)

        self.start(lambda p: install_font(spec, p), row, done, failed)

    def apply(self):
        row = self.selected_row()
        if row is None:
            return
        if not row.installed:
            self.install(row, then=self.apply)
            return
        write_config(row.family, (KNOWN_EMOJI_FAMILIES | set(self.installed)) - {row.family})
        self.after_change(f"Emoji font set to <b>{row.family}</b>.")

    def reset(self):
        CONF_FILE.unlink(missing_ok=True)
        self.after_change("Removed custom emoji config – back to the system default.")

    def after_change(self, msg):
        self.build_rows()
        self.status.setText(
            f"{msg} Now resolving to <b>{self.current}</b>. "
            "Restart applications (or log out and in for Plasma itself) to see the change."
        )

    def closeEvent(self, ev):
        self.preview_queue.clear()
        for t in list(self.tasks):
            t.wait(200)
        super().closeEvent(ev)


def quiet_qt_messages(mode, context, msg):
    # COLR fonts trigger a harmless warning for every glyph
    if "minimum bearings" not in msg:
        sys.stderr.write(msg + "\n")


def main():
    qInstallMessageHandler(quiet_qt_messages)
    if not shutil.which("fc-list"):
        sys.exit("fontconfig tools (fc-list) not found")
    app = QApplication(sys.argv)
    app.setApplicationName("Emoji Font Picker")
    w = Picker()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

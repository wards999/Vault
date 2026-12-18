"""Vault: a simple KeePass client (PySide6 + PySide6-Fluent-Widgets + pykeepass).

Opens .kdbx files (any extension) such as one synced by Google Drive for Desktop, and
auto-saves edits safely (see store.py: backups, verified atomic writes, merging changes
made by other devices or apps).
Run:  python vault.py
"""
import hashlib
import hmac
import math
import os
import re
from collections import Counter
import sys

if __name__ == "__main__" and sys.argv[1:2] == ["--ask-path"]:  # Windows' file dialog for Vault (see ask_path),
    import pathpicker                                          # before the rest of the app is loaded
    sys.exit(pathpicker.main(sys.argv[2]))

import json
import subprocess
import tempfile
import threading
import time
import uuid as uuidlib
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import (
    Qt, QAbstractTableModel, QEvent, QEventLoop, QModelIndex, QObject, QRect, QSettings, QSize,
    QTimer, QUrl, Signal, QMimeData, QByteArray, QPoint, QPointF, QRectF, QAbstractAnimation, QEasingCurve,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor, QCursor, QDesktopServices, QFont, QFontDatabase, QFontInfo, QFontMetrics, QIcon, QImage, QInputMethodEvent,
    QKeySequence, QPainter, QPainterPath, QPalette, QPen, QPixmap, QShortcut, QTextCharFormat,
)
from PySide6.QtWidgets import (
    QApplication, QAbstractButton, QLabel, QWidget, QHBoxLayout, QVBoxLayout, QTreeWidgetItem, QTreeWidgetItemIterator,
    QFileDialog, QHeaderView, QAbstractItemView, QSplitter, QSplitterHandle, QLineEdit, QTableWidgetItem,
    QStyledItemDelegate, QDialog, QGraphicsDropShadowEffect, QSizePolicy, QGridLayout, QButtonGroup,
    QStyle, QStyleOptionViewItem, QToolTip, QStackedWidget, QFrame, QPushButton, QListWidgetItem,
    QAbstractScrollArea,
)
from qfluentwidgets import (
    FluentWindow, NavigationItemPosition, FluentIcon as FIF, setTheme, Theme,
    isDarkTheme, SearchLineEdit, SimpleCardWidget, TitleLabel, SubtitleLabel,
    BodyLabel, StrongBodyLabel, CaptionLabel, LineEdit, PasswordLineEdit, PlainTextEdit,
    TransparentToolButton, TransparentToggleToolButton, TransparentTogglePushButton, TransparentPushButton,
    PushButton, PrimaryPushButton, SwitchButton, CheckBox, Slider, ProgressBar,
    SegmentedWidget, InfoBar, InfoBarIcon, InfoBarPosition, MessageBox, MessageBoxBase, TreeWidget,
    TableView, RoundMenu, Action, qconfig, getFont, SmoothMode, ComboBox, setCustomStyleSheet,
    setThemeColor, themeColor, ProgressRing, ListWidget, CardWidget, TableWidget, ScrollArea, setFontFamilies,
    CheckableMenu, FluentIconBase, getIconColor, HyperlinkButton,
)
from qfluentwidgets.components.widgets.table_view import TableItemDelegate
from qfluentwidgets.components.widgets.tree_view import TreeItemDelegate

import favicon
import generator
import health
import quickunlock
import store
import systemlock
import totp
import updater
from store import Database, Op

if sys.platform == "win32":  # for smooth resizing and the taskbar pictures (MainWindow.nativeEvent)
    from ctypes import cast
    from ctypes.wintypes import MSG, RECT
    from qframelesswindow.windows.c_structures import LPNCCALCSIZE_PARAMS
    import taskbarpreview

VERSION = "1.7.1"  # releases are tagged v<VERSION> (see .github/workflows/build.yml); updater.py compares them

if __name__ == "__main__" and sys.argv[1:2] == ["update"]:  # `Vault update`: checks and reports, never installs
    sys.exit(updater.cli(VERSION))
if __name__ == "__main__" and sys.argv[1:2] == ["--install-update"]:  # the new build, started by updater.hand_over
    sys.exit(updater.finish_install(*sys.argv[2:5]))
IDLE_LOCK_CHOICES = {"Never": 0, "After 1 minute": 1, "After 2 minutes": 2, "After 5 minutes": 5,
                     "After 10 minutes": 10, "After 15 minutes": 15, "After 30 minutes": 30, "After 1 hour": 60,
                     "After 2 hours": 120, "After 5 hours": 300}


LIST_TEXT_SIZES = [80, 90, 100, 110, 125, 140, 160]  # % of normal, for the entry list, folders and notes


def list_text_size():
    try:
        size = int(float(settings.value("list_text_size", 100)))
    except (TypeError, ValueError):
        return 100
    return size if size in LIST_TEXT_SIZES else 100


def idle_lock_minutes():
    """Minutes without use before Vault locks (0 = never). Earlier versions had an on/off switch
    ("lock_idle") for a fixed 5 minutes: honour it until a time is chosen."""
    saved = settings.value("lock_idle_minutes")
    if saved is None:
        return 5 if setting("lock_idle", True) else 0
    try:
        minutes = int(saved)
    except (TypeError, ValueError):
        return 5
    return minutes if minutes in IDLE_LOCK_CHOICES.values() else 5
CLIPBOARD_CHOICES = {"Never": 0, "10 seconds": 10, "20 seconds": 20, "30 seconds": 30,
                     "1 minute": 60, "2 minutes": 120, "5 minutes": 300}
CARD_DENSITIES = {"Compact": (26, 18), "Comfortable": (38, 26), "Spacious": (46, 30)}  # card height, icon size
FOLDER_ROW_HEIGHTS = {"Compact": 22, "Comfortable": 33, "Spacious": 42}  # the folder tree's rows, per density
AVATAR_COLORS = ["#0f6cbd", "#c239b3", "#038387", "#ca5010", "#8764b8", "#498205", "#d13438", "#4f6bed"]

# name: (light/dark/auto base, accent colour, window background or None for the default Windows look)
THEMES = {
    "System": (Theme.AUTO, "#009faa", None),
    "Light": (Theme.LIGHT, "#009faa", None),
    "White": (Theme.LIGHT, "#009faa", "#ffffff"),  # Light on pure white
    "Dark": (Theme.DARK, "#29c5d1", None),
    "Ocean": (Theme.LIGHT, "#0f6cbd", "#e8f1fb"),
    "Rose": (Theme.LIGHT, "#c4314b", "#fbedf0"),
    "Sand": (Theme.LIGHT, "#b45f06", "#f5eee3"),
    "Mint": (Theme.LIGHT, "#0f7b6c", "#e9f5f1"),
    "Lavender": (Theme.LIGHT, "#6b4fbb", "#f1edfa"),
    "Slate": (Theme.LIGHT, "#3d5a80", "#eceff3"),
    "Peach": (Theme.LIGHT, "#c2410c", "#fcefe8"),
    "Code Light": (Theme.LIGHT, "#005fb8", "#f8f8f8"),  # VS Code's Light Modern (its side bar grey: white cards show)
    "Midnight": (Theme.DARK, "#5b9bff", "#131a2b"),
    "Forest": (Theme.DARK, "#5fc77a", "#16231b"),
    "Grape": (Theme.DARK, "#b48cf2", "#1f1a2c"),
    "Graphite": (Theme.DARK, "#f0b400", "#1b1b1d"),
    "Arctic": (Theme.DARK, "#88c0d0", "#2b303b"),
    "Deep sea": (Theme.DARK, "#4fd1c5", "#0f1e22"),
    "Ember": (Theme.DARK, "#ff8a4c", "#211917"),
    "Rosewood": (Theme.DARK, "#f17ea0", "#241a1f"),
    "Dracula": (Theme.DARK, "#bd93f9", "#282a36"),  # draculatheme.com: purple on its background
    "Code Dark": (Theme.DARK, "#3794ff", "#1e1e1e"),  # VS Code's Dark+ (its link blue: #007acc is too dark here)
}
DEFAULT_BACKGROUNDS = ("#f0f4f9", "#202020")  # the UI library's defaults (light, dark)


def theme_name():
    name = setting("theme", "System")
    return {"auto": "System", "light": "Light", "dark": "Dark"}.get(name, name if name in THEMES else "System")


def apply_theme(name, window=None):
    """Sets the light/dark base and accent colour, and the window background if given a window."""
    mode, accent, background = THEMES.get(name, THEMES["System"])
    setTheme(mode)
    setThemeColor(accent)
    if window is not None:
        if background:
            window.setMicaEffectEnabled(False)  # Mica would show the desktop through the tint
            window.setCustomBackgroundColor(background, background)
        else:
            window.setCustomBackgroundColor(*DEFAULT_BACKGROUNDS)
            window.setMicaEffectEnabled(True)


def theme_swatch(name, size=16):
    """Small icon: the theme's background with its accent colour as a dot."""
    mode, accent, background = THEMES[name]
    bg = background or (DEFAULT_BACKGROUNDS[1] if mode == Theme.DARK else DEFAULT_BACKGROUNDS[0])
    scale = 3
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QColor(128, 128, 128, 120))
    p.setBrush(QColor(bg))
    p.drawRoundedRect(pm.rect().adjusted(1, 1, -2, -2), 9, 9)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(accent))
    d = size * scale // 2
    p.drawEllipse(pm.rect().center().x() - d // 2, pm.rect().center().y() - d // 2, d, d)
    p.end()
    pm.setDevicePixelRatio(scale)
    return QIcon(pm)
MASK = "•" * 8  # fixed length, so the mask doesn't reveal password length

FROZEN = getattr(sys, "frozen", False)  # running as the packaged Vault.exe
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # bundled icons etc.

# The packaged app is portable: settings live in Vault.ini next to Vault.exe, not the registry.
# VAULT_SETTINGS (a file path) overrides both; the tests use it so they never touch real settings.
if os.environ.get("VAULT_SETTINGS"):
    settings = QSettings(os.environ["VAULT_SETTINGS"], QSettings.IniFormat)
elif FROZEN and sys.platform == "win32":
    settings = QSettings(str(Path(sys.executable).parent / "Vault.ini"), QSettings.IniFormat)
else:  # registry when run from source; on macOS ~/Library/Preferences (never inside Vault.app)
    settings = QSettings("Vault", "Vault")


def setting(key, default):
    value = settings.value(key, default)
    if isinstance(default, bool):
        return value in (True, "true", "1", 1)
    return value


def make_dialogs_instant():
    """The UI library fades every dialog in (0.2 s) and out (0.1 s), which makes the app feel slow
    to respond. Show and close them instantly instead (applies to all its dialogs)."""
    from qfluentwidgets.components.dialog_box.mask_dialog_base import MaskDialogBase

    def show_event(self, event):
        QDialog.showEvent(self, event)

    def done(self, code):
        self.setGraphicsEffect(None)
        QDialog.done(self, code)

    MaskDialogBase.showEvent = show_event
    MaskDialogBase.done = done

    # Menus (right-click menus and dropdown lists) are revealed a few rows at a time by default;
    # exec()'s `ani` flag is ignored by the library, so force "no animation" for all of them.
    from qfluentwidgets.components.widgets.menu import MenuAnimationType, RoundMenu
    original_exec = RoundMenu.exec

    def instant_exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        if aniType in (MenuAnimationType.PULL_UP, MenuAnimationType.FADE_IN_PULL_UP):
            # Menus that open upwards (e.g. dropdowns near the bottom of the window): place them
            # where the upward animation would have ended. The no-animation placement drops down.
            self.adjustSize()
            top = QApplication.screenAt(pos).availableGeometry().top() if QApplication.screenAt(pos) else 0
            pos = QPoint(pos.x(), max(pos.y() - self.height() + 10, top + 4) + 4)
        return original_exec(self, pos, False, MenuAnimationType.NONE)

    RoundMenu.exec = instant_exec


make_dialogs_instant()


def cache_svg_icons():
    """The UI library re-reads, recolours (via XML) and re-parses every SVG icon on every paint, which
    made each redraw (e.g. every step of a window resize) noticeably slower. The results only depend
    on the inputs, so keep them: recoloured SVG text, and one parsed renderer per icon."""
    from functools import lru_cache
    from PySide6.QtCore import QRectF
    from PySide6.QtSvg import QSvgRenderer
    import qfluentwidgets.common as common
    import qfluentwidgets.common.icon as icon_module
    import qfluentwidgets.components.widgets.info_bar as info_bar
    write_svg = icon_module.writeSvg

    @lru_cache(maxsize=1024)
    def written(path, indexes, attributes):
        return write_svg(path, list(indexes) if indexes else None, **dict(attributes))

    def writeSvg(iconPath, indexes=None, **attributes):
        return written(iconPath, tuple(indexes) if indexes else None, tuple(sorted(attributes.items())))

    renderers = {}

    def drawSvgIcon(icon, painter, rect):
        key = icon.data() if isinstance(icon, QByteArray) else icon
        renderer = renderers.get(key)
        if renderer is None:
            if len(renderers) > 1024:
                renderers.clear()
            renderer = renderers[key] = QSvgRenderer(icon)
        renderer.render(painter, QRectF(rect))

    for module in (icon_module, common, info_bar):
        module.writeSvg, module.drawSvgIcon = writeSvg, drawSvgIcon


cache_svg_icons()

# Fonts: name exactly one font that the system has. Lists with fonts that aren't installed (the UI
# library's default "Segoe UI, Microsoft YaHei, PingFang SC", or "Cascadia Mono, Consolas, Menlo…")
# make Qt load the details of every font on the computer: about 40 MB each, kept for good.
MONO_FAMILY = "Menlo" if sys.platform == "darwin" else "Consolas"  # built into every Mac / Windows


def shortcut_text(text):
    """Shortcut text as this system writes it: Qt's Ctrl is the Command key on macOS ("Ctrl+N" → "⌘N")."""
    return text.replace("Ctrl + ", "⌘ ").replace("Ctrl+", "⌘") if sys.platform == "darwin" else text


def trim_memory(light=False):
    """Vault runs all day, mostly minimised or locked: then hand the memory it isn't using back to the
    system. Windows: empty the working set (pages come back as soon as they're needed). macOS:
    return the memory malloc keeps after it's been freed (e.g. the decrypted database after locking);
    memory still in use is left alone, and macOS compresses idle apps' memory by itself.
    light: only hand pages back (the later trims while minimised: nothing has been freed since the first,
    so a garbage collection, ~0.1 s through a large database, would gain nothing)."""
    if not light:
        import gc
        from PySide6.QtGui import QPixmapCache
        QPixmapCache.clear()  # rebuilt when next drawn; empty, its 30-second clean-up timer stops too
        gc.collect()
    if sys.platform == "win32":
        import ctypes
        kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
    elif sys.platform == "darwin":
        _mac_malloc_relief()


def _mac_malloc_relief():
    """macOS: hand back the memory malloc keeps after it's been freed (all zones, as much as they can)."""
    try:
        import ctypes
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        libc.malloc_zone_pressure_relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        libc.malloc_zone_pressure_relief.restype = ctypes.c_size_t
        libc.malloc_zone_pressure_relief(None, 0)
    except (OSError, AttributeError):
        pass


def release_after_work():
    """After opening, saving or reloading the database. Each briefly needs several copies of it (Argon2's
    64 MB or more; a save copies the whole XML tree, then opens the result again to check it), and
    macOS's malloc keeps freed memory, still counted as Vault's in Activity Monitor (a 2 MB database
    sat at ~300 MB after unlocking), until it's asked for it back. Leaves the pixmap cache (the window is
    showing) and, on Windows, the working set (pages would just come back on the next paint) alone."""
    import gc
    gc.collect()  # ~0.02 s: little garbage is cyclic, but some of it holds the file's bytes
    if sys.platform == "darwin":
        _mac_malloc_relief()


def use_system_ui_font():
    """Called once the QApplication exists (it's needed to ask for the system font)."""
    family = "Segoe UI" if sys.platform == "win32" else QFontDatabase.systemFont(QFontDatabase.GeneralFont).family()
    setFontFamilies([family])


def google_drive_folder():
    """Google Drive for Desktop's "My Drive" folder, if present (G: on Windows, CloudStorage on macOS)."""
    if sys.platform == "darwin":
        candidates = sorted((Path.home() / "Library" / "CloudStorage").glob("GoogleDrive-*/My Drive"))
    else:
        candidates = [Path(f"{letter}:/My Drive") for letter in "GHIJKLMNOPQRSTUVWXYZ"]
    return next((c for c in candidates if c.exists()), None)


def clipboard_seconds():
    """How long copied secrets stay on the clipboard (0 = never cleared)."""
    value = settings.value("clipboard_seconds")
    if value is None:  # older versions had an on/off switch (30 seconds when on)
        return 30 if setting("clear_clipboard", True) else 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 30


def duration_text(seconds):
    return next((name for name, s in CLIPBOARD_CHOICES.items() if s == seconds), f"{seconds} seconds")


def icon(*names):
    """First FluentIcon that exists in the installed version."""
    for name in names:
        if hasattr(FIF, name):
            return getattr(FIF, name)
    return FIF.FOLDER


def file_size(size):
    for unit in ("bytes", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return f"{size} {unit}" if unit == "bytes" else f"{size:.0f} {unit}" if size >= 10 else f"{size:.1f} {unit}"
        size /= 1024


def _native_dialog(parent, caption, start, name_filter, save, folder):
    if folder:
        return QFileDialog.getExistingDirectory(parent, caption, start)
    ask = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
    return ask(parent, caption, start, name_filter)[0]


def _visible_window_of(pid):
    """A visible top-level window of process `pid` (Windows), or None."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if owner_pid.value == pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else None


def ask_path(parent, caption, start="", name_filter="", save=False, folder=False):
    """A file (or folder) chosen by the user, or "". The system's own dialog. On Windows it's shown by a helper
    process (pathpicker.py): there it loads every installed shell extension (Google Drive, Dropbox, OneDrive,
    antivirus…), which would otherwise stay in Vault until it quits. Vault waits (its window disabled, as for
    any dialog of its own) and stays responsive. If the helper can't run, the dialog is shown here instead.
    macOS: shown here (its open panel loads nothing into Vault)."""
    if sys.platform != "win32":
        return _native_dialog(parent, caption, start, name_filter, save, folder)
    import ctypes
    window = parent.window()
    owner = int(window.winId())
    fd, result = tempfile.mkstemp(prefix="vault-path-", suffix=".json")
    os.close(fd)
    os.remove(result)  # (just a unique name: the helper writes the file once the dialog closes)
    request = dict(caption=caption, start=start, filter=name_filter, owner=owner, result=result,
                   mode="folder" if folder else "save" if save else "open")
    me = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).resolve())]
    user32 = ctypes.windll.user32
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= 0x80  # STARTF_FORCEOFFFEEDBACK: no "app starting" pointer while the helper loads
    try:
        user32.AllowSetForegroundWindow(-1)  # (ASFW_ANY) so the helper's dialog comes to the front
        helper = subprocess.Popen(me + ["--ask-path", json.dumps(request)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW, startupinfo=startup)
    except OSError:
        return _native_dialog(parent, caption, start, name_filter, save, folder)
    user32.EnableWindow(owner, False)  # like a dialog of its own: Vault can't be used meanwhile
    loop = QEventLoop()  # until the result is written (or the helper ends without one)

    def check():
        if os.path.exists(result) or helper.poll() is not None:
            loop.quit()
        elif user32.GetForegroundWindow() == owner:  # Vault clicked: the dialog back in front, as a dialog of its own
            dialog = _visible_window_of(helper.pid)
            if dialog:
                user32.SetForegroundWindow(dialog)

    try:
        poll = QTimer(interval=50, timeout=check)
        poll.start()
        loop.exec()
        poll.stop()
    finally:
        user32.EnableWindow(owner, True)
        window.activateWindow()
    try:
        with open(result, encoding="utf-8") as f:
            return json.load(f).get("path", "")
    except (OSError, ValueError):  # the helper failed: show the dialog here after all
        return _native_dialog(parent, caption, start, name_filter, save, folder)
    finally:
        try:
            os.remove(result)
        except OSError:
            pass


def secret_mime_data(text):
    """Clipboard data for a password etc., marked so it stays out of clipboard history: Windows'
    Clipboard history (Win+V) and cloud clipboard sync, macOS and Linux clipboard managers (as KeePassXC does)."""
    data = QMimeData()
    data.setText(text)
    if sys.platform == "win32":
        zero = bytes(4)  # DWORD 0
        for name in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                     "CanUploadToCloudClipboard"):
            data.setData(f'application/x-qt-windows-mime;value="{name}"', zero)
    elif sys.platform == "darwin":
        data.setData("application/x-nspasteboard-concealed-type", text.encode())
    else:
        data.setData("x-kde-passwordManagerHint", b"secret")
    return data


class AppIcon(FluentIconBase):
    """Vault's own icons (icons/<name>_black.svg and _white.svg) for ones the UI library lacks: "lock" (a
    padlock; its fingerprint looked like "unlock with Touch ID") and "attach" (a paperclip)."""

    def __init__(self, name):
        self.name = name

    def path(self, theme=Theme.AUTO):
        return str(RESOURCE_DIR / "icons" / f"{self.name}_{getIconColor(theme)}.svg")


# ---------------------------------------------------------------- database

FAVOURITES = "*favourites"  # the sidebar's Favourites row (real folder ids are hex UUIDs)
NOTES = "*notes"  # the sidebar's Notes row: the secure notes, wherever they're filed
FOLDERS_HEADING = "*heading"  # the sidebar's "Folders" heading row
VIEWS = (FAVOURITES, NOTES)  # sidebar rows that list entries but aren't folders


def in_folder(entry, folder_id):
    """True if the entry is in the folder or any of its subfolders (None is the root: everything
    outside the Recycle Bin; FAVOURITES: the starred entries; NOTES: the secure notes)."""
    if folder_id is None:
        return not entry["in_bin"]
    if folder_id == FAVOURITES:
        return entry["favourite"] and not entry["in_bin"]
    if folder_id == NOTES:
        return entry["note"] and not entry["in_bin"]
    return folder_id in entry["folder_ids"]


# ---------------------------------------------------------------- entry table

_avatar_cache = {}


def avatar_icon(title, size=22):
    """Small rounded square with the title's first letter, like the mockup's avatars."""
    letter = title[:1].upper()
    color = AVATAR_COLORS[sum(map(ord, title)) % len(AVATAR_COLORS)]
    key = (letter, color, size)
    if key not in _avatar_cache:
        scale = 3
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(pm.rect(), size * scale / 4, size * scale / 4)
        p.setPen(Qt.white)
        font = getFont(size * scale // 2, QFont.DemiBold)
        font.setPixelSize(size * scale // 2)
        p.setFont(font)
        p.drawText(pm.rect(), Qt.AlignCenter, letter)
        p.end()
        pm.setDevicePixelRatio(scale)
        _avatar_cache[key] = QIcon(pm)
    return _avatar_cache[key]


STANDARD_ICON_DIR = RESOURCE_DIR / "icons" / "database"


class EntryIcons:
    """Entry icons for one open database: the site's favicon stored in the database, else a
    KeePass built-in icon the user picked, else a letter avatar."""

    MAX_PIXELS = 72  # the largest tile's icon (56 points x 0.6) on a 2x (Retina) screen, with a little to spare

    def __init__(self, db):
        self.db = db
        self.cache = {}

    def get(self, entry):
        return self.own(entry) or avatar_icon(entry["title"])

    def own(self, entry):
        """The entry's own icon (the site's, or a KeePass icon chosen for it), or None."""
        icon_id, custom = entry["icon"]
        key = custom or icon_id
        if key not in self.cache:
            self.cache[key] = self._custom(custom) or self._standard(icon_id)
        return self.cache[key]

    def _custom(self, uuid):
        data = self.db.custom_icons.get(uuid) if uuid else None
        if not data:
            return None
        pm = QPixmap()
        if not pm.loadFromData(data):
            return None
        # Icons from KeePassXC or other apps can be 128 px or more: 64 KB+ each once decoded, kept for
        # every entry (a 1.9 MB database of them took ~70 MB). None is ever drawn bigger than ~34 points.
        if max(pm.width(), pm.height()) > self.MAX_PIXELS:
            pm = pm.scaled(self.MAX_PIXELS, self.MAX_PIXELS, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return QIcon(pm)

    def folder(self, icon):
        """A folder's own icon from the database, or None for the plain folder icons (48 folder,
        49 open folder), which are drawn with the app's theme-coloured folder instead."""
        icon_id, custom = icon
        key = ("folder", custom or icon_id)
        if key not in self.cache:
            self.cache[key] = self._custom(custom) or (None if icon_id in (48, 49) else self._standard(icon_id, True))
        return self.cache[key]

    @staticmethod
    def _standard(icon_id, allow_key=False):
        if icon_id == 0 and not allow_key:  # the default key icon: for entries the letter avatar is more useful
            return None
        match = next(STANDARD_ICON_DIR.glob(f"C{icon_id:02d}_*.svg"), None)
        return QIcon(str(match)) if match else None


TILE_COLORS = (QColor("#eceff1"), QColor("#2e3338"))  # behind a site's own icon (light, dark)


def draw_entry_tile(painter, rect, entry, icons):
    """An entry's icon as a rounded tile: the site's own icon on a soft grey tile, or else the
    title's first letter on a colour (the same colour every time for the same title)."""
    own = icons.own(entry) if icons else None
    radius = rect.width() / 4.2
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    painter.setPen(Qt.NoPen)
    if own:
        painter.setBrush(TILE_COLORS[isDarkTheme()])
        painter.drawRoundedRect(rect, radius, radius)
        s = round(rect.width() * 0.6)
        own.paint(painter, QRect(rect.x() + (rect.width() - s) // 2, rect.y() + (rect.height() - s) // 2, s, s))
    else:
        title = entry["title"]
        painter.setBrush(QColor(AVATAR_COLORS[sum(map(ord, title)) % len(AVATAR_COLORS)]))
        painter.drawRoundedRect(rect, radius, radius)
        font = getFont(13, QFont.DemiBold)
        font.setPixelSize(max(8, round(rect.height() * 0.44)))
        painter.setFont(font)
        painter.setPen(Qt.white)
        painter.drawText(rect, Qt.AlignCenter, title[:1].upper())
    painter.restore()


def star_path(rect):
    """A five-pointed star filling `rect` (for favourites)."""
    cx, cy = rect.center().x(), rect.center().y() + rect.height() * 0.04
    outer, inner = rect.width() / 2, rect.width() / 2 * 0.45
    path = QPainterPath()
    for i in range(10):
        r = outer if i % 2 == 0 else inner
        a = math.radians(-90 + i * 36)
        point = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        path.moveTo(point) if i == 0 else path.lineTo(point)
    path.closeSubpath()
    return path


STAR_COLOR = QColor("#d29200")


PASSWORD_COLORS = {  # (light theme, dark theme); lowercase uses the normal text colour
    # Three clearly different hues, strong enough to tell apart at a glance (drawn semi-bold too).
    "upper": ("#0050c8", "#4aa3ff"),   # blue
    "digit": ("#d13800", "#ff8a3d"),   # orange-red
    "symbol": ("#008a2e", "#3ddc6e"),  # green
}
PASSWORD_PLAIN = ("#555555", "#bdbdbd")  # lowercase: grey, so the coloured characters stand out


def char_kind(ch):
    if ch.isupper():
        return "upper"
    if ch.islower():
        return "lower"
    if ch.isdigit():
        return "digit"
    return "symbol"


R_DISPLAY, R_DECORATION, R_TOOLTIP, R_FOREGROUND, R_USER = (
    Qt.DisplayRole.value, Qt.DecorationRole.value, Qt.ToolTipRole.value, Qt.ForegroundRole.value, Qt.UserRole.value)
_DATA_ROLES = frozenset((R_DISPLAY, R_DECORATION, R_TOOLTIP, R_FOREGROUND, R_USER))
EXPIRED_COLOR = QColor("#a0a0a0")


class EntryDelegate(TableItemDelegate):
    """Draws each entry as a card: its icon and title, with copy buttons, a star (favourites) and a
    paperclip (attached files) on the right. With the details below the list (`columns`), the card
    runs across the columns (username, password, website, folder, dates) and the buttons have the
    last one to themselves."""

    def __init__(self, view, model):
        super().__init__(view)
        self.view = view
        self.model = model
        self.colorize = setting("color_passwords", True)  # for the passwords shown in the list and details
        self.stripes = setting("list_stripes", True)  # Settings → Striped list
        self.font = getFont(13)  # the same as the folders' (and set_list_text_size scales both)
        self.small = getFont(13)
        self.mono = QFont(MONO_FAMILY)  # passwords, in the columns
        self.mono.setStyleHint(QFont.TypeWriter)
        self.mono.setPixelSize(13)
        self.italic = QFont(self.font)  # old copies in a Backup folder
        self.italic.setItalic(True)
        self.tile = 34
        self.columns = False  # the details are below the list: the card spans the columns shown
        self._today, self._today_until = "", 0.0  # see short_date
        self._update_text_color()
        qconfig.themeChanged.connect(self._update_text_color)

    def _update_text_color(self):
        dark = isDarkTheme()
        self.text_color = QColor(Qt.white if dark else Qt.black)
        self.muted = QColor("#a3a9af" if dark else "#5c656d")
        self.char_colors = {kind: QColor(PASSWORD_COLORS[kind][dark]) if kind in PASSWORD_COLORS
                            else QColor(PASSWORD_PLAIN[dark]) for kind in ("upper", "lower", "digit", "symbol")}

    def row_rect(self, cell):
        """The whole card, from the rect of one of its cells."""
        if not self.columns:
            return cell
        header = self.view.horizontalHeader()
        left = header.sectionViewportPosition(EntryModel.TITLE)
        right = header.sectionViewportPosition(EntryModel.ACTIONS) + header.sectionSize(EntryModel.ACTIONS)
        return QRect(left, cell.y(), right - left, cell.height())

    def short_date(self, stamp):
        """A date for the columns: "Oct 14, 2026", or just the time ("14:32") for today. `stamp` is
        store's "%b %d, %Y %H:%M"."""
        if not stamp:
            return ""
        now = time.time()
        if now >= self._today_until:  # worked out once a day, not for every cell painted
            today = datetime.now()
            self._today = today.strftime("%b %d, %Y")
            midnight = today.replace(hour=0, minute=0, second=0, microsecond=0)
            self._today_until = midnight.timestamp() + 86400
        day = stamp[:-6]
        return stamp[-5:] if day == self._today else day

    ATTACH = AppIcon("attach")
    # Buttons shown on the card under the mouse: (field, icon, tooltip)
    ACTIONS = [("username", AppIcon("person"), "Copy username (Ctrl+B)"),
               ("password", AppIcon("key"), "Copy password (Ctrl+C)"),
               ("totp", icon("STOP_WATCH", "HISTORY"), "Copy 2FA code (Ctrl+T)")]
    BUTTON_WIDTH = 48  # each one is the full height of the card: easy to hit
    COLUMN_BUTTON_WIDTH = 34  # in the columns, where they have a column of their own: narrower
    STAR_WIDTH = 36  # the star, last on every card (so it lines up down the list), stars or unstars it
    PIN_WIDTH = 36  # the pin, just before the star: shows or hides the entry's chip in the toolbar
    COLUMN_ICON_WIDTH = 30  # the pin and star, in the columns (so the columns still fit)
    pinned = frozenset()  # the uuids of the entries shown in the toolbar (VaultView._update_chips)
    _pin_icons = {}  # the pin in the accent colour, by colour

    hover_pos = None  # the mouse, over the list (for the button under it)
    done = None  # (entry uuid, field) just copied: its button (or cell) shows a tick for a moment

    def button_width(self):
        return self.COLUMN_BUTTON_WIDTH if self.columns else self.BUTTON_WIDTH

    def icon_widths(self):
        """(pin, star) widths."""
        if self.columns:
            return self.COLUMN_ICON_WIDTH, self.COLUMN_ICON_WIDTH
        return self.PIN_WIDTH, self.STAR_WIDTH

    def actions_width(self):
        """The buttons' column: room for all three copy buttons, the pin and the star."""
        pin, star = self.icon_widths()
        return 8 + 3 * (self.button_width() + 2) + pin + 2 + star + 8

    def actions(self, e, rect):
        """[(field, icon, tooltip, QRect)] of the hover buttons for the card in `rect` (see row_rect),
        right-aligned: the copy buttons for the fields it has, then the pin ("toolbar") and the star
        ("favourite", drawn rather than an icon)."""
        shown = [a for a in self.ACTIONS if (e["totp"] if a[0] == "totp" else e[a[0]])]
        if not e["in_bin"]:  # (the toolbar is this computer's, so read-only databases have it too)
            shown.append(("toolbar", None, "Remove from toolbar" if e["uuid"] in self.pinned else "Show in toolbar"))
        if e["favourite"] or self.model.draggable:  # (a read-only database: only a favourite's star)
            shown.append(("favourite", None, "Remove from Favourites" if e["favourite"] else "Add to Favourites"))
        r = rect.adjusted(6, 2, -8, -2)
        pin, star = self.icon_widths()
        widths = [star if field == "favourite" else pin if field == "toolbar"
                  else self.button_width() for field, _i, _t in shown]
        x = r.right() + 1 - sum(w + 2 for w in widths) + 2
        out = []
        for (field, ico, tip), w in zip(shown, widths):
            out.append((field, ico, tip, QRect(x, r.y(), w, r.height())))
            x += w + 2
        return out

    def title_style(self, e):
        """The title's (font, colour): grey when expired, and grey and italic for old copies in a Backup folder."""
        backup = self.model.is_dimmed_backup(e)
        return (self.italic if backup else self.font), (EXPIRED_COLOR if e["expired"] or backup else self.text_color)

    def paint(self, painter, option, index):
        e = self.model.entries[index.row()]
        col, cell = index.column(), option.rect
        row = self.row_rect(cell)
        r = row.adjusted(6, 2, -8, -2)
        dark = isDarkTheme()
        painter.save()
        if self.columns:  # each cell draws its own part of the card
            painter.setClipRect(cell)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        selected = index.row() in self.selectedRows
        if selected:  # easy to find again (e.g. after copying from it and bringing Vault back)
            fill = QColor(themeColor())
            fill.setAlpha(80 if dark else 58)
        elif index.row() in (self.hoverRow, self.pressedRow):
            fill = QColor(255, 255, 255, 14) if dark else QColor(0, 0, 0, 11)
        elif self.stripes and index.row() % 2:  # zebra stripes: every other row faintly shaded
            fill = QColor(255, 255, 255, 6) if dark else QColor(0, 0, 0, 7)
        else:
            fill = None
        if fill is not None:
            painter.setBrush(fill)
            painter.drawRoundedRect(r, 8, 8)
        if selected:  # a thin outline, and the accent bar the UI library's lists show by the selected row
            edge = QColor(themeColor())
            edge.setAlpha(170 if dark else 150)
            painter.setPen(QPen(edge, 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(themeColor()))
            painter.drawRoundedRect(QRectF(r.x() + 1, r.y() + r.height() * 0.2, 4, r.height() * 0.6), 2, 2)

        hovered = index.row() == self.hoverRow
        right = (cell.right() if self.columns else r.right()) - 10
        if col == (EntryModel.ACTIONS if self.columns else EntryModel.TITLE):
            right = min(right, self._paint_buttons(painter, e, row, hovered, dark))
        if col == EntryModel.TITLE:
            self._paint_title(painter, e, r, right)
        elif col != EntryModel.ACTIONS:
            self._paint_value(painter, e, col, cell, hovered, dark)
        painter.restore()

    def _paint_buttons(self, painter, e, row, hovered, dark):
        """The copy buttons, pin and star: always there, very pale, and full strength on the card under
        the mouse (a favourite's star is always gold, a pinned entry's pin the accent colour). Returns how
        far right the title can go."""
        c = 255 if dark else 0
        right = row.right()
        for field, ico, _tip, rect in self.actions(e, row):
            if hovered and self.hover_pos is not None and rect.contains(self.hover_pos):
                painter.setBrush(QColor(c, c, c, 22 if dark else 16))
                painter.drawRoundedRect(rect, 6, 6)
            s = 16
            spot = QRect(rect.x() + (rect.width() - s) // 2, rect.y() + (rect.height() - s) // 2, s, s)
            done = self.done == (e["uuid"], field)
            if field == "favourite":
                star = star_path(QRectF(spot).adjusted(1, 1, -1, -1))
                if e["favourite"]:
                    painter.setBrush(STAR_COLOR)
                    painter.drawPath(star)
                else:  # quieter than the copy buttons: faint, and only full strength under the mouse
                    on_star = hovered and self.hover_pos is not None and rect.contains(self.hover_pos)
                    painter.setOpacity(1 if on_star else 0.45 if hovered else 0.18)
                    painter.setPen(QPen(self.muted, 1.1))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawPath(star)
                    painter.setPen(Qt.NoPen)
            elif field == "toolbar":
                spot = spot.adjusted(1, 1, -1, -1)
                if e["uuid"] in self.pinned:
                    color = themeColor().name()
                    if color not in self._pin_icons:
                        self._pin_icons[color] = FIF.PIN.icon(color=QColor(color))
                    self._pin_icons[color].paint(painter, spot)
                else:  # faint, like an unstarred star
                    on_pin = hovered and self.hover_pos is not None and rect.contains(self.hover_pos)
                    painter.setOpacity(1 if on_pin else 0.45 if hovered else 0.18)
                    FIF.PIN.render(painter, spot)
            else:
                painter.setOpacity(1 if hovered or done else 0.28)
                (FIF.ACCEPT if done else ico).render(painter, spot)
            painter.setOpacity(1)
            right = min(right, rect.x() - 6)
        return right

    def _paint_title(self, painter, e, r, right):
        """The icon, the title, and a paperclip at its right if the entry has attached files."""
        tile = QRect(r.x() + 12, r.center().y() - self.tile // 2 + 1, self.tile, self.tile)
        draw_entry_tile(painter, tile, e, self.model.icons)
        x = tile.right() + 13
        if e["attachments"]:
            s = 14
            painter.setOpacity(0.6)
            self.ATTACH.render(painter, QRect(right - s, r.center().y() - s // 2, s, s))
            painter.setOpacity(1)
            right -= s + 8

        title_font, title_color = self.title_style(e)
        fm1 = QFontMetrics(title_font)
        width = max(0, right - x)
        y = r.y() + (r.height() - fm1.height()) // 2
        painter.setFont(title_font)
        painter.setPen(title_color)
        painter.drawText(QRect(x, y, width, fm1.height()), Qt.AlignLeft | Qt.AlignVCenter,
                         fm1.elidedText(e["title"], Qt.ElideRight, width))

    def _paint_value(self, painter, e, col, cell, hovered, dark):
        """One of the columns: the username and password (which copy with a double-click: lit up under
        the mouse), the website, folder and dates (quieter)."""
        M = EntryModel
        if col == M.WEBSITE:
            value = e.get("_site")
            if value is None:  # without "https://" and "www.": the part that tells sites apart
                value = e["_site"] = re.sub(r"^[a-z][a-z0-9+.-]*://(www\.)?", "", e["url"], flags=re.I).rstrip("/")
        elif col in (M.MODIFIED, M.CREATED):
            value = self.short_date(e["modified" if col == M.MODIFIED else "created"])
        else:
            value = {M.USERNAME: e["username"], M.PASSWORD: e["password"], M.FOLDER: e["folder"]}.get(col, "")
        if not value:
            return
        box = cell.adjusted(10, 0, -8, 0)
        field = "username" if col == M.USERNAME else "password" if col == M.PASSWORD else None
        if field:
            if hovered and self.hover_pos is not None and cell.contains(self.hover_pos):
                c = 255 if dark else 0
                painter.setBrush(QColor(c, c, c, 22 if dark else 16))
                painter.drawRoundedRect(cell.adjusted(2, 6, -2, -6), 6, 6)
            if self.done == (e["uuid"], field):  # just copied (double-clicked): a tick for a moment
                s = 14
                FIF.ACCEPT.render(painter, QRect(box.right() - s, cell.center().y() - s // 2, s, s))
                box.setRight(box.right() - s - 6)
        dim = e["expired"] or self.model.is_dimmed_backup(e)
        color = EXPIRED_COLOR if dim else self.text_color if field else self.muted
        if col == M.PASSWORD:
            painter.setFont(self.mono)
            fm = QFontMetrics(self.mono)
            if not self.model.is_revealed(e):
                value = MASK
            text = fm.elidedText(value, Qt.ElideRight, box.width())
            if value is MASK or dim or not self.colorize:
                painter.setPen(color)
                painter.drawText(box, Qt.AlignLeft | Qt.AlignVCenter, text)
                return
            x = box.x()  # colour-coded, like the details (monospaced: every character as wide)
            for ch in text:
                w = fm.horizontalAdvance(ch)
                painter.setPen(self.char_colors[char_kind(ch)])
                painter.drawText(QRect(x, box.y(), w + 1, box.height()), Qt.AlignLeft | Qt.AlignVCenter, ch)
                x += w
            return
        painter.setFont(self.small)
        painter.setPen(color)
        painter.drawText(box, Qt.AlignLeft | Qt.AlignVCenter,
                         QFontMetrics(self.small).elidedText(value, Qt.ElideRight, box.width()))


ENTRY_MIME = "application/x-vault-entries"
FOLDER_MIME = "application/x-vault-folder"


class FolderRowDelegate(TreeItemDelegate):
    """The sidebar's rows (All entries, Favourites, the folders): the UI library's drawing, with each
    row's entry count small and grey on the right, the "Folders" heading (with a + for a new folder),
    and the row height set by the row density."""

    def __init__(self, tree):
        super().__init__(tree)
        self.row_height = None
        self.inactive = False  # Password health or Settings showing: no row looks selected

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)  # the name and icon...
        count = self.split(index.data(Qt.DisplayRole))[1]
        if count:  # ...and the count beside it
            size.setWidth(size.width() + QFontMetrics(self._count_font(index, option)).horizontalAdvance(count) + 26)
        if self.row_height:
            size.setHeight(self.row_height)
        return size

    @staticmethod
    def split(text):
        """("Work", "12") from the row's text "Work  (12)"."""
        name, sep, count = (text or "").rpartition("  (")
        return (name, count.rstrip(")")) if sep else (text or "", "")

    def _count_font(self, index, option):
        font = QFont(index.data(Qt.FontRole) or option.font)
        font.setPixelSize(max(9, round(QFontInfo(font).pixelSize() * 0.86)))
        return font

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        name, count = self.split(option.text)
        option.text = name
        if option.rect.width() > 0:  # drawing (not measuring): shortened (…) before the count, not under it
            room = (option.rect.width() - option.decorationSize.width() - 20
                    - (QFontMetrics(self._count_font(index, option)).horizontalAdvance(count) + 14 if count else 0))
            option.text = QFontMetrics(option.font).elidedText(name, Qt.ElideRight, max(20, room))

    def paint(self, painter, option, index):
        muted = QColor("#a3a9af" if isDarkTheme() else "#5c656d")
        if index.data(Qt.UserRole) == FOLDERS_HEADING:
            painter.save()
            font = self._count_font(index, option)
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            painter.setPen(muted)
            rect = option.rect.adjusted(4, 0, -12, -3)
            painter.drawText(rect, Qt.AlignLeft | Qt.AlignBottom, "Folders")
            if index.data(Qt.UserRole + 4):  # editable: + for a new folder
                s = 14
                FIF.ADD.render(painter, QRect(rect.right() - s, rect.bottom() - s, s, s))
            painter.restore()
            return
        if self.inactive:
            option = QStyleOptionViewItem(option)
            option.state &= ~QStyle.State_Selected
        super().paint(painter, option, index)
        count = self.split(index.data(Qt.DisplayRole))[1]
        if count:
            painter.save()
            painter.setFont(self._count_font(index, option))
            painter.setPen(muted)
            painter.drawText(option.rect.adjusted(0, 0, -12, 0), Qt.AlignRight | Qt.AlignVCenter, count)
            painter.restore()


class FolderTree(TreeWidget):
    """Folder tree that accepts entries and folders dragged onto a folder.

    It never moves items itself: drops are reported through signals, the view turns them into
    edits, and the tree is rebuilt from the database.
    """

    entriesDropped = Signal(list, object)  # entry uuids, target folder id (None = root)
    folderDropped = Signal(str, object)  # folder id, target folder id

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setDropIndicatorShown(False)
        self.bin_id = None
        self._hover = None

    # dragging a folder
    def mimeTypes(self):
        return [FOLDER_MIME]

    def mimeData(self, items):
        data = QMimeData()
        data.setData(FOLDER_MIME, QByteArray((items[0].data(0, Qt.UserRole) or "").encode()))
        return data

    def supportedDropActions(self):
        return Qt.CopyAction | Qt.MoveAction

    # dropping onto a folder
    def _target(self, event):
        """The folder item under the cursor if the dragged thing may be dropped there."""
        item = self.itemAt(event.position().toPoint())
        md = event.mimeData()
        if item is None:
            return None
        target = item.data(0, Qt.UserRole)
        if target in (FOLDERS_HEADING, NOTES):  # (a login dropped on Notes doesn't become a note)
            return None
        if target == FAVOURITES:  # entries dropped there are starred
            return item if md.hasFormat(ENTRY_MIME) else None
        target_in_bin = bool(item.data(0, Qt.UserRole + 1))
        if target_in_bin and target != self.bin_id:
            return None  # only the Recycle Bin itself, not folders inside it
        if md.hasFormat(ENTRY_MIME):
            return item
        if md.hasFormat(FOLDER_MIME):
            dragged = bytes(md.data(FOLDER_MIME)).decode()
            if not dragged:
                return None
            ancestor = item  # not onto itself or one of its own subfolders
            while ancestor is not None:
                if ancestor.data(0, Qt.UserRole) == dragged:
                    return None
                ancestor = ancestor.parent()
            source = self._item_for(dragged)
            parent = source.parent() if source else None
            if parent is not None and parent.data(0, Qt.UserRole) == target:
                return None  # already there
            return item
        return None

    def _item_for(self, folder_id):
        it = QTreeWidgetItemIterator(self)
        while it.value():
            if it.value().data(0, Qt.UserRole) == folder_id:
                return it.value()
            it += 1
        return None

    def _set_hover(self, item):
        if self._hover is not item:
            self._hover = item
            self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._hover is None:
            return
        # Drop target: an accent-coloured box (the fluent delegate ignores item backgrounds).
        try:
            row = self.visualItemRect(self._hover)
        except RuntimeError:  # item deleted by a rebuild
            self._hover = None
            return
        rect = QRect(4, row.y() + 1, self.viewport().width() - 8, row.height() - 2)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        accent = QColor(themeColor())
        fill = QColor(accent)
        fill.setAlpha(45)
        painter.setBrush(fill)
        painter.setPen(QPen(accent, 1.5))
        painter.drawRoundedRect(rect, 5, 5)
        painter.end()

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if md.hasFormat(ENTRY_MIME) or md.hasFormat(FOLDER_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        item = self._target(event)
        self._set_hover(item)
        if item is None:
            event.ignore()
        else:
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dragLeaveEvent(self, event):
        self._set_hover(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        item = self._target(event)
        self._set_hover(None)
        if item is None:
            event.ignore()
            return
        target = item.data(0, Qt.UserRole)
        md = event.mimeData()
        # Copy, not Move, so Qt doesn't remove the dragged rows itself.
        event.setDropAction(Qt.CopyAction)
        event.accept()
        if md.hasFormat(ENTRY_MIME):
            uuids = [u for u in bytes(md.data(ENTRY_MIME)).decode().split(",") if u]
            QTimer.singleShot(0, lambda: self.entriesDropped.emit(uuids, target))
        else:
            folder_id = bytes(md.data(FOLDER_MIME)).decode()
            QTimer.singleShot(0, lambda: self.folderDropped.emit(folder_id, target))


class EntryModel(QAbstractTableModel):
    # The last column holds the copy buttons and star when the details are below the list (the
    # columns show then); beside it, only the first column shows and the card draws the rest.
    COLUMNS = ["Name", "Username", "Password", "Website", "Folder", "Modified", "Created", ""]
    TITLE, USERNAME, PASSWORD, WEBSITE, FOLDER, MODIFIED, CREATED, ACTIONS = range(8)
    # Sorting is done here in one Python sort; a QSortFilterProxyModel would call data()
    # tens of thousands of times per sort, which made searching and sorting laggy.
    SORT_KEYS = {
        TITLE: lambda e: e["title"].lower(),
        USERNAME: lambda e: e["username"].lower(),
        PASSWORD: lambda e: 0,
        WEBSITE: lambda e: e["url"].lower(),
        FOLDER: lambda e: e["folder"].lower(),
        MODIFIED: lambda e: e["modified_key"],
        CREATED: lambda e: e["created_key"],
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries = []
        self.show_passwords = False
        self.revealed = set()  # id()s of entries whose password is shown individually
        self.draggable = False  # rows can be dragged onto folders (editable databases only)
        self.icons = None  # EntryIcons for the open database
        self.sort_column, self.sort_order = self.TITLE, Qt.AscendingOrder
        # Old copies in a Backup folder are greyed and italic, except while browsing that folder itself
        self.dim_backups = True

    def is_dimmed_backup(self, e):
        return self.dim_backups and e["backup"]

    def set_entries(self, entries):
        self.beginResetModel()
        self.entries = self._sorted(entries)
        self.endResetModel()

    def _sorted(self, entries):
        return sorted(entries, key=self.SORT_KEYS[self.sort_column],
                      reverse=self.sort_order == Qt.DescendingOrder)

    def sort(self, column, order=Qt.AscendingOrder):
        self.sort_column, self.sort_order = column, order
        self.layoutAboutToBeChanged.emit()
        self.entries = self._sorted(self.entries)
        self.layoutChanged.emit()

    def set_show_passwords(self, show):
        self.show_passwords = show
        self.revealed.clear()
        self.refresh_passwords()

    def is_revealed(self, e):
        return self.show_passwords or id(e) in self.revealed

    def toggle_revealed(self, e):
        """Show or hide one entry's password, independently of "Show passwords"."""
        self.revealed.symmetric_difference_update({id(e)})
        self.refresh_passwords()

    def refresh_passwords(self):
        if self.entries:
            self.dataChanged.emit(self.index(0, self.PASSWORD), self.index(len(self.entries) - 1, self.PASSWORD))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.COLUMNS)

    # Precomputed: combining Qt flags in Python is slow and flags() runs for every cell painted.
    FLAGS = Qt.ItemIsSelectable | Qt.ItemIsEnabled | Qt.ItemNeverHasChildren
    DRAG_FLAGS = FLAGS | Qt.ItemIsDragEnabled

    def flags(self, index):
        return self.DRAG_FLAGS if self.draggable else self.FLAGS

    def mimeTypes(self):
        return [ENTRY_MIME]

    def mimeData(self, indexes):
        uuids = list(dict.fromkeys(self.entries[i.row()]["uuid"] for i in indexes if i.isValid()))
        data = QMimeData()
        data.setData(ENTRY_MIME, QByteArray(",".join(uuids).encode()))
        return data

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLUMNS[section]
        return None

    def data(self, index, role=R_DISPLAY):
        # Called tens of thousands of times while scrolling, so: compare roles as plain ints
        # (comparing Qt enums in Python is ~70x slower) and return early for unused roles.
        if type(role) is not int:
            role = role.value
        if role not in _DATA_ROLES:
            return None
        e = self.entries[index.row()]
        col = index.column()
        if role == R_DISPLAY:
            if col == 2:  # PASSWORD
                return (e["password"] if self.is_revealed(e) else MASK) if e["password"] else ""
            cells = e.get("_cells")
            if cells is None:
                cells = e["_cells"] = (e["title"], e["username"], "", e["url"], e["folder"], e["modified"],
                                       e["created"], "")
            return cells[col]
        if role == R_USER:
            return e
        if role == R_DECORATION:
            if col != 0:
                return None
            return self.icons.get(e) if self.icons else avatar_icon(e["title"])
        if role == R_FOREGROUND:
            return EXPIRED_COLOR if e["expired"] or self.is_dimmed_backup(e) else None
        if role == R_TOOLTIP:
            if col == 0 and e["expired"]:
                return "This entry has expired"
            if col == 0 and self.is_dimmed_backup(e):
                return f"An old copy, kept in the Backup folder ({e['folder']})"
            if col in (1, 2) and e["username" if col == 1 else "password"]:
                return "Double-click to copy and minimise" if setting("minimise_on_copy", True) else "Double-click to copy"
            if col == 3 and e["url"]:
                return f"{e['url']}\nDouble-click to open"
            if col == 4:
                return e["folder"]
            if col in (5, 6):
                return e["modified" if col == 5 else "created"] or None
        return None


# ---------------------------------------------------------------- card view (a trial: the List / Cards switch)

_brand_colors = {}  # icon key -> QColor or None (an icon with no real colour)


def brand_color(entry, icons):
    """The colour an entry's card is tinted with: its site icon's main colour (from its most colourful
    pixels), or its letter avatar's colour. None for an icon with no real colour (black, grey)."""
    own = icons.own(entry) if icons else None
    if own is None:
        return QColor(AVATAR_COLORS[sum(map(ord, entry["title"])) % len(AVATAR_COLORS)])
    icon_id, custom = entry["icon"]
    key = custom or icon_id
    if key not in _brand_colors:
        image = own.pixmap(24, 24).toImage()
        r = g = b = weight = 0.0
        for y in range(image.height()):
            for x in range(image.width()):
                c = image.pixelColor(x, y)
                w = c.alphaF() * c.hsvSaturationF() ** 2 * c.valueF()
                r, g, b, weight = r + c.redF() * w, g + c.greenF() * w, b + c.blueF() * w, weight + w
        color = None
        if weight > 4:  # enough colourful pixels: their average, made clear enough to tint with
            color = QColor.fromRgbF(r / weight, g / weight, b / weight)
            h, s, l, _a = color.getHslF()
            color = QColor.fromHslF(max(h, 0), max(s, 0.5), min(max(l, 0.35), 0.55))
        _brand_colors[key] = color
    return _brand_colors[key]


class CardView(QAbstractScrollArea):
    """The entries as cards in a grid (the List / Cards switch over the list; a trial for now). It shows
    the list's own model with the list's selection, so everything that works on the selected entry
    (details, shortcuts, menus) works here too.

    - Each card is tinted with its site icon's colour; hovering shows Copy username, Copy password and
      Open website, and an entry with 2FA shows its live code (click it to copy).
    - Problems found by Password health show as a mark on the card.
    - With no search: Recent above the entries (the pinned ones are the pins above the cards).
    - The entries used most (counted on this computer, ids only) get double-width cards; worked out
      when the database opens, so cards don't move while you look at them.
    - A click on a pin above the cards finds its entry where it lives: the folders down to it
      open, and the view glides to its card, opened.
    - Drag a card onto a folder's stack, into an open folder, or among the entries not in a folder, to
      move it there (as onto a folder in the sidebar).
    - A click on a card opens it: the whole width, with the entry's details inside (no details panel
      beside the cards); a click on its top, Escape, or choosing another entry closes it.
    - The folders in the one shown are stacks: click one and it grows to the full width with its entries
      inside, the folders around it staying in view; click its top to close it. Searching, Favourites and
      Notes show a flat grid.
    - Inside a folder (picked in the sidebar), a link at the top goes back up a level.
    - Searching glides the cards to their new places rather than jumping."""

    GAP = 10
    MARKS = {"weak": "Weak", "reused": "Reused", "empty": "No password", "expired": "Expired", "old": "Old"}

    def __init__(self, vault):
        super().__init__()
        self.vault = vault
        self.model = vault.model
        self.selection = vault.table.selectionModel()
        self.big = frozenset()  # uuids shown double-width (set_usage)
        self.slots = []  # [(section, row, QRectF, span)] in reading order (span 2: double width)
        self.stacks = []  # [(folder, QRectF)]: the folders in the one shown, as stacks
        self.panels = []  # [(folder, QRectF)]: open folders, grown to the full width with their entries inside
        self.back = None  # (QRectF, folder id or None, name): the link up a level, inside a folder
        self._grow = {}  # folder id -> QRectF: a folder just opened grows from where its stack was
        self._open, self._stack_rows = set(), {}  # open stacks' folder ids; {folder id: its entries' rows}
        self._subfolders = {}  # {folder id (None: the top): [folders in it]}
        self.headings = []  # [(text, QRectF, section)]
        self.height_ = 0
        self.focus_slot = None  # the slot the keyboard is on (an entry can show in two sections)
        self.hover = None  # (slot index, part)
        self._press = None  # (pos, slot index) for dragging a card onto a folder
        self._from = {}  # (section, uuid) -> QRectF, where each card starts gliding from
        self._placed = {}  # (section, uuid) -> QRectF, each card's place in the last layout
        self._t = 1.0
        self._glide_next = False
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet("QAbstractScrollArea { background: transparent; border: none; }")
        self.viewport().setAutoFillBackground(False)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        from qfluentwidgets.components.widgets.scroll_bar import SmoothScrollDelegate
        self.scroll_delegate = SmoothScrollDelegate(self)
        self.scroll_delegate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self.scroll_delegate.verticalSmoothScroll.wheelEvent = self._wheel  # (the cards glide: see _wheel)
        self._wheel_target = None
        self.verticalScrollBar().setSingleStep(40)
        self.verticalScrollBar().valueChanged.connect(lambda _v: (self.viewport().update(), self._place_details()))
        self.opened = None  # (section, uuid): the card opened to show its details (the details panel, inside it)
        self._drop = None  # (folder id or None, QRectF): where dragged cards would go, while dragging
        self._dragging = False  # cards being dragged over the view: an empty place for "not in a folder"
        self._zone = None  # QRectF of that place (only while dragging, when no entries are outside folders)
        self.viewport().setAcceptDrops(True)
        self.drag_scroll = QTimer(self, interval=30, timeout=self._drag_scroll)  # (near the top or bottom edge)
        self._drag_y = 0

        self.glide = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=180)
        self.glide.setEasingCurve(QEasingCurve.OutCubic)
        self.glide.valueChanged.connect(self._glided)
        self.scroller = QVariantAnimation(self, duration=420)  # (gliding: the wheel, or to a revealed card)
        self.scroller.setEasingCurve(QEasingCurve.InOutCubic)
        self.scroller.valueChanged.connect(lambda value: self.verticalScrollBar().setValue(int(value)))
        self.layout_timer = QTimer(self, singleShot=True, interval=0, timeout=self.relayout)
        self.model.modelReset.connect(self._entries_changed)
        self.model.layoutChanged.connect(self._entries_changed)
        self.model.dataChanged.connect(lambda *_: self.viewport().update())
        self.selection.currentChanged.connect(self._current_changed)
        self.tick = QTimer(self, interval=1000, timeout=self._tick)  # the 2FA codes and their countdowns

    # ---- what's shown where

    def k(self):
        return self.vault._list_text / 100

    def set_usage(self, counts, glide=False):
        """The entries used most get double-width cards: at most one in twelve of the database's entries
        (up to 6), used twice or more. Updated as entries are used (glide: the cards move over)."""
        db = self.vault.db
        total = sum(not e["in_bin"] for e in db.entries) if db is not None else len(self.model.entries)
        ranked = sorted((n, u) for u, n in counts.items() if n >= 2)[::-1]
        big = frozenset(u for _n, u in ranked[:max(1, min(6, total // 12))])
        if big == self.big:
            return
        self.big = big
        self._glide_next = glide and self.isVisible()
        self.schedule()

    def _sections(self, cols):
        """[(section, heading, [rows])] for the cards to show."""
        v, entries = self.vault, self.model.entries
        rows = {e["uuid"]: i for i, e in enumerate(entries)}
        everything = list(range(len(entries)))
        if not entries or v.search.text().strip():
            return [("all", "", everything)]
        sections = []
        # (the pinned entries are the pins above the cards: not again here, nor in Recent)
        seen = {rows[e["uuid"]] for e in getattr(v, "pinned_entries", []) if e["uuid"] in rows}
        recent, room = [], cols
        for e in v._entries_for(v._saved_uuids("recent_entries")):
            row = rows.get(e["uuid"])
            if row is None or row in seen:
                continue
            span = self.span(entries[row], cols)
            if span > room:
                break
            recent.append(row)
            room -= span
        if recent:
            sections.append(("recent", "Recent", recent))
        # The folders in this one as stacks (open ones show their entries just below), then the
        # entries kept in this folder itself
        folder = v.folder
        subs = [] if folder in (FAVOURITES, NOTES) or v.db is None else sorted(
            (f for f in v.db.folders if f["parent"] == folder and f["id"] != v.db.bin_id), key=folder_sort_key)
        self._open = set(v._saved_uuids("open_stacks"))
        self._stack_rows = {}
        if subs:
            for f in v.db.folders:  # (every folder: open ones show the folders inside them too)
                self._stack_rows[f["id"]] = [i for i, e in enumerate(entries) if f["id"] in e["folder_ids"]]
            self._subfolders = {}
            for f in folders_in_order(v.db.folders, v.db.bin_id):
                if f["id"] != v.db.bin_id:
                    self._subfolders.setdefault(f["parent"], []).append(f)
            sections.append(("folders", "Folders", subs))
            everything = [i for i, e in enumerate(entries) if e["folder_id"] == folder]
            if everything or (self._dragging and v.db is not None and v.db.writable):  # (dragging: room to drop)
                sections.append(("all", "Not in a folder" if folder is None else v.list_title.text(), everything))
        elif sections:
            sections.append(("all", v.list_title.text() or "All entries", everything))
        else:
            sections.append(("all", "", everything))
        return sections

    def toggle_stack(self, folder_id):
        self.set_stack_open(folder_id, folder_id not in self.vault._saved_uuids("open_stacks"))

    def set_stack_open(self, folder_id, on):
        """Opens a folder's stack in place (its entries just below, the cards under it gliding down) or
        closes it. Which stacks are open is remembered for the database (folder ids only)."""
        ids = [i for i in self.vault._saved_uuids("open_stacks") if i != folder_id] + ([folder_id] if on else [])
        if set(ids) == set(self.vault._saved_uuids("open_stacks")):
            return
        self.vault._save_uuids("open_stacks", ids)
        self._glide_next = self.isVisible()
        self.relayout()

    def reveal(self, uuid):
        """A pinned entry, found where it lives: the folders down to it opened in place, its card there
        opened, and the view gliding to it. Outside the folder shown (or while searching): from All
        entries."""
        v = self.vault
        e = next((e for e in v.db.entries if e["uuid"] == uuid), None) if v.db is not None else None
        if e is None or e["in_bin"]:
            return False
        inside = v.folder is None or v.folder == e["folder_id"] or v.folder in e["folder_ids"]
        if not inside or v.search.text().strip():
            self.window().show_entry(uuid)  # (All entries, the search cleared)
        parent = {f["id"]: f["parent"] for f in v.db.folders}
        chain, f = [], e["folder_id"]
        while f is not None and f != v.folder:
            chain.append(f)
            f = parent.get(f)
        if chain:
            saved = v._saved_uuids("open_stacks")
            v._save_uuids("open_stacks", saved + [c for c in chain if c not in saved])
        section = f"folder:{e['folder_id']}" if chain else "all"
        row = next((r for r, x in enumerate(self.model.entries) if x["uuid"] == uuid), None)
        if row is None:
            return False
        v.table.selectRow(row)  # (first: choosing it closes any other opened card)
        self.opened = (section, uuid)
        self._glide_next = self.isVisible()
        self.relayout()
        i = self._opened_slot()
        if i is None:
            self.opened = None
            return False
        self.focus_slot = i
        bar = self.verticalScrollBar()
        self._glide_to(self.slots[i][2].top() - round(34 * self.k()), 420, QEasingCurve.InOutCubic)
        self.viewport().update()
        return True

    # ---- dropping cards on folders

    def _drop_target(self, pos):
        """(folder id or None for the top, its QRectF in the content) for cards dropped at pos: a folder's
        stack, an open folder (the deepest one at pos), or the entries not in a folder (to the folder
        shown); None where nothing takes them (Recent, the gaps, a search, Favourites or Notes)."""
        v = self.vault
        if v.db is None or not v.db.writable or v.search.text().strip() or v.folder in (FAVOURITES, NOTES):
            return None
        at = QPointF(pos) + QPointF(0, self.verticalScrollBar().value())
        for f, rect in self.stacks:
            if rect.contains(at):
                return f["id"], rect
        for f, rect in reversed(self.panels):  # (an inner folder's card is listed after the one it's in)
            if rect.contains(at):
                return f["id"], rect
        loose = [rect for section, _row, rect, _span in self.slots if section == "all"]
        heading = next((rect for _t, rect, section in self.headings if section == "all"), None)
        if self._zone is not None:
            loose = loose + [self._zone]
        if loose or heading is not None:
            area = QRectF(heading if heading is not None else loose[0])
            for rect in loose:
                area = area.united(rect)
            if heading is None and not self.stacks:  # (only these entries: the whole view takes them)
                area = area.united(QRectF(0, 0, self.viewport().width(), max(self.height_, self.viewport().height())))
            if area.contains(at):
                return v.folder, area.adjusted(-4, -2, 4, 4)
        return None

    def _set_dragging(self, on):
        if on != self._dragging:
            self._dragging = on
            self.relayout()

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(ENTRY_MIME):
            event.acceptProposedAction()
            self._set_dragging(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        pos = event.position().toPoint()
        self._drag_y = pos.y()
        edge = round(40 * self.k())
        if pos.y() < edge or pos.y() > self.viewport().height() - edge:
            if not self.drag_scroll.isActive():
                self.drag_scroll.start()
        else:
            self.drag_scroll.stop()
        target = self._drop_target(pos)
        if target != self._drop:
            self._drop = target
            self.viewport().update()
        if target is None:
            event.ignore()
        else:
            event.setDropAction(Qt.CopyAction)  # (Copy, so Qt removes nothing itself)
            event.accept()

    def _drag_scroll(self):
        edge = round(40 * self.k())
        bar = self.verticalScrollBar()
        if self._drag_y < edge:
            bar.setValue(bar.value() - round(14 * self.k()))
        elif self._drag_y > self.viewport().height() - edge:
            bar.setValue(bar.value() + round(14 * self.k()))
        else:
            self.drag_scroll.stop()

    def dragLeaveEvent(self, event):
        self.drag_scroll.stop()
        self._drop = None
        self._set_dragging(False)
        self.viewport().update()

    def dropEvent(self, event):
        self.drag_scroll.stop()
        target = self._drop_target(event.position().toPoint())
        self._drop = None
        self._set_dragging(False)
        self.viewport().update()
        if target is None:
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        uuids = [u for u in bytes(event.mimeData().data(ENTRY_MIME)).decode().split(",") if u]
        folder = target[0]
        QTimer.singleShot(0, lambda: self.vault._on_entries_dropped(uuids, folder))

    def _glide_to(self, value, duration, curve):
        bar = self.verticalScrollBar()
        value = int(min(max(value, 0), bar.maximum()))
        self._wheel_target = value
        self.scroller.stop()
        self.scroller.setDuration(duration)
        self.scroller.setEasingCurve(curve)
        self.scroller.setStartValue(bar.value())
        self.scroller.setEndValue(value)
        self.scroller.start()

    def _wheel(self, event):
        """A mouse wheel's notch glides the cards about a card's height (more notches while gliding go
        further); a touchpad's small steps follow the fingers exactly."""
        bar = self.verticalScrollBar()
        delta = event.angleDelta().y()
        if not delta:
            return
        if delta % 120 or not event.pixelDelta().isNull():  # a touchpad (or a free-spinning wheel)
            self.scroller.stop()
            step = event.pixelDelta().y() or delta
            bar.setValue(bar.value() - step)
            return
        gliding = self.scroller.state() == QAbstractAnimation.Running and self._wheel_target is not None
        start = self._wheel_target if gliding else bar.value()
        self._glide_to(start - delta / 120 * round(100 * self.k()), 260, QEasingCurve.OutCubic)

    def _back_target(self):
        """(folder id or None, its name) one level up, when inside a folder with no search; else None."""
        v = self.vault
        if v.folder is None or v.db is None or v.search.text().strip():
            return None
        record = next((f for f in v.db.folders if f["id"] == v.folder), None)
        parent = record["parent"] if record else None
        name = next((f["name"] for f in v.db.folders if f["id"] == parent), None) if parent else None
        return parent, name or "All entries"

    def _back_at(self, pos):
        if not getattr(self, "back", None):
            return None
        rect, _target, name = self.back
        k = self.k()
        font = QFont(self.vault.delegate.small)
        font.setPixelSize(round(13 * k))
        w = QFontMetrics(font).horizontalAdvance(name) + round(34 * k)
        box = QRectF(rect.x(), rect.y() - self.verticalScrollBar().value(), w, rect.height())
        return ("back", box) if box.contains(QPointF(pos)) else None

    def go_back(self):
        """Up a level: the parent folder (or All entries) in the sidebar."""
        if not getattr(self, "back", None):
            return
        target = self.back[1]
        item = next((it for it in self._tree_items() if it.data(0, Qt.UserRole) == target), None)
        if item is not None:
            self.vault.tree.setCurrentItem(item)

    def _close_at(self, pos):
        top = self.verticalScrollBar().value()
        return next((("close", f["id"]) for f, rect in self.panels
                     if self._panel_head(rect.translated(0, -top)).contains(QPointF(pos))), None)

    def _stack_at(self, pos):
        top = self.verticalScrollBar().value()
        return next((("stack", j) for j, (_f, rect) in enumerate(self.stacks)
                     if rect.translated(0, -top).contains(QPointF(pos))), None)

    def span(self, e, cols):
        return 2 if cols >= 3 and e["uuid"] in self.big else 1

    def _item_span(self, item, cols, section=None):
        if isinstance(item, dict):  # a folder: an open one takes the whole width
            return cols if item["id"] in self._open else 1
        if self.opened is not None and self.opened == (section, self.model.entries[item]["uuid"]):
            return cols  # an opened card: the whole width too
        return self.span(self.model.entries[item], cols)

    def detail_height(self):
        """The room an opened card gives the entry's details, under its own top."""
        return round(280 * self.k())

    def _opened_slot(self):
        if self.opened is None:
            return None
        return next((i for i, (section, row, _r, _s) in enumerate(self.slots)
                     if (section, self.model.entries[row]["uuid"]) == self.opened), None)

    def set_opened(self, key):
        """Opens the card (section, uuid) to show its details, or closes the one open (None)."""
        if key == self.opened:
            return
        self.opened = key
        self._glide_next = True
        self.relayout()

    def _place_details(self):
        """The details panel sits inside the opened card, under its top (hidden while cards glide)."""
        host = self.vault.details
        if host.parent() is not self.viewport():
            return
        i = self._opened_slot()
        if i is None or self._t < 1.0:
            host.hide()
            return
        r = self._rect_at(i)
        k = self.k()
        pad = round(6 * k)
        top = r.y() + self.card_height() - round(10 * k)
        host.setGeometry(QRect(int(r.x() + pad), int(top), int(r.width() - 2 * pad), int(r.bottom() - pad - top)))
        host.show()
        host.raise_()

    def _grid(self, items, section, x0, width, cols, y):
        """Places cards and folders in rows from y, double-width cards where they fit (a gap one leaves is
        filled with the next single card; folders keep their order). An open folder grows to the full
        width with its entries inside, the folders after it carrying on below. Returns the y under the
        last row."""
        gap, h = self.GAP, self.card_height()
        cell = (width - gap * (cols - 1)) / cols
        pending, col, row = list(items), 0, []

        def end_row(y):  # (every card in a row as tall as its tallest: a long name wraps)
            tallest = max((rect.height() for rect in row), default=h)
            for rect in row:
                rect.setHeight(tallest)
            row.clear()
            return y + tallest + gap

        while pending:
            if isinstance(pending[0], dict):
                pick = 0 if self._item_span(pending[0], cols) <= cols - col else None
            else:
                pick = next((i for i, item in enumerate(pending[:8])
                             if not isinstance(item, dict) and self._item_span(item, cols, section) <= cols - col), None)
            if pick is None:  # nothing fits what's left of this row: the next row
                y, col = end_row(y), 0
                continue
            item = pending.pop(pick)
            if isinstance(item, dict) and item["id"] in self._open:
                y, col = self._open_folder(item, x0, width, y), 0
                continue
            span = self._item_span(item, cols, section)
            tall = not isinstance(item, dict) and span == cols and self.opened == (section, self.model.entries[item]["uuid"])
            w = cell * span + gap * (span - 1)
            extra = 0 if isinstance(item, dict) else self._extra(self.model.entries[item], w, span >= 2)
            rect = QRectF(x0 + col * (cell + gap), y, w, h + extra + (self.detail_height() if tall else 0))
            if isinstance(item, dict):  # a folder, as a stack
                self.stacks.append((item, rect))
            else:
                self.slots.append((section, item, rect, span))
            row.append(rect)
            col += span
            if col >= cols:
                y, col = end_row(y), 0
        if col:
            y = end_row(y)
        return y

    def _open_folder(self, f, x0, width, y):
        """An open folder: a full-width card with its name at the top and inside it the folders in it (as
        stacks, which open the same way, inside it) and then its own entries. Returns where the next
        row starts."""
        k, gap = self.k(), self.GAP
        pad = round(12 * k)
        inner = width - 2 * pad
        inner_cols = max(1, int((inner + gap) // (round(200 * k) + gap)))
        items = self._subfolders.get(f["id"], []) + [i for i in self._stack_rows.get(f["id"], [])
                                                      if self.model.entries[i]["folder_id"] == f["id"]]
        index = len(self.panels)
        self.panels.append(None)  # (its place: drawn before the folders opened inside it)
        start = y + round(58 * k)
        end = self._grid(items, f"folder:{f['id']}", x0 + pad, inner, inner_cols, start) if items \
            else start + round(24 * k) + gap
        bottom = end - gap + pad
        self.panels[index] = (f, QRectF(x0, y, width, bottom - y))
        return bottom + gap

    TITLE_LINES = 3  # (a longer name: its last line ends in …)

    def _issue(self, e):
        """The health mark a card shows (the worst problem Password health found), or None."""
        health = getattr(self.vault.window(), "health", None)
        problems = health.problems(e["uuid"]) if health is not None else None
        return min(problems, key=lambda name: health_order(name)) if problems else None

    def _mark_font(self):
        font = QFont(self.vault.delegate.small)
        font.setPixelSize(round(11 * self.k()))
        return font

    def _title_font(self, big):
        font = QFont(self.vault.delegate.font)
        font.setWeight(QFont.DemiBold)
        font.setPixelSize(round((16 if big else 14) * self.k()))
        return font

    def title_lines(self, e, card_width, big):
        """The card's name wrapped to the room beside its tile (less the health mark's, if it has one)."""
        k = self.k()
        pad, t = round(12 * k), round((42 if big else 34) * k)
        width = card_width - 2 * pad - t - round(10 * k)
        issue = self._issue(e)
        if issue:
            width -= QFontMetrics(self._mark_font()).horizontalAdvance(self.MARKS.get(issue, issue)) + round(20 * k)
        key = (e["title"], int(width), big, k)
        cache = self.__dict__.setdefault("_lines", {})
        if key in cache:
            return cache[key]
        fm = QFontMetrics(self._title_font(big))
        lines, line = [], ""
        for word in e["title"].split():
            trial = f"{line} {word}" if line else word
            if fm.horizontalAdvance(trial) <= width:
                line = trial
                continue
            if line:
                lines.append(line)
            while fm.horizontalAdvance(word) > width and len(word) > 1:  # (a word too long for a line)
                cut = max(1, next((n for n in range(len(word), 0, -1) if fm.horizontalAdvance(word[:n]) <= width), 1))
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        if line or not lines:
            lines.append(line)
        if len(lines) > self.TITLE_LINES:
            rest = " ".join(lines[self.TITLE_LINES - 1:])
            lines = lines[:self.TITLE_LINES - 1] + [fm.elidedText(rest, Qt.ElideRight, int(width))]
        if len(cache) > 4000:
            cache.clear()
        cache[key] = lines
        return lines

    def _line_height(self, big):
        return round((21 if big else 19) * self.k())

    def _extra(self, e, card_width, big):
        """How much taller a card is for a name on more than one line."""
        return (len(self.title_lines(e, card_width, big)) - 1) * self._line_height(big)

    def card_height(self):
        return round(90 * self.k())

    def schedule(self):
        self.layout_timer.start()

    def _entries_changed(self):
        # At once, not scheduled: the cards and stacks hold rows of the old list, and a repaint before
        # the layout caught up read past its end (searching on a Mac crashed, 18 Dec 2026)
        self._glide_next = self.isVisible()
        self.relayout()

    def relayout(self):
        """Works out every card's place: rows of equal-width cards (as many columns as fit), double-width
        ones where they fit, filling a gap a double-width card left with the next single one."""
        k = self.k()
        gap = self.GAP
        width = self.viewport().width() - 14  # room for the scrollbar
        cols = max(1, int((width + gap) // (round(220 * k) + gap)))
        cell = (width - gap * (cols - 1)) / cols
        h = self.card_height()
        old = dict(self._placed) if self._glide_next else {}  # (where each card was, by section and entry)
        old_stacks = {f["id"]: rect for f, rect in self.stacks} if self._glide_next else {}
        self.slots, self.headings, self.stacks, self.panels = [], [], [], []
        self.back = None
        self._zone = None
        y = 2.0
        entries = self.model.entries
        self.back = self._back_target()
        if self.back is not None:
            self.back = (QRectF(2, y, width, round(28 * k)),) + self.back
            y += round(34 * k)
        for section, heading, rows in self._sections(cols):
            if heading:
                self.headings.append((heading, QRectF(2, y, width, round(26 * k)), section))
                y += round(30 * k)
            if section == "all" and not rows:  # dragging, and none outside the folders: a place to drop
                self._zone = QRectF(2, y, width, h)
                y += h + gap
            y = self._grid(rows, section, 2, width, cols, y)
            y += round(8 * k)
        self.height_ = y
        self._placed = {(section, entries[row]["uuid"]): rect for section, row, rect, _span in self.slots}
        self._grow = {f["id"]: old_stacks[f["id"]] for f, _rect in self.panels if f["id"] in old_stacks}
        bar = self.verticalScrollBar()
        bar.setPageStep(self.viewport().height())
        bar.setRange(0, max(0, int(y - self.viewport().height())))
        if self.focus_slot is not None and self.focus_slot >= len(self.slots):
            self.focus_slot = None
        self.hover = None
        if old and self._glide_next:
            self._from = old
            self.glide.stop()
            self._t = 0.0
            self.glide.start()
        self._glide_next = False
        if self.opened is not None and self._opened_slot() is None:
            self.opened = None
        self._place_details()
        self.sync_tick()
        self._show_current()
        self.viewport().update()

    def _rect_at(self, i):
        """Slot i's card in the viewport (while gliding: on its way there)."""
        section, row, rect, _span = self.slots[i]
        if self._t < 1.0:
            start = self._from.get((section, self.model.entries[row]["uuid"]))
            if start is not None:
                t = self._t
                rect = QRectF(start.x() + (rect.x() - start.x()) * t, start.y() + (rect.y() - start.y()) * t,
                              start.width() + (rect.width() - start.width()) * t,
                              start.height() + (rect.height() - start.height()) * t)
        return rect.translated(0, -self.verticalScrollBar().value())

    def _glided(self, t):
        self._t = t
        self.viewport().update()
        if t >= 1.0:
            self._place_details()

    def sync_tick(self):
        """The 2FA countdown runs only while the cards are on screen (not in the list, not minimised)."""
        run = (self.isVisible() and not self.window().isMinimized()
               and any(self.model.entries[row]["totp"] for _s, row, _r, _n in self.slots
                       if row < len(self.model.entries)))
        if run and not self.tick.isActive():
            self.tick.start()
            self.viewport().update()  # (catch up after a pause)
        elif not run:
            self.tick.stop()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sync_tick()

    def _tick(self):
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.relayout()

    def showEvent(self, event):
        super().showEvent(event)
        self.relayout()

    # ---- the parts of a card

    def parts(self, i, rect=None):
        """{part: QRectF} of slot i's card: tile, title, user, mark, buttons (username, password, url)
        and the 2FA code."""
        section, row, _, span = self.slots[i]
        e = self.model.entries[row]
        r = rect or self._rect_at(i)
        big = span >= 2
        lines = self.title_lines(e, r.width(), big)
        if self.opened == (section, e["uuid"]):  # an opened card: its top (the details fill the rest)
            top = self.card_height() + (len(lines) - 1) * self._line_height(big)
            r = QRectF(r.x(), r.y(), r.width(), min(r.height(), top))
        k = self.k()
        pad = round(12 * k)
        t = round((42 if big else 34) * k)
        out = {"tile": QRectF(r.x() + pad, r.y() + pad, t, t)}
        text_x = r.x() + pad + t + round(10 * k)
        line_h = self._line_height(big)
        out["title"] = QRectF(text_x, r.y() + pad - 1 + (round(20 * k) - line_h) / 2, r.right() - pad - text_x,
                              line_h * len(lines))
        out["user"] = QRectF(text_x, out["title"].bottom() - (round(20 * k) - line_h) / 2, r.right() - pad - text_x,
                             round(18 * k))
        bh = round(26 * k)
        bottom = r.bottom() - pad + 2 - bh
        x = (text_x if big else r.x() + pad) - 4  # (under the name on a double-width card: its tile is bigger)
        for field in ("username", "password", "url"):
            if e[field]:
                out[field] = QRectF(x, bottom, round(30 * k), bh)
                x += round(32 * k)
        if e["totp"]:
            w = round(92 * k)
            out["totp"] = QRectF(r.right() - pad - w + 4, bottom, w, bh)
        out["meta"] = QRectF(r.x() + pad, bottom, r.width() - 2 * pad - (out["totp"].width() if "totp" in out else 0), bh)
        return out

    def _part_at(self, pos):
        for i in range(len(self.slots) - 1, -1, -1):
            rect = self._rect_at(i)
            if rect.contains(QPointF(pos)):
                parts = self.parts(i, rect)
                show_buttons = self._buttons_shown(i)
                for part in ("totp", "username", "password", "url"):
                    if part in parts and parts[part].contains(QPointF(pos)) and (part == "totp" or show_buttons):
                        return i, part
                return i, "card"
        return None

    def _buttons_shown(self, i):
        return (self.hover is not None and self.hover[0] == i) or self.slots[i][3] >= 2

    # ---- drawing

    def paintEvent(self, event):
        p = QPainter(self.viewport())
        try:
            self._paint(p, event)
        finally:
            # An error part way through must not leave the painter open: on a Mac the window's next
            # update then crashed (Qt flushed a drawing surface it no longer had)
            p.end()

    def _paint(self, p, event):
        p.setRenderHint(QPainter.Antialiasing)
        k = self.k()
        dark = isDarkTheme()
        d = self.vault.delegate
        clip = QRectF(event.rect())
        top = self.verticalScrollBar().value()
        heading_font = getFont(round(12 * k))
        heading_font.setPixelSize(round(12 * k))
        p.setFont(heading_font)
        if self.back is not None:
            rect, _target, name = self.back
            r = rect.translated(0, -top)
            box = self._back_at(QPoint(int(r.x() + 2), int(r.center().y())))
            if box and r.intersects(clip):
                b = box[1]
                accent = QColor(themeColor())
                if self.hover and self.hover[0] == "back":
                    fill = QColor(accent)
                    fill.setAlpha(40 if dark else 22)
                    p.setPen(Qt.NoPen)
                    p.setBrush(fill)
                    p.drawRoundedRect(b, b.height() / 2, b.height() / 2)
                a = round(14 * k)
                color = accent.lighter(130) if dark else accent.darker(110)
                FIF.LEFT_ARROW.icon(color=color).paint(p, QRect(int(b.x() + round(9 * k)), int(b.center().y() - a / 2), a, a))
                back_font = QFont(d.small)
                back_font.setPixelSize(round(13 * k))
                back_font.setWeight(QFont.DemiBold)
                p.setFont(back_font)
                p.setPen(color)
                p.drawText(b.adjusted(round(28 * k), 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, name)
                p.setFont(heading_font)
        for text, rect, _section in self.headings:
            r = rect.translated(0, -top)
            if r.intersects(clip):
                p.setPen(d.muted)
                p.drawText(r.adjusted(4, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, text)
        for f, rect in self.panels:
            start = self._grow.get(f["id"]) if self._t < 1 else None
            if start is not None:  # just opened: growing from where its stack was
                t = self._t
                rect = QRectF(start.x() + (rect.x() - start.x()) * t, start.y() + (rect.y() - start.y()) * t,
                              start.width() + (rect.width() - start.width()) * t,
                              start.height() + (rect.height() - start.height()) * t)
            r = rect.translated(0, -top)
            if r.intersects(clip):
                self._paint_panel(p, f, r, dark)
        for j, (f, rect) in enumerate(self.stacks):
            r = rect.translated(0, -top)
            if r.intersects(clip):
                self._paint_stack(p, j, f, r, dark)
        current = self.selection.currentIndex().row() if self.selection.currentIndex().isValid() else -1
        title_font = QFont(d.font)
        title_font.setWeight(QFont.DemiBold)
        mono = QFont(d.mono)
        mono.setPixelSize(round(15 * k))
        health = getattr(self.vault.window(), "health", None)
        for i in range(len(self.slots)):
            rect = self._rect_at(i)
            if not rect.intersects(clip):
                continue
            section, row, _, _span = self.slots[i]
            if row >= len(self.model.entries):
                continue
            e = self.model.entries[row]
            opacity = self._t if self._from and (section, e["uuid"]) not in self._from else 1.0
            p.setOpacity(opacity)
            self._paint_card(p, i, rect, e, row == current, dark, title_font, mono, health)
        p.setOpacity(1.0)
        if self._zone is not None:  # the empty place for entries taken out of their folders
            r = self._zone.translated(0, -top)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(d.muted, 1, Qt.DashLine))
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
            p.setPen(d.muted)
            p.drawText(r, Qt.AlignCenter, "Drop here to take it out of its folder")
        if self._drop is not None:  # where the dragged cards would go
            r = self._drop[1].translated(0, -top).adjusted(-1, -1, 1, 1)
            accent = QColor(themeColor())
            fill = QColor(accent)
            fill.setAlpha(36 if dark else 24)
            p.setBrush(fill)
            p.setPen(QPen(accent, 2, Qt.DashLine))
            p.drawRoundedRect(r, 13, 13)
        if not self.slots and not self.stacks:
            p.setPen(d.muted)
            p.drawText(self.viewport().rect(), Qt.AlignCenter, "No entries here")

    def _paint_card(self, p, i, rect, e, selected, dark, title_font, mono, health):
        d = self.vault.delegate
        k = self.k()
        hovered = self.hover is not None and self.hover[0] == i
        brand = brand_color(e, self.model.icons)
        r = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 12) if dark else QColor(255, 255, 255, 215))
        p.drawRoundedRect(r, 12, 12)
        if brand is not None:
            tint = QColor(brand)
            tint.setAlpha((44 if dark else 30) + (14 if hovered else 0))
            p.setBrush(tint)
            p.drawRoundedRect(r, 12, 12)
            edge = QColor(brand)
            edge.setAlpha(110 if dark else 90)
        else:
            if hovered:
                p.setBrush(QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 8))
                p.drawRoundedRect(r, 12, 12)
            edge = QColor(255, 255, 255, 30) if dark else QColor(0, 0, 0, 30)
        if selected:
            p.setPen(QPen(QColor(themeColor()), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        else:
            p.setPen(QPen(edge, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 12, 12)
        parts = self.parts(i, rect)
        draw_entry_tile(p, parts["tile"].toRect(), e, self.model.icons)
        dim = e["expired"] or self.model.is_dimmed_backup(e)
        big = self.slots[i][3] >= 2
        font = QFont(title_font)
        font.setPixelSize(round((16 if big else 14) * k))
        p.setFont(font)
        # A mark for a problem Password health found
        issue = self._issue(e)
        title_rect = parts["title"]
        if issue:
            mark_font = QFont(d.small)
            mark_font.setPixelSize(round(11 * k))
            text = self.MARKS.get(issue, issue)
            mw = QFontMetrics(mark_font).horizontalAdvance(text) + round(14 * k)
            mark = QRectF(rect.right() - round(10 * k) - mw, rect.y() + round(10 * k), mw, round(18 * k))
            color = QColor("#d13438" if issue in ("weak", "empty", "expired") else "#c27c00" if issue == "reused"
                           else ("#8a9199" if dark else "#7a828a"))
            fill = QColor(color)
            fill.setAlpha(45 if dark else 28)
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(mark, mark.height() / 2, mark.height() / 2)
            p.setFont(mark_font)
            p.setPen(color.lighter(150) if dark else color.darker(115))
            p.drawText(mark, Qt.AlignCenter, text)
            p.setFont(font)
            title_rect = title_rect.adjusted(0, 0, -(mw + round(6 * k)), 0)
        p.setPen(EXPIRED_COLOR if dim else d.text_color)
        line_h = self._line_height(big)
        for n, line in enumerate(self.title_lines(e, rect.width(), self.slots[i][3] >= 2)):
            p.drawText(QRectF(title_rect.x(), title_rect.y() + n * line_h, title_rect.width() + 4, line_h),
                       Qt.AlignLeft | Qt.AlignVCenter, line)
        small = QFont(d.small)
        small.setPixelSize(round(12 * k))
        p.setFont(small)
        p.setPen(d.muted)
        fm = QFontMetrics(small)
        p.drawText(parts["user"], Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(e["username"] or ("Secure note" if e["note"] else ""), Qt.ElideRight, int(parts["user"].width())))
        # The bottom row: the buttons (on the card under the mouse, and always on a double-width card),
        # else the website; and the live 2FA code
        if self._buttons_shown(i):
            for field, ico in (("username", AppIcon("person")), ("password", AppIcon("key")),
                               ("url", icon("GLOBE", "LINK"))):
                if field not in parts:
                    continue
                b = parts[field]
                under = self.hover == (i, field)
                p.setPen(Qt.NoPen)
                c = 255 if dark else 0
                p.setBrush(QColor(c, c, c, (34 if under else 16) if dark else (24 if under else 12)))
                p.drawRoundedRect(b, 6, 6)
                s = round(16 * k)
                box = QRect(int(b.center().x() - s / 2), int(b.center().y() - s / 2), s, s)
                if d.done == (e["uuid"], field):
                    FIF.ACCEPT.icon(color=QColor(themeColor())).paint(p, box)
                else:
                    (ico.icon() if hasattr(ico, "icon") else ico).paint(p, box)
        else:
            host = favicon.site_host(e["url"]) if e["url"] else ""
            if self.vault.search.text().strip() and e["folder"]:
                host = e["folder"]
            p.setPen(d.muted)
            p.drawText(parts["meta"], Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(host, Qt.ElideRight, int(parts["meta"].width())))
        if "totp" in parts:
            self._paint_code(p, parts["totp"], e, mono, dark, i)

    def _paint_stack(self, p, j, f, rect, dark):
        """A folder as a small pile of cards: its icon, name and number of entries, and the icons of the
        first few. An open one is a single card with an accent edge (its entries are below it)."""
        d = self.vault.delegate
        k = self.k()
        is_open = f["id"] in self._open
        hovered = self.hover == ("stack", j)
        rows = [row for row in self._stack_rows.get(f["id"], []) if row < len(self.model.entries)]
        lift = round(4 * k)
        front = QRectF(rect) if is_open else QRectF(rect).adjusted(0, 2 * lift, -2 * lift, 0)
        base = QColor(255, 255, 255, 12) if dark else QColor(255, 255, 255, 215)
        edge = QColor(255, 255, 255, 34) if dark else QColor(0, 0, 0, 34)
        if not is_open:  # the cards behind it
            for n in (2, 1):
                layer = front.translated(n * lift, -n * lift).adjusted(0.5, 0.5, -0.5, -0.5)
                p.setBrush(QColor(255, 255, 255, 6 * (3 - n)) if dark else QColor(250, 250, 250, 120 + 40 * (2 - n)))
                p.setPen(QPen(edge, 1))
                p.drawRoundedRect(layer, 12, 12)
        r = front.adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(base)
        p.drawRoundedRect(r, 12, 12)
        if hovered:
            p.setBrush(QColor(255, 255, 255, 12) if dark else QColor(0, 0, 0, 9))
            p.drawRoundedRect(r, 12, 12)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(themeColor()), 2) if is_open else QPen(edge, 1))
        p.drawRoundedRect(r, 12, 12)
        pad = round(12 * k)
        t = round(34 * k)
        tile = QRectF(r.x() + pad, r.y() + pad, t, t)
        p.setPen(Qt.NoPen)
        p.setBrush(TILE_COLORS[dark])
        p.drawRoundedRect(tile, t / 4.2, t / 4.2)
        own = self.model.icons.folder(f.get("icon") or (48, None)) if self.model.icons else None
        s = round(t * 0.6)
        box = QRect(int(tile.x() + (t - s) / 2), int(tile.y() + (t - s) / 2), s, s)
        (own or FIF.FOLDER.icon(color=QColor(themeColor()))).paint(p, box)
        text_x = tile.right() + round(10 * k)
        font = QFont(d.font)
        font.setWeight(QFont.DemiBold)
        font.setPixelSize(round(14 * k))
        p.setFont(font)
        p.setPen(d.text_color)
        title = QRectF(text_x, r.y() + pad - 1, r.right() - pad - text_x - round(18 * k), round(20 * k))
        p.drawText(title, Qt.AlignLeft | Qt.AlignVCenter, QFontMetrics(font).elidedText(f["name"], Qt.ElideRight, int(title.width())))
        small = QFont(d.small)
        small.setPixelSize(round(12 * k))
        p.setFont(small)
        p.setPen(d.muted)
        n = len(rows)
        p.drawText(QRectF(text_x, title.bottom(), title.width(), round(18 * k)), Qt.AlignLeft | Qt.AlignVCenter,
                   "Empty" if not n else f"{n} {'entry' if n == 1 else 'entries'}")
        # The first few entries' icons
        ts = round(20 * k)
        y = r.bottom() - pad - ts + 2
        for m, row in enumerate(rows[:3 if r.width() < 260 * k else 5]):
            draw_entry_tile(p, QRect(int(r.x() + pad + m * (ts + round(5 * k))), int(y), ts, ts),
                            self.model.entries[row], self.model.icons)

    def _panel_head(self, rect):
        """The top of an open folder's card (rect: the card in the viewport): a click there closes it."""
        return QRectF(rect.x(), rect.y(), rect.width(), round(52 * self.k()))

    def _paint_panel(self, p, f, rect, dark):
        """An open folder: its card grown to the full width, its icon, name, size and Close at the top,
        its entries inside."""
        d = self.vault.delegate
        k = self.k()
        accent = QColor(themeColor())
        r = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 12) if dark else QColor(255, 255, 255, 215))
        p.drawRoundedRect(r, 14, 14)  # (plain, as its stack was: the outline marks it open)
        head = self._panel_head(rect)
        hovered = self.hover == ("close", f["id"])
        if hovered:
            p.setBrush(QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 7))
            p.drawRoundedRect(head.adjusted(1, 1, -1, 0), 14, 14)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(accent, 1.5))
        p.drawRoundedRect(r, 14, 14)
        pad = round(12 * k)
        t = round(34 * k)
        tile = QRectF(r.x() + pad, r.y() + pad, t, t)
        p.setPen(Qt.NoPen)
        p.setBrush(TILE_COLORS[dark])
        p.drawRoundedRect(tile, t / 4.2, t / 4.2)
        own = self.model.icons.folder(f.get("icon") or (48, None)) if self.model.icons else None
        s = round(t * 0.6)
        (own or FIF.FOLDER.icon(color=accent)).paint(p, QRect(int(tile.x() + (t - s) / 2), int(tile.y() + (t - s) / 2), s, s))
        font = QFont(d.font)
        font.setWeight(QFont.DemiBold)
        font.setPixelSize(round(15 * k))
        p.setFont(font)
        p.setPen(d.text_color)
        x = tile.right() + round(10 * k)
        name_w = QFontMetrics(font).horizontalAdvance(f["name"])
        p.drawText(QRectF(x, tile.y(), name_w + 2, t), Qt.AlignLeft | Qt.AlignVCenter, f["name"])
        small = QFont(d.small)
        small.setPixelSize(round(12 * k))
        p.setFont(small)
        p.setPen(d.muted)
        n = len(self._stack_rows.get(f["id"], []))
        p.drawText(QRectF(x + name_w + round(10 * k), tile.y(), round(140 * k), t), Qt.AlignLeft | Qt.AlignVCenter,
                   "Empty" if not n else f"{n} {'entry' if n == 1 else 'entries'}")
        if not n:
            p.setPen(d.muted)
            p.drawText(QRectF(r.x() + pad, head.bottom(), r.width(), round(24 * k)), Qt.AlignLeft | Qt.AlignVCenter,
                       "Nothing in this folder")

    def _paint_code(self, p, box, e, mono, dark, i):
        """The 2FA code with a ring that empties as its time runs out (a tick once copied)."""
        k = self.k()
        try:
            value, left = totp.code(e["totp"])
            period = e["totp"].get("period", 30) or 30
        except Exception:  # an unreadable secret: nothing to show
            return
        if self.hover == (i, "totp"):
            c = 255 if dark else 0
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c, c, c, 22 if dark else 14))
            p.drawRoundedRect(box, 6, 6)
        ring = QRectF(box.x() + 5 * k, box.center().y() - 7 * k, 14 * k, 14 * k)
        accent = QColor(themeColor())
        low = left <= 5
        track = QColor(accent)
        track.setAlpha(50)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(track, 2.5 * k))
        p.drawEllipse(ring)
        p.setPen(QPen(QColor("#d13438") if low else accent, 2.5 * k))
        p.drawArc(ring, 90 * 16, int(360 * 16 * left / period))
        p.setFont(mono)
        p.setPen(self.vault.delegate.text_color)
        if self.vault.delegate.done == (e["uuid"], "totp"):
            p.setPen(accent)
            value = "Copied"
        elif len(value) == 6:
            value = f"{value[:3]} {value[3:]}"
        p.drawText(box.adjusted(24 * k, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, value)

    # ---- selection, mouse and keyboard

    def _current_changed(self, current, _previous):
        if self.opened is not None and (not current.isValid() or self.model.entries[current.row()]["uuid"] != self.opened[1]):
            self.set_opened(None)
        if self.focus_slot is not None and (self.focus_slot >= len(self.slots)
                                            or self.slots[self.focus_slot][1] != current.row()):
            self.focus_slot = None
        self._show_current()
        self.viewport().update()

    def _current_slot(self):
        index = self.selection.currentIndex()
        if not index.isValid():
            return None
        if self.focus_slot is not None and self.focus_slot < len(self.slots) and self.slots[self.focus_slot][1] == index.row():
            return self.focus_slot
        # An entry can show in two sections: one already on screen, else its card among all the entries
        mine = [i for i in range(len(self.slots)) if self.slots[i][1] == index.row()]
        top, bottom = self.verticalScrollBar().value(), self.verticalScrollBar().value() + self.viewport().height()
        return next((i for i in mine if self.slots[i][2].top() >= top and self.slots[i][2].bottom() <= bottom),
                    mine[-1] if mine else None)

    def _show_current(self):
        """Scrolls the selected entry's card into view."""
        i = self._current_slot()
        if i is None or not self.isVisible():
            return
        rect = self.slots[i][2]
        bar = self.verticalScrollBar()
        if rect.height() + 8 > self.viewport().height():
            rect = QRectF(rect.x(), rect.y(), rect.width(), self.viewport().height() - 8)
        if rect.top() - 4 < bar.value():
            bar.setValue(int(rect.top() - 4 - (30 * self.k() if rect.top() < 60 else 0)))
        elif rect.bottom() + 4 > bar.value() + self.viewport().height():
            bar.setValue(int(rect.bottom() + 4 - self.viewport().height()))

    def _select(self, i):
        self.focus_slot = i
        self.vault.table.selectRow(self.slots[i][1])
        self._show_current()
        self.viewport().update()

    def mouseMoveEvent(self, event):  # (QAbstractScrollArea forwards the viewport's)
        pos = event.position().toPoint()
        if self._press and event.buttons() & Qt.LeftButton and self.model.draggable:
            start, i = self._press
            if (pos - start).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                self._drag(i)
                return
        hover = self._part_at(pos) or self._stack_at(pos) or self._close_at(pos) or self._back_at(pos)
        if hover != self.hover:
            self.hover = hover
            self.viewport().setCursor(Qt.PointingHandCursor if hover and hover[1] != "card" else Qt.ArrowCursor)
            self.viewport().update()

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        hit = self._part_at(pos)
        self.setFocus(Qt.MouseFocusReason)
        if hit is None:
            if self._back_at(pos) and event.button() == Qt.LeftButton:
                self.go_back()
                return
            close = self._close_at(pos)
            if close and event.button() == Qt.LeftButton:
                self.set_stack_open(close[1], False)
                return
            stack = self._stack_at(pos)
            if stack and event.button() == Qt.LeftButton:
                folder_id = self.stacks[stack[1]][0]["id"]
                self.toggle_stack(folder_id)
            return
        i, part = hit
        self._select(i)
        if event.button() != Qt.LeftButton:
            return
        e = self.model.entries[self.slots[i][1]]
        if part == "url":
            self.vault.open_url()
        elif part in ("username", "password", "totp"):
            self.vault._copy_field(e, part)
        else:
            self._press = (pos, i)

    def mouseReleaseEvent(self, event):
        press, self._press = self._press, None
        if press is not None and event.button() == Qt.LeftButton and press[1] < len(self.slots):
            section, row, _r, _s = self.slots[press[1]]
            key = (section, self.model.entries[row]["uuid"])
            self.set_opened(None if self.opened == key else key)

    def mouseDoubleClickEvent(self, event):
        pos = event.position().toPoint()
        if self._stack_at(pos) or self._close_at(pos) or self._back_at(pos):
            self.mousePressEvent(event)  # (two quick clicks on a folder: opened, then closed again)
            return
        hit = self._part_at(pos)
        if hit and hit[1] == "card":
            self.vault._on_double_click(self.model.index(self.slots[hit[0]][1], 0))

    def _tree_items(self):
        it = QTreeWidgetItemIterator(self.vault.tree)
        while it.value():
            yield it.value()
            it += 1

    def contextMenuEvent(self, event):
        hit = self._part_at(event.pos())
        if hit:
            self._select(hit[0])
        index = self.model.index(self.slots[hit[0]][1], 0) if hit else QModelIndex()
        self.vault._context_menu(event.pos(), index=index, at=event.globalPos())

    def viewportEvent(self, event):
        if event.type() == QEvent.Leave and self.hover is not None:
            self.hover = None
            self.viewport().update()
        if event.type() == QEvent.ToolTip:
            hit = self._part_at(event.pos())
            tips = {"username": "Copy username (Ctrl+B)", "password": "Copy password (Ctrl+C)",
                    "url": "Open website (Ctrl+U)", "totp": "Copy 2FA code (Ctrl+T)"}
            stack = None if hit else self._stack_at(event.pos())
            close = None if hit or stack else self._close_at(event.pos())
            if stack or close:
                name = self.stacks[stack[1]][0]["name"] if stack else next(f["name"] for f, _r in self.panels if f["id"] == close[1])
                QToolTip.showText(event.globalPos(), f"{name}\n" + ("Click to close it" if close else "Click to open it here"),
                                  self.viewport())
                return True
            if hit and hit[1] in tips:
                QToolTip.showText(event.globalPos(), tips[hit[1]], self.viewport())
            elif hit:
                e = self.model.entries[self.slots[hit[0]][1]]
                health = getattr(self.vault.window(), "health", None)
                problems = health.problems(e["uuid"]) if health is not None else None
                QToolTip.showText(event.globalPos(), "\n".join([e["title"]] + list((problems or {}).values())),
                                  self.viewport())
            else:
                QToolTip.hideText()
            return True
        return super().viewportEvent(event)

    def _drag(self, i):
        from PySide6.QtGui import QDrag
        row = self.slots[i][1]
        drag = QDrag(self)
        drag.setMimeData(self.model.mimeData([self.model.index(row, 0)]))
        picture = self.viewport().grab(self._rect_at(i).toRect())
        drag.setPixmap(picture)
        drag.setHotSpot(QPoint(picture.width() // 2, picture.height() // 2))
        drag.exec(Qt.CopyAction)
        self._set_dragging(False)  # (dropped elsewhere, or let go)

    def keyPressEvent(self, event):
        key = event.key()
        if not self.slots:
            return super().keyPressEvent(event)
        i = self._current_slot()
        if key == Qt.Key_Escape and self.opened is not None:
            self.set_opened(None)
            return
        if key == Qt.Key_Space and i is not None:  # Space opens the card (or closes it), as a click does
            section, row, _r, _s = self.slots[i]
            k = (section, self.model.entries[row]["uuid"])
            self.set_opened(None if self.opened == k else k)
            return
        if key in (Qt.Key_Return, Qt.Key_Enter) and i is not None:
            e = self.model.entries[self.slots[i][1]]
            if e["password"]:  # Enter copies the password (as a double-click does)
                self.vault._on_double_click(self.model.index(self.slots[i][1], 0))
            else:
                self.vault.edit_entry()
            return
        moves = {Qt.Key_Left: -1, Qt.Key_Right: 1}
        if key in moves:
            self._select(min(max((i if i is not None else -1) + moves[key], 0), len(self.slots) - 1))
        elif key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown):
            if i is None:
                return self._select(0)
            here = self.slots[i][2]
            down = key in (Qt.Key_Down, Qt.Key_PageDown)
            distance = self.viewport().height() * 0.8 if key in (Qt.Key_PageUp, Qt.Key_PageDown) else 1
            target_y = here.center().y() + (distance if down else -distance)
            rows = [j for j, (_s, _r, rect, _n) in enumerate(self.slots)
                    if (rect.top() > here.top() if down else rect.top() < here.top())]
            if not rows:
                return
            # the nearest row in that direction (at least `distance` away for Page Up/Down), then the card
            # closest to this one's middle
            row_tops = sorted({self.slots[j][2].top() for j in rows}, reverse=not down)
            want = next((t for t in row_tops if (t >= target_y - here.height() / 2 if down else t <= target_y)),
                        row_tops[-1]) if distance > 1 else row_tops[0]
            same_row = [j for j in rows if self.slots[j][2].top() == want]
            self._select(min(same_row, key=lambda j: abs(self.slots[j][2].center().x() - here.center().x())))
        elif key == Qt.Key_Home:
            self._select(0)
        elif key == Qt.Key_End:
            self._select(len(self.slots) - 1)
        else:
            super().keyPressEvent(event)


def health_order(issue):
    return health.ISSUES.get(issue, ("", 9))[1]



def folder_sort_key(f, bin_id=None):
    """A to Z, case aside and numbers by value (Folder 2 before Folder 10); the Recycle Bin last."""
    name = f["name"].casefold()
    return (f["id"] == bin_id, [(0, int(part), "") if part.isdigit() else (1, 0, part)
                                for part in re.split(r"(\d+)", name) if part])


def folders_in_order(folders, bin_id=None):
    """The folders as the sidebar shows them: each level A to Z, a folder's own folders under it."""
    children = {}
    for f in folders:
        children.setdefault(f["parent"], []).append(f)
    out = []

    def walk(parent):
        for f in sorted(children.get(parent, []), key=lambda f: folder_sort_key(f, bin_id)):
            out.append(f)
            walk(f["id"])
    walk(None)
    known = {f["id"] for f in out}
    return out + [f for f in folders if f["id"] not in known]  # (any whose folder is missing: as they were)


class CellDoubleClick(QObject):
    """Calls `callback(index)` when a cell in `view` is double-clicked.

    The frameless FluentWindow doesn't receive real double-click events on Windows,
    so this also detects two quick presses on the same cell.
    """

    def __init__(self, view, callback):
        super().__init__(view)
        self.view = view
        self.callback = callback
        self.last = (None, 0.0)
        view.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() not in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            return False
        if event.button() != Qt.LeftButton:
            return False
        index = self.view.indexAt(event.position().toPoint())
        if not index.isValid():
            return False
        cell = (index.row(), index.column())
        if event.type() == QEvent.MouseButtonDblClick:
            self.last = (None, 0.0)
            self.callback(index)
            return True
        now = time.monotonic()
        last_cell, last_time = self.last
        if last_cell == cell and now - last_time <= QApplication.styleHints().mouseDoubleClickInterval() / 1000:
            self.last = (None, 0.0)
            self.callback(index)
            return True
        self.last = (cell, now)
        return False


def local_shortcut(keys, widget, handler):
    """Keyboard shortcut that only works while `widget` (or a child of it) has focus.

    The context must be set with setContext(): PySide ignores a `context=` constructor argument,
    which left shortcuts window-wide (e.g. Ctrl+C in the search box copied a password)."""
    shortcut = QShortcut(QKeySequence(keys), widget)
    shortcut.setContext(Qt.WidgetWithChildrenShortcut)
    shortcut.activated.connect(handler)
    return shortcut


class IconOrTextButton(PushButton):
    """A PushButton that can drop its text (setText("")) for just its icon, centred. (The UI library
    places the icon as if text followed it, which puts it off the edge of a narrow button.)"""

    def paintEvent(self, e):
        if self.text():
            return super().paintEvent(e)
        QPushButton.paintEvent(self, e)
        if self.icon().isNull():
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if not self.isEnabled():
            painter.setOpacity(0.3628)
        elif self.isPressed:
            painter.setOpacity(0.786)
        w, h = self.iconSize().width(), self.iconSize().height()
        self._drawIcon(self._icon, painter, QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h))


def caption(text):
    label = CaptionLabel(text)
    label.setTextColor("#6b6b6b", "#a0a0a0")
    return label


class GripHandle(QSplitterHandle):
    """Splitter handle drawn as a hairline divider along its length, broken in the middle by a
    column of dots (a grip no scrollbar thumb looks like); both darken on hover."""

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self.setAttribute(Qt.WA_Hover)

    def event(self, e):
        if e.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self.update()
        return super().event(e)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        hover = self.underMouse()
        ink = 255 if isDarkTheme() else 0
        # Drawn as if the handle stood upright (between side-by-side widgets); a handle between
        # stacked widgets swaps x and y
        vertical = self.orientation() == Qt.Vertical
        length = self.width() if vertical else self.height()
        mid = (self.height() if vertical else self.width()) // 2  # the 1 px line's pixel column
        place = (lambda x, y, w, h: QRectF(y, x, h, w)) if vertical else QRectF
        dots, size, pitch = 4, 3, 6
        grip = (dots - 1) * pitch + size
        start = (length - grip) / 2
        gap = 6  # clear space between the line and the dots
        p.setBrush(QColor(ink, ink, ink, 60 if hover else 28))
        p.drawRect(place(mid, 0, 1, max(0, start - gap)))
        p.drawRect(place(mid, start + grip + gap, 1, max(0, length - start - grip - gap)))
        p.setBrush(QColor(ink, ink, ink, 170 if hover else 100))
        for i in range(dots):
            p.drawEllipse(place(mid + 0.5 - size / 2, start + i * pitch, size, size))


class GripSplitter(QSplitter):
    """Splitter with grip handles whose position is saved in settings under `key`.

    When the window resizes, side panels keep their size: the last widget grows in a
    horizontal splitter (tree | table) and the first in a vertical one (table / notes)."""

    def __init__(self, orientation, key, widgets, default_sizes, parent=None):
        super().__init__(orientation, parent)
        self.setChildrenCollapsible(False)
        self.setHandleWidth(16)
        for w in widgets:
            self.addWidget(w)
        self.set_layout(orientation, key, default_sizes)
        self.splitterMoved.connect(self.save_position)

    def save_position(self, *_):
        settings.setValue(self.key, self.saveState())

    def set_layout(self, orientation, key, default_sizes):
        """Side by side or stacked, with the position saved under `key` (one per orientation: a saved
        position includes it)."""
        self.key = key
        self.setOrientation(orientation)
        grow = self.count() - 1 if orientation == Qt.Horizontal else 0
        for i in range(self.count()):
            self.setStretchFactor(i, 1 if i == grow else 0)
        self._restore(default_sizes)
        # Again once the switch has been laid out: sizes set while the orientation and the panes'
        # contents were still changing were lost
        QTimer.singleShot(0, self, lambda: self.key == key and self._restore(default_sizes))

    def _restore(self, default_sizes):
        self.setSizes(default_sizes)
        state = settings.value(self.key)
        if state is not None:
            self.restoreState(state)

    def createHandle(self):
        return GripHandle(self.orientation(), self)


class SearchBox(SearchLineEdit):
    """Search box whose clear button (×) shows whenever there's a search, not only while the box has
    the cursor (the UI library hides it then)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.textChanged.connect(self._show_clear)

    def _show_clear(self, *_):
        self.clearButton.setVisible(bool(self.text()))

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._show_clear()

    # Also when set or cleared with signals blocked (as Vault does, so as not to search again)
    def setText(self, text):
        super().setText(text)
        self._show_clear()

    def clear(self):
        super().clear()
        self._show_clear()


class RecentList(QFrame):
    """The recently used entries, floating under the empty search box (`anchor`): pick one to show it.
    Nothing in it takes the cursor, so typing carries on in the search box (which hides it). A click
    anywhere else hides it too, also where the cursor doesn't go (empty space, headings, the title bar)."""

    picked = Signal(str)  # an entry's uuid
    cleared = Signal()
    ROW_HEIGHT = 30

    def __init__(self, parent, anchor):
        super().__init__(parent, objectName="recentList")
        self.anchor = anchor
        self.setFocusPolicy(Qt.NoFocus)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(2)
        head = QHBoxLayout()
        head.setContentsMargins(8, 0, 0, 0)
        head.addWidget(caption("Recently used"))
        head.addStretch(1)
        self.clear_btn = TransparentPushButton("Clear")
        self.clear_btn.setFocusPolicy(Qt.NoFocus)
        self.clear_btn.setFixedHeight(26)
        self.clear_btn.setToolTip("Forget the recently used entries")
        self.clear_btn.clicked.connect(self.cleared)
        head.addWidget(self.clear_btn)
        layout.addLayout(head)
        self.list = ListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # (it's never more than RECENT_MAX)
        self.list.setIconSize(QSize(18, 18))
        # Pick on press (like a dropdown), so nothing that happens before release can lose the click
        self.list.itemPressed.connect(lambda item: self.picked.emit(item.data(Qt.UserRole)))
        layout.addWidget(self.list)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 60))
        self.setGraphicsEffect(shadow)
        self.hide()

    def showEvent(self, event):
        super().showEvent(event)
        QApplication.instance().installEventFilter(self)  # only while showing

    def hideEvent(self, event):
        super().hideEvent(event)
        QApplication.instance().removeEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and self.isVisible():
            at = event.globalPosition().toPoint()
            inside = lambda w: w.rect().contains(w.mapFromGlobal(at))
            if not inside(self) and not inside(self.anchor):
                self.hide()  # (the click itself still goes where it was aimed)
        return False

    def paintEvent(self, _event):
        """Opaque, since it covers the chips and list underneath."""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dark = isDarkTheme()
        p.setPen(QColor(255, 255, 255, 36) if dark else QColor(0, 0, 0, 36))
        p.setBrush(QColor("#2c2c2c" if dark else "#ffffff"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

    def set_entries(self, entries, icons):
        self.list.clear()
        for e in entries:
            item = QListWidgetItem(icons.get(e) if icons else avatar_icon(e["title"]), e["title"] or "(no title)")
            item.setData(Qt.UserRole, e["uuid"])
            item.setSizeHint(QSize(0, self.ROW_HEIGHT))
            self.list.addItem(item)
        self.list.setFixedHeight(len(entries) * self.ROW_HEIGHT + 4)
        self.adjustSize()

    def step(self, delta):
        """Up or Down from the search box: moves the highlight (from none to the first or last)."""
        count = self.list.count()
        row = self.list.currentRow()
        row = (0 if delta > 0 else count - 1) if row < 0 else max(0, min(count - 1, row + delta))
        self.list.setCurrentRow(row)

    def current_uuid(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None


class EntryChips(QWidget):
    """Entries chosen with "Show in toolbar", as chips along the top of the list and details: click
    one to show that entry. A second row when they don't fit in one; those that don't fit in two go in
    a "+N" menu at the end."""

    picked = Signal(str)  # an entry's uuid
    removed = Signal(str)
    copy = Signal(str, str)  # an entry's uuid, and "username", "password" or "totp" (its right-click menu)
    HEIGHT, CHIP_HEIGHT, GAP = 42, 28, 6  # (HEIGHT: with one row)
    ROWS = 2  # at most, so many pins can't push the entries far down
    ROW = CHIP_HEIGHT + GAP  # each row after the first adds this
    LEFT, RIGHT = 22, 14  # in line with the list's heading

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.chips = []  # (uuid, title, icon, button)
        self.fields = {}  # uuid: the fields it has to copy ("username", "password", "totp")
        self._shown = None  # what the chips were made from, so unchanged lists aren't rebuilt
        self.more = PushButton("")
        self.more.setParent(self)
        self.more.setFixedHeight(self.CHIP_HEIGHT)
        self.more.clicked.connect(self._more_menu)
        self._style(self.more)
        self.hide()

    @staticmethod
    def _style(button):
        qss = "PushButton { border-radius: 14px; padding: 0px 12px 0px 10px; }"
        setCustomStyleSheet(button, qss, qss)

    def set_entries(self, entries, icons):
        fields = {e["uuid"]: [f for f in ("username", "password", "totp") if e[f]] for e in entries}
        shown = [(e["uuid"], e["title"], repr(e["icon"]), fields[e["uuid"]]) for e in entries]
        if shown == self._shown:
            return
        self._shown = shown
        self.fields = fields
        for *_rest, button in self.chips:
            button.deleteLater()
        self.chips = []
        for e in entries:
            title = e["title"] or "(no title)"
            ico = icons.get(e) if icons else avatar_icon(e["title"])
            button = PushButton(ico, title, self)
            button.setFixedHeight(self.CHIP_HEIGHT)
            button.setIconSize(QSize(16, 16))
            button.setToolTip(f"Show “{title}”")
            button.setContextMenuPolicy(Qt.CustomContextMenu)
            button.clicked.connect(lambda _=False, u=e["uuid"]: self.picked.emit(u))
            button.customContextMenuRequested.connect(
                lambda pos, u=e["uuid"], b=button: self._chip_menu(u, b.mapToGlobal(pos)))
            self._style(button)
            self.chips.append((e["uuid"], title, ico, button))
        self.setVisible(bool(self.chips))
        self._place()

    def _chip_menu(self, uuid, pos):
        menu = RoundMenu(parent=self)
        for field, ico, tip in EntryDelegate.ACTIONS:  # Copy username, Copy password, Copy 2FA code
            if field in self.fields.get(uuid, ()):
                menu.addAction(Action(ico, tip.split(" (")[0],
                                      triggered=lambda _=False, f=field: self.copy.emit(uuid, f)))
        if self.fields.get(uuid):
            menu.addSeparator()
        menu.addAction(Action(FIF.UNPIN, "Remove from toolbar", triggered=lambda: self.removed.emit(uuid)))
        menu.exec(pos, ani=False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def _place(self):
        """Lays the chips out left to right, onto a second row when they don't fit in one; when they don't
        fit in two, the rest go behind "+N" at the end of the last row. The strip is as tall as its rows."""
        room = self.width() - self.LEFT - self.RIGHT
        widths = [button.sizeHint().width() for *_rest, button in self.chips]

        def lay(last_room):
            """(row, x) for each chip that fits, in order; the last row has `last_room`."""
            spots, row, x = [], 0, 0
            for w in widths:
                if x and x + w > (last_room if row == self.ROWS - 1 else room) and row < self.ROWS - 1:
                    row, x = row + 1, 0
                if x + w > (last_room if row == self.ROWS - 1 else room):
                    break
                spots.append((row, x))
                x += w + self.GAP
            return spots

        spots = lay(room)
        if len(spots) < len(widths):
            self.more.setText(f"+{len(widths)}")  # (widest it gets: room for it is kept on the last row)
            spots = lay(room - self.more.sizeHint().width() - self.GAP)
        top = (self.HEIGHT - self.CHIP_HEIGHT) // 2 + 4
        for i, (*_rest, button) in enumerate(self.chips):
            button.setVisible(i < len(spots))
            if i < len(spots):
                row, x = spots[i]
                button.setGeometry(self.LEFT + x, top + row * self.ROW, widths[i], self.CHIP_HEIGHT)
        self.hidden = self.chips[len(spots):]
        self.more.setVisible(bool(self.hidden))
        rows = spots[-1][0] + 1 if spots else 1
        if self.hidden:
            row, x = (spots[-1][0], spots[-1][1] + widths[len(spots) - 1] + self.GAP) if spots else (0, 0)
            self.more.setText(f"+{len(self.hidden)}")
            self.more.setToolTip(f"{len(self.hidden)} more")
            self.more.setGeometry(self.LEFT + x, top + row * self.ROW, self.more.sizeHint().width(), self.CHIP_HEIGHT)
        self.setFixedHeight(self.HEIGHT + (rows - 1) * self.ROW)

    def _more_menu(self):
        menu = RoundMenu(parent=self)
        for uuid, title, ico, _button in self.hidden:
            menu.addAction(Action(ico, title, triggered=lambda _=False, u=uuid: self.picked.emit(u)))
        menu.exec(self.more.mapToGlobal(QPoint(0, self.more.height() + 2)), ani=False)


def star_icon(filled, size=16):
    """A star: filled (a favourite) or an outline (not)."""
    scale = 3
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    path = star_path(QRectF(2, 2, size * scale - 4, size * scale - 4))
    if filled:
        p.setPen(Qt.NoPen)
        p.setBrush(STAR_COLOR)
    else:
        p.setPen(QPen(QColor("#c5cbd0" if isDarkTheme() else "#5c656d"), 1.4 * scale))
    p.drawPath(path)
    p.end()
    pm.setDevicePixelRatio(scale)
    return QIcon(pm)


def copy_button(tip, on_click):
    """A copy button that turns into a tick for a moment once it has copied."""
    button = TransparentToolButton(FIF.COPY)
    button.setToolTip(shortcut_text(tip))
    button.is_copy = True  # a FieldRow with one copies when clicked anywhere

    def clicked():
        on_click()
        button.setIcon(FIF.ACCEPT)
        QTimer.singleShot(1500, lambda: shiboken_alive(button) and button.setIcon(FIF.COPY))
    button.clicked.connect(clicked)
    return button


def shiboken_alive(widget):
    """False once Qt has deleted the widget (e.g. a details row rebuilt for another entry)."""
    import shiboken6
    return shiboken6.isValid(widget)


# Health problems shown as a small label by the password: (text, style), most serious first
STRENGTH_CHIPS = [("weak", "Weak", "bad"), ("empty", "", None), ("reused", "Reused", "warn"),
                  ("expired", "Expired", "bad"), ("old", "Old", "info")]
CHIP_COLORS = {  # style: ((light background, text), (dark background, text))
    "good": (("#dcf2e2", "#17612d"), ("#173a22", "#8fd9a4")),
    "warn": (("#fbe8d2", "#7f4306"), ("#3d2a12", "#f2b36b")),
    "bad": (("#fde2e1", "#a4262c"), ("#44191b", "#ff9a9e")),
    "info": (("#e1ecf8", "#1d4f8a"), ("#1b2a3d", "#9cc3f0")),
}


def password_html(password, colorize, dark=None):
    """A revealed password as rich text: monospaced, each character coloured by its kind (for a dark
    or light background; by default the theme's)."""
    dark = isDarkTheme() if dark is None else dark
    plain = PASSWORD_PLAIN[dark] if colorize else ("#ffffff" if dark else "#000000")
    out = []
    for ch in password:
        kind = char_kind(ch) if colorize else "lower"
        text = {"<": "&lt;", ">": "&gt;", "&": "&amp;", " ": "&nbsp;"}.get(ch, ch)
        if kind in PASSWORD_COLORS:
            out.append(f'<span style="color:{PASSWORD_COLORS[kind][dark]}; font-weight:600">{text}</span>')
        else:
            out.append(f'<span style="color:{plain}">{text}</span>')
    return "".join(out)


class FieldRow(QWidget):
    """One line of the details pane: a small label over the value, with its buttons on the right.
    A hairline separates it from the row above."""

    def __init__(self, label, value=None, parent=None):
        super().__init__(parent)
        self.first = False
        self.line = QHBoxLayout(self)
        self.line.setContentsMargins(18, 9, 10, 9)
        self.line.setSpacing(2)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.label = caption(label)
        texts.addWidget(self.label)
        self.value = value if value is not None else BodyLabel("")
        if isinstance(self.value, QLabel):
            self.value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.value.setMinimumWidth(1)  # long values are cut off rather than widening the pane
            self.value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        texts.addWidget(self.value)
        self.line.addLayout(texts, 1)

    copy = None  # its copy button: clicking anywhere on the row copies

    def add_button(self, button):
        button.setFixedSize(34, 34)
        button.setIconSize(QSize(16, 16))
        self.line.addWidget(button, 0, Qt.AlignVCenter)
        if getattr(button, "is_copy", False):
            self.copy = button
            self.setAttribute(Qt.WA_Hover)
            if isinstance(self.value, QLabel) and not self.value.textInteractionFlags() & Qt.LinksAccessibleByMouse:
                self.value.setTextInteractionFlags(Qt.NoTextInteraction)  # its clicks go to the row
            self.setToolTip("Click to copy")
        return button

    def event(self, e):
        if self.copy is not None and e.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self.update()
        return super().event(e)

    def mouseReleaseEvent(self, e):
        if self.copy is not None and e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.copy.click()
        else:
            super().mouseReleaseEvent(e)

    def mousePressEvent(self, e):
        if self.copy is None:
            super().mousePressEvent(e)  # (accepted, so the release comes here)

    def paintEvent(self, _event):
        p = QPainter(self)
        dark = isDarkTheme()
        if self.copy is not None and self.underMouse():  # it's all one button
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 8))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(4, 2, -4, -2), 6, 6)
        if not self.first:
            p.setPen(QColor(255, 255, 255, 22) if dark else QColor(0, 0, 0, 20))
            p.drawLine(18, 0, self.width() - 18, 0)


class NotesPanel(QWidget):
    """The selected entry, beside the list: its icon, title and folder; a row for each field
    (username, password, website, 2FA code, extra fields, attachments) with buttons to copy, show
    or open it; then its notes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(340)
        self.entry = None
        self.revealed = False
        root = self.outer = QVBoxLayout(self)
        root.setContentsMargins(18, 20, 26, 14)
        root.setSpacing(0)
        vault = lambda: self.window().vault
        self.below = False  # under the list: a strip with tabs (see set_below)

        self.head_box = QWidget()  # (not shown below the list: the list shows which entry it is)
        head = self.head = QHBoxLayout(self.head_box)
        head.setContentsMargins(0, 0, 0, 18)
        head.setSpacing(16)
        self.icon = QLabel()
        self.icon.setFixedSize(56, 56)
        head.addWidget(self.icon, 0, Qt.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.title = TitleLabel("")
        self.title.setMinimumWidth(1)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        names.addWidget(self.title)
        sub = QHBoxLayout()
        sub.setSpacing(0)
        self.path = caption("")
        self.modified = caption("")
        for label in (self.path, self.modified):
            label.setMinimumWidth(1)
        sub.addWidget(self.path)
        sub.addWidget(self.modified, 1)
        names.addLayout(sub)
        head.addLayout(names, 1)
        self.fav_btn = TransparentToolButton(star_icon(False))
        self.fav_btn.setFixedSize(36, 36)
        self.fav_btn.clicked.connect(lambda: vault().toggle_favourite())
        head.addWidget(self.fav_btn, 0, Qt.AlignVCenter)
        self.history_btn = TransparentToolButton(icon("HISTORY"))
        self.history_btn.setFixedSize(36, 36)
        self.history_btn.setToolTip(shortcut_text("History: earlier versions of this entry (Ctrl+H)"))
        self.history_btn.clicked.connect(lambda: vault().show_history())
        head.addWidget(self.history_btn, 0, Qt.AlignVCenter)
        self.edit_btn = IconOrTextButton(FIF.EDIT, "Edit")
        self.edit_btn.setToolTip(shortcut_text("Edit (Enter)"))
        self.edit_btn.clicked.connect(lambda: vault().edit_entry())
        head.addWidget(self.edit_btn, 0, Qt.AlignVCenter)
        root.addWidget(self.head_box)

        # The fields, on a card
        self.card = SimpleCardWidget()
        fields = QVBoxLayout(self.card)
        fields.setContentsMargins(0, 3, 0, 3)
        fields.setSpacing(0)
        self.user_row = FieldRow("Username")
        self.user_row.add_button(copy_button("Copy username (Ctrl+B)", lambda: vault().copy_username()))
        self.pw_value = QLabel()
        self.pw_value.setTextFormat(Qt.RichText)
        self.pw_row = FieldRow("Password", self.pw_value)
        self.chip = QLabel()
        self.pw_row.line.addWidget(self.chip, 0, Qt.AlignVCenter)
        self.pw_row.line.addSpacing(6)
        self.eye = self.pw_row.add_button(TransparentToolButton(FIF.VIEW))
        self.eye.clicked.connect(lambda: vault().toggle_password())  # (the list's column follows it)
        self.pw_row.add_button(copy_button("Copy password (Ctrl+C)", lambda: vault().copy_password()))
        self.url_value = BodyLabel("")
        self.url_value.linkActivated.connect(lambda _link: vault().open_url())
        self.url_row = FieldRow("Website", self.url_value)
        self.url_value.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        opener = self.url_row.add_button(TransparentToolButton(icon("GLOBE", "LINK")))
        opener.setToolTip(shortcut_text("Open website (Ctrl+U)"))
        opener.clicked.connect(lambda: vault().open_url())
        self.url_row.add_button(copy_button("Copy website", lambda: vault().copy_url()))

        # Live 2FA code, shown only for entries that have one
        code = QWidget()
        t = QHBoxLayout(code)
        t.setContentsMargins(0, 0, 0, 0)
        t.setSpacing(10)
        self.totp_code = StrongBodyLabel("")
        qss = f"StrongBodyLabel {{ {mono_font_qss(20)} letter-spacing: 2px; }}"
        setCustomStyleSheet(self.totp_code, qss, qss)
        t.addWidget(self.totp_code)
        self.totp_ring = ProgressRing()
        self.totp_ring.setFixedSize(20, 20)
        self.totp_ring.setStrokeWidth(3)
        self.totp_ring.setTextVisible(False)
        self.totp_ring.setUseAni(False)  # it moves one step a second; animating each step cost ~4% CPU
        t.addWidget(self.totp_ring)
        self.totp_left = caption("")
        # Fixed size: changing its text every second then doesn't re-lay out the whole window.
        self.totp_left.setFixedSize(self.totp_left.fontMetrics().horizontalAdvance("88s") + 6,
                                    self.totp_left.fontMetrics().height() + 4)
        t.addWidget(self.totp_left)
        t.addStretch(1)
        self.totp_box = FieldRow("2FA code", code)
        self.totp_box.add_button(copy_button("Copy 2FA code (Ctrl+T)", lambda: vault().copy_totp()))
        self.totp_timer = QTimer(self, interval=1000, timeout=self._tick)

        # Extra fields (e.g. "PIN") and attached files, shown only for entries that have them
        self.extra_box = QWidget()
        self.extra = QVBoxLayout(self.extra_box)
        self.extra.setContentsMargins(0, 0, 0, 0)
        self.extra.setSpacing(0)
        # Its folder, changed by choosing another one here (a move: undoable)
        self.folder_combo = ComboBox()
        self.folder_combo.setMinimumWidth(1)
        self.folder_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.folder_combo.currentIndexChanged.connect(self._folder_chosen)
        self._loading_folder = False
        self.folder_row = FieldRow("Folder", self.folder_combo)
        self.rows = [self.user_row, self.pw_row, self.url_row, self.totp_box, self.folder_row]
        for row in self.rows[:-1] + [self.extra_box, self.folder_row]:
            fields.addWidget(row)
        root.addWidget(self.card)

        # Below the fields: the notes, then a divider (drag it; it's remembered), then the activity
        details = root
        notes_box, activity_box = self.notes_box, self.activity_box = QWidget(), QWidget()
        for box in (notes_box, activity_box):
            box.setMinimumHeight(60)
        self.details_splitter = GripSplitter(Qt.Vertical, "details_splitter", [notes_box, activity_box], [420, 150])
        self.details_splitter.setHandleWidth(8)
        details.addSpacing(12)
        details.addWidget(self.details_splitter, 1)

        # The notes, typed straight in here (saved a moment after typing stops)
        root = QVBoxLayout(notes_box)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.notes_label = caption("Notes")
        root.addWidget(self.notes_label)
        root.addSpacing(4)
        self.notes = PlainTextEdit()
        self.notes.setPlaceholderText("No notes")
        self.set_notes_px(14)
        self.notes.setMinimumHeight(70)
        self.notes_timer = QTimer(self, singleShot=True, interval=800, timeout=self.save_notes)
        self.notes.textChanged.connect(lambda: self._loading_notes or self.notes_timer.start())
        self.notes.installEventFilter(self)  # leaving the notes saves them straight away
        self._loading_notes = False
        root.addWidget(self.notes, 1)
        # Notes are hidden like passwords (they often hold PINs, security answers…): dots until shown
        # with the eye, Show passwords, or a click here
        self.notes_mask = PlainTextEdit()
        self.notes_mask.setReadOnly(True)
        self.notes_mask.setPlainText("•" * 12)
        self.notes_mask.setToolTip("Click to show the notes")
        self.notes_mask.setMinimumHeight(70)
        self.notes_mask.viewport().setCursor(Qt.PointingHandCursor)
        self.notes_mask.viewport().installEventFilter(self)
        self.notes_mask.hide()
        self._notes_shown = False  # shown with a click, for this entry
        root.addWidget(self.notes_mask, 1)

        # When it was made and changed, its last few changes, and other entries for the same site (they
        # scroll if there are more than the divider leaves room for)
        root = QVBoxLayout(activity_box)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.activity_label = caption("Activity")
        root.addWidget(self.activity_label)
        root.addSpacing(4)
        self.more = QWidget(objectName="moreDetails")
        self.more.setStyleSheet("QWidget#moreDetails { background: transparent; }")
        self.more_scroll = ScrollArea()
        self.more_scroll.setWidget(self.more)
        self.more_scroll.setWidgetResizable(True)
        self.more_scroll.enableTransparentBackground()
        self.more_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.more_scroll.setFrameShape(QFrame.NoFrame)
        root.addWidget(self.more_scroll, 1)
        root = QVBoxLayout(self.more)  # the rest goes in there
        root.setContentsMargins(0, 0, 14, 0)  # room for the scroll bar
        root.setSpacing(0)
        self.dates = caption("")
        self.dates.setWordWrap(True)
        root.addWidget(self.dates)
        # What Password health found wrong with this password, with a link to change it
        self.advice = QWidget()
        advice = QHBoxLayout(self.advice)
        advice.setContentsMargins(0, 4, 0, 0)
        advice.setSpacing(8)
        self.advice_text = CaptionLabel("")
        self.advice_text.setWordWrap(True)
        advice.addWidget(self.advice_text, 1)
        self.advice_btn = self._link("Change password", lambda: vault().change_password(),
                                     "Edit the entry with a newly generated password")
        advice.addWidget(self.advice_btn, 0, Qt.AlignVCenter)
        root.addWidget(self.advice)
        self.changes = QVBoxLayout()
        self.changes.setSpacing(2)
        root.addLayout(self.changes)
        self.related_label = caption("")
        root.addSpacing(10)
        root.addWidget(self.related_label)
        self.related = QVBoxLayout()  # one per line, so long names don't run into each other
        self.related.setSpacing(2)
        root.addLayout(self.related)
        root.addStretch(1)
        self.more_layout = root

        # Under the list (set_below), a strip: tabs for the notes, the fields and the activity, with
        # History and Edit beside them. The notes, card and activity above move onto the tabs.
        self.strip_bar = QWidget()
        bar = QHBoxLayout(self.strip_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self.tabs = SegmentedWidget()
        for key, text in (("notes", "Notes"), ("details", "Details"), ("activity", "Activity")):
            item = self.tabs.addItem(key, text)
            item.setFixedHeight(22)  # compact: the strip takes room from the list (the UI library's are 29)
            item.setFont(getFont(12))
            item.setStyleSheet("padding-top: 0px; padding-bottom: 2px;")  # (its 10 px would clip the text)
        bar.addWidget(self.tabs, 0, Qt.AlignVCenter)
        bar.addStretch(1)
        self.details_page = QWidget(objectName="detailsPage")
        self.details_page.setStyleSheet("QWidget#detailsPage { background: transparent; }")
        self.details_page_layout = QVBoxLayout(self.details_page)
        self.details_page_layout.setContentsMargins(0, 0, 14, 0)  # room for the scroll bar
        self.details_page_layout.setSpacing(8)
        self.details_page_layout.addStretch(1)
        self.details_scroll = ScrollArea()
        self.details_scroll.setWidget(self.details_page)
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.enableTransparentBackground()
        self.details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.details_scroll.setFrameShape(QFrame.NoFrame)
        self.details_scroll.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self.empty = caption("Pick something from the list to see its notes.")
        self.empty.setAlignment(Qt.AlignCenter)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.details_scroll)
        self.pages.addWidget(self.empty)
        tab = setting("details_tab", "notes")
        self.tabs.setCurrentItem(tab if tab in self.tabs.items else "notes")
        self.tabs.currentItemChanged.connect(self._tab_chosen)
        self.strip_bar.hide()
        self.pages.hide()

        qconfig.themeChanged.connect(lambda: (self.set_entry(self.entry), self.update()))  # (update: the panel below)
        self.set_entry(None)

    # ---- beside the list, or below it

    # Below the list, the strip sits on a panel of its own (a shade darker than the window, like a tray),
    # in line with the list's rows: inset from the panel's edges by these (left, top, right, bottom)
    PANEL_INSET = (14, 4, 6, 6)

    def paintEvent(self, event):
        if not self.below:
            return super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dark = isDarkTheme()
        left, top, right, bottom = self.PANEL_INSET
        r = QRectF(self.rect().adjusted(left, top, -right, -bottom)).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 22))
        p.setBrush(QColor(0, 0, 0, 56 if dark else 12))
        p.drawRoundedRect(r, 8, 8)

    def set_below(self, below):
        """Beside the list: the entry's name, its fields, then the notes and activity (with a divider
        between them). Below it: a short strip with the notes, fields and activity on tabs."""
        if below == self.below:
            return
        self.below = below
        root = self.outer
        while root.count():  # (the widgets stay; only the layout's hold on them goes)
            root.takeAt(0)
        if below:
            left, top, right, bottom = self.PANEL_INSET  # inside the panel, 10 px in from its edges
            root.setContentsMargins(left + 10, top + 8, right + 10, bottom + 10)
            # As compact as the tabs beside them: the strip is 22 px rather than 36, Edit just its pencil
            self.history_btn.setFixedSize(22, 22)
            self.edit_btn.setText("")
            self.edit_btn.setFixedSize(30, 22)
            for button in (self.history_btn, self.edit_btn):
                self.strip_bar.layout().addWidget(button, 0, Qt.AlignVCenter)
            self.details_page_layout.insertWidget(0, self.advice)
            self.details_page_layout.insertWidget(1, self.card)
            self.pages.insertWidget(0, self.notes_box)
            self.pages.insertWidget(2, self.activity_box)
            root.addWidget(self.strip_bar)
            root.addSpacing(2)
            root.addWidget(self.pages, 1)
        else:
            root.setContentsMargins(18, 20, 26, 14)
            self.history_btn.setFixedSize(36, 36)
            self.edit_btn.setText("Edit")
            self.edit_btn.setMinimumSize(0, 0)
            self.edit_btn.setMaximumSize(16777215, 16777215)  # (QWIDGETSIZE_MAX: its own size again)
            for button in (self.history_btn, self.edit_btn):
                self.head.addWidget(button, 0, Qt.AlignVCenter)
            self.more_layout.insertWidget(1, self.advice)
            self.pages.removeWidget(self.notes_box)
            self.pages.removeWidget(self.activity_box)
            self.details_splitter.insertWidget(0, self.notes_box)
            self.details_splitter.insertWidget(1, self.activity_box)
            for box in (self.notes_box, self.activity_box):
                box.show()  # (the tabs left all but one hidden)
            self.details_splitter.set_layout(Qt.Vertical, "details_splitter", [420, 150])
            root.addWidget(self.head_box)
            root.addWidget(self.card)
            root.addSpacing(16)
            root.addWidget(self.details_splitter, 1)
        self.head_box.setVisible(not below)
        self.strip_bar.setVisible(below)
        self.pages.setVisible(below)
        self.set_entry(self.entry)

    tab_key = "details_tab"  # (in an opened card: "card_tab", its own choice, the fields to start with)

    def use_tab_key(self, key, default):
        """Which saved tab to follow: the strip below the list's, or an opened card's."""
        self.tab_key = key
        tab = setting(key, default)
        self.tabs.blockSignals(True)
        self.tabs.setCurrentItem(tab if tab in self.tabs.items else default)
        self.tabs.blockSignals(False)
        self._show_tab()

    def _tab_chosen(self, key):
        settings.setValue(self.tab_key, key)  # the same tab for the next entry, and next time
        self._show_tab()

    def _show_tab(self):
        if not self.below:
            return
        if self.entry is None:
            self.pages.setCurrentWidget(self.empty)
            return
        self.pages.setCurrentWidget({"notes": self.notes_box, "details": self.details_scroll,
                                     "activity": self.activity_box}[self.tabs.currentRouteKey()])


    # ---- the folder, chosen in place

    def _fill_folders(self, e, editable):
        db = self.window().vault.db
        self._loading_folder = True
        self.folder_combo.clear()
        choices = [("Top level (no folder)", None)] + [
            (" › ".join(f["path"]), f["id"]) for f in (db.folders if db else [])
            if not f["in_bin"] or f["id"] == e["folder_id"]]
        for text, folder in choices:
            self.folder_combo.addItem(text, userData=folder)
        ids = [folder for _, folder in choices]
        self.folder_combo.setCurrentIndex(ids.index(e["folder_id"]) if e["folder_id"] in ids else 0)
        self.folder_combo.setEnabled(editable and not e["in_bin"])
        self._loading_folder = False

    def _folder_chosen(self, _index):
        e = self.entry
        if self._loading_folder or e is None:
            return
        folder = self.folder_combo.currentData()
        if folder != e["folder_id"]:
            self.window().saver.submit(Op("move", e["uuid"], folder=folder, title=e["title"]),
                                       f"Move of “{e['title']}”")

    # ---- notes typed in place

    def eventFilter(self, obj, event):
        if obj is self.notes and event.type() == QEvent.FocusOut:
            self.save_notes()
            self._hide_clicked_notes()
        elif (event.type() == QEvent.MouseButtonPress and self._notes_shown and isinstance(obj, QWidget)
              and obj is not self.notes and not self.notes.isAncestorOf(obj)):
            # Shown with a click: a click anywhere else hides them again (not only one that moves the
            # keyboard focus: clicking a label or empty space doesn't)
            self.save_notes()
            self._hide_clicked_notes()
        elif (event.type() == QEvent.MouseButtonRelease and hasattr(self, "notes_mask")
              and obj is self.notes_mask.viewport()):
            self._notes_shown = True
            QApplication.instance().installEventFilter(self)  # watch for clicks elsewhere (see above)
            self._mask_notes()
            self.notes.setFocus()
            return True
        return super().eventFilter(obj, event)

    def _hide_clicked_notes(self):
        if self._notes_shown:
            self._notes_shown = False
            QApplication.instance().removeEventFilter(self)
            self._mask_notes()

    def _mask_notes(self):
        """Dots instead of the notes, unless they're shown (eye, Show passwords or a click) or empty."""
        e = self.entry
        hidden = bool(e and e["notes"] and not (self.revealed or self._notes_shown))
        self.notes.setVisible(e is not None and not hidden)
        self.notes_mask.setVisible(hidden)

    def save_notes(self):
        """Saves notes typed here (as an edit of the entry: undoable, kept in its history)."""
        self.notes_timer.stop()
        e, vault = self.entry, self.window().vault
        if e is None or self.notes.isReadOnly() or not vault._editable():
            return
        text = self.notes.toPlainText()
        if text == e["raw"]["notes"]:
            return
        values = {name: e["raw"][name] for name in store.FIELDS} | {"notes": text}
        self.window().saver.submit(Op("update", e["uuid"], fields={"notes": text}, all_fields=values,
                                      base_mtime=e["base_mtime"], base_version=store.base_version(e), title=e["title"]),
                                   f"Notes of “{e['title']}”")

    # ---- the extra sections

    def _show_advice(self, e, problems):
        shown = [issue for issue in ("weak", "reused", "expired", "old") if issue in (problems or {})]
        self.advice.setVisible(bool(e and e["password"] and shown))
        if not self.advice.isVisible():
            return
        self.advice_text.setText("\n".join(f"{health.ISSUES[issue][0]} · {problems[issue]}" for issue in shown))
        self.advice_btn.setVisible(self.window().vault._editable())
        style = "bad" if {"weak", "expired"} & set(shown) else "warn"  # coloured text, nothing heavier
        self.advice_text.setTextColor(QColor(CHIP_COLORS[style][0][1]), QColor(CHIP_COLORS[style][1][1]))

    @staticmethod
    def _ago(when):
        if when is None:
            return ""
        days = (datetime.now(when.tzinfo) - when).days
        if days < 1:
            return "today"
        if days < 2:
            return "yesterday"
        if days < 60:
            return f"{days} days ago"
        if days < 730:
            return f"{days // 30} months ago"
        return f"{days // 365} years ago"

    def _show_activity(self, e):
        while self.changes.count():
            self.changes.takeAt(0).widget().deleteLater()
        while self.related.count():
            item = self.related.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.activity_label.setVisible(e is not None and not self.below)  # (below the list: its tab says so)
        self.more_scroll.setVisible(e is not None)
        self.related_label.hide()
        if e is None:
            return
        parts = [f"Created {e['created']}" if e["created"] else "", f"modified {e['modified']}" if e["modified"] else ""]
        if e["password"] and e.get("password_changed"):
            parts.append(f"password last changed {self._ago(e['password_changed'])}")
        self.dates.setText(" · ".join(p for p in parts if p))

        # The last few changes, from the entry's history (newest first)
        vault = self.window().vault
        versions = vault.db.history(e["uuid"]) if vault.db else []
        newer, when = e["raw"], None
        names = {"title": "title", "username": "username", "password": "password", "url": "website", "notes": "notes"}
        shown = 0
        for version in versions:
            changed = [label for key, label in names.items() if (newer.get(key) or "") != (version.get(key) or "")]
            stamp = e["modified"] if when is None else when.strftime("%b %d, %Y %H:%M")
            if changed:
                link = self._link(f"{stamp}: {', '.join(changed)} changed", lambda: self.window().vault.show_history(),
                                  "See the earlier versions (History)")
                self.changes.addWidget(link, 0, Qt.AlignLeft)
                shown += 1
            newer, when = version, version["modified"]
            if shown == 3:
                break

        # Other entries for the same site: their name or website contains the site's name, e.g. "yahoo"
        # for Yahoo Mail and Yahoo Finance (8 at most; "… more" searches for the rest)
        key = self._site_word(e)
        live = [x for x in vault.db.entries if x["uuid"] != e["uuid"] and not x["in_bin"]] if vault.db else []
        # Both ways round: "apple" finds "apple2", and "apple2" finds "apple"
        related = [x for x in live if key and (key in x["title"].lower() or key in x["url"].lower()
                                               or (self._site_word(x) or "\0") in key)]
        self.related_label.setVisible(bool(related))
        self.related_label.setText(f"Also for “{key}” ({len(related)}):")
        for other in related[:8]:
            link = self._link(other["title"] + (f" ({other['username']})" if other["username"] else ""),
                              lambda u=other["uuid"]: self.window().show_entry(u))
            self.related.addWidget(link, 0, Qt.AlignLeft)
        if len(related) > 8:
            more = self._link(f"… and {len(related) - 8} more", lambda: self.window().vault.search.setText(key),
                              f"Search for {key}")
            self.related.addWidget(more, 0, Qt.AlignLeft)

    @staticmethod
    def _site_word(e):
        """The site's name in lower case: from its website ("yahoo" for mail.yahoo.co.uk), else the
        first word of the entry's name. "" if too short to be useful."""
        host = favicon.site_host(e["url"]) or ""
        labels = [p for p in host.lower().split(".") if p and p != "www"]
        if len(labels) >= 2:
            labels = labels[:-1]  # the ending: .com, .uk
            if len(labels) >= 2 and labels[-1] in ("co", "com", "org", "net", "gov", "ac", "ltd", "me"):
                labels = labels[:-1]  # .co.uk and the like
            word = labels[-1]
        else:
            word = (re.findall(r"[a-z0-9]+", e["title"].lower()) or [""])[0]
        return word if len(word) >= 3 else ""

    def _small(self, label):
        font = label.font()
        font.setPixelSize(max(9, round(12 * self.text_scale)))
        label.setFont(font)

    def _link(self, text, on_click, tip=""):
        """A small clickable line of text in the accent colour, one line high (the UI library's link
        buttons are as tall as buttons, and clipped their text when squeezed)."""
        link = QLabel()
        link.setTextFormat(Qt.RichText)
        escaped = text.replace("&", "&amp;").replace("<", "&lt;")
        link.setText(f'<a href="#" style="color:{QColor(themeColor()).name()}; text-decoration:none">{escaped}</a>')
        link.setCursor(Qt.PointingHandCursor)
        link.setToolTip(tip)
        link.linkActivated.connect(lambda _href: on_click())
        self._small(link)
        return link

    text_scale = 1.0  # Settings → List text size (1.0 = 100%)

    def set_text_scale(self, k):
        """The fields follow the list text size too: their labels, values, the 2FA code and the label
        by the password (the notes: set_notes_px)."""
        self.text_scale = k
        self._scale_fields()
        self.set_revealed(self.revealed)  # the password's font
        self.update_chip()

    def _scale_fields(self):
        k = self.text_scale
        for row in self.findChildren(FieldRow):
            for label, px in ((row.label, 12), (row.value, 14)):
                if isinstance(label, QLabel) and label is not self.pw_value:
                    font = QFont(label.font())
                    font.setPixelSize(max(9, round(px * k)))
                    label.setFont(font)
        qss = f"StrongBodyLabel {{ {mono_font_qss(round(20 * k))} letter-spacing: 2px; }}"
        setCustomStyleSheet(self.totp_code, qss, qss)
        font = QFont(self.notes_label.font())
        font.setPixelSize(max(9, round(12 * k)))
        self.notes_label.setFont(font)

    def set_notes_px(self, px):
        """The notes' text size (in the usual box, like the other fields you can type in)."""
        qss = f"QPlainTextEdit {{ font-size: {px}px; }}"
        setCustomStyleSheet(self.notes, qss, qss)

    def _show_extra(self, e):
        while self.extra.count():
            self.extra.takeAt(0).widget().deleteLater()
        fields, files = (e["fields"], e["attachments"]) if e else ([], [])
        self.extra_box.setVisible(bool(fields or files))
        for name, value, hidden in fields:
            shown = value.splitlines()[0] + " …" if "\n" in value else value
            label = BodyLabel("•" * 8 if hidden and value else shown)
            row = FieldRow(name, label)
            if not hidden:
                label.setToolTip(value)
            if hidden and value:
                reveal = row.add_button(TransparentToggleToolButton(FIF.VIEW))
                reveal.setToolTip("Show")
                reveal.toggled.connect(lambda on, lbl=label, v=shown: lbl.setText(v if on else "•" * 8))
            if value:
                row.add_button(copy_button(f"Copy {name}", lambda n=name, v=value: self.window().copy_secret(v, n)))
            self.extra.addWidget(row)
        if files:
            box = QWidget()
            line = QHBoxLayout(box)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(4)
            for name, size in files:
                button = TransparentPushButton(AppIcon("attach"), f"{name}  ({file_size(size)})")
                button.setToolTip(f"Save {name}…")
                button.clicked.connect(lambda _=False, n=name: self.save_attachment(n))
                line.addWidget(button)
            line.addStretch(1)
            self.extra.addWidget(FieldRow("Attachments", box))
        self._scale_fields()  # the new rows in the list text size

    def save_attachment(self, name):
        """Saves an attached file where the user chooses (it's only ever written decrypted there)."""
        db = self.window().vault.db
        data = db.attachment(self.entry["uuid"], name) if db and self.entry else None
        if data is None:
            return
        path = ask_path(self, "Save attachment", str(Path.home() / "Downloads" / name), save=True)
        if not path:
            return
        try:
            Path(path).write_bytes(data)
        except OSError as exc:
            InfoBar.error("Couldn't save", str(exc), orient=Qt.Horizontal, isClosable=True,
                          position=InfoBarPosition.TOP_RIGHT, duration=5000, parent=self.window())
            return
        InfoBar.success("Saved", Path(path).name, orient=Qt.Horizontal, isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT, duration=2000, parent=self.window())

    def set_entry(self, e):
        same = e is not None and self.entry is not None and e["uuid"] == self.entry["uuid"]
        if not same and self.notes_timer.isActive():
            self.save_notes()  # notes typed for the previous entry
        if not same:  # another entry: hidden again, unless Show passwords is on (a reload keeps it) or
            # it's shown in the list's password column
            self.revealed = self.window().vault.model.is_revealed(e) if e else False
            if self._notes_shown:
                self._notes_shown = False
                QApplication.instance().removeEventFilter(self)
        self.entry = e
        self._show_extra(e)
        self.totp_box.setVisible(bool(e and e["totp"]))
        if e and e["totp"] and not self.window().isMinimized():
            self._tick()
            self.totp_timer.start()
        else:
            self.totp_timer.stop()
        for part in (self.icon, self.fav_btn, self.history_btn, self.edit_btn, self.card, self.notes):
            part.setVisible(e is not None)
        for part in (self.notes_label, self.details_splitter):  # (below the list: the tabs instead)
            part.setVisible(e is not None and not self.below)
        self.tabs.setVisible(e is not None)
        self._show_activity(e)
        self._show_tab()
        if e is None:
            self.title.setText("No entry selected")
            self.path.setText("")
            self.modified.setText("")
            self._loading_notes = True
            self.notes.clear()
            self._loading_notes = False
            self.advice.hide()
            self.notes_mask.hide()
            return
        self.title.setText(e["title"])
        vault = self.window().vault
        ratio = self.devicePixelRatioF()
        picture = QPixmap(round(56 * ratio), round(56 * ratio))
        picture.fill(Qt.transparent)
        picture.setDevicePixelRatio(ratio)
        painter = QPainter(picture)
        draw_entry_tile(painter, QRect(0, 0, 56, 56), e, vault.model.icons)
        painter.end()
        self.icon.setPixmap(picture)
        self.path.setText(" › ".join(e["path"]))
        self.path.setVisible(bool(e["path"]))  # nothing for entries at the top level
        status = f"Modified {e['modified']}" if e["modified"] else ""
        if e["expired"]:
            status = "Expired  ·  " + status
        self.modified.setText(f"  ·  {status}" if status and self.path.text() else status)
        self.fav_btn.setIcon(star_icon(e["favourite"]))
        self.fav_btn.setToolTip("Remove from Favourites" if e["favourite"] else "Add to Favourites")
        editable = vault._editable()
        self.fav_btn.setEnabled(editable)
        self.edit_btn.setVisible(editable)

        self.user_row.value.setText(e["username"])
        self.user_row.setVisible(bool(e["username"]))
        self.pw_row.setVisible(bool(e["password"]))
        self.set_revealed(self.revealed)
        self.update_chip()
        self.url_row.setVisible(bool(e["url"]))
        url = self.url_value.fontMetrics().elidedText(e["url"], Qt.ElideMiddle, 520)
        self.url_value.setText(f'<a href="open" style="color:{QColor(themeColor()).name()}; text-decoration:none">'
                               f'{url.replace("&", "&amp;").replace("<", "&lt;")}</a>')
        self._fill_folders(e, editable)
        shown = [row for row in self.rows if row.isVisibleTo(self.card)]
        for row in self.rows:
            row.first = bool(shown) and row is shown[0]
        self.card.setVisible(bool(shown) or self.extra_box.isVisibleTo(self.card))
        # The notes, editable here; left alone while being typed in (the list reloads after each save)
        self.notes.setReadOnly(not editable)
        self.notes.setPlaceholderText("Add notes…" if editable else "No notes")
        if not (same and self.notes.hasFocus()):
            self._loading_notes = True
            self.notes.setPlainText(e["raw"]["notes"] if editable else e["notes"])
            self._loading_notes = False
        self._mask_notes()

    def set_revealed(self, on):
        """Shows or hides the password (each entry starts hidden)."""
        self.revealed = on
        e = self.entry
        if e is None:
            return
        if on and e["password"]:
            self.pw_value.setText(password_html(e["password"], setting("color_passwords", True)))
        else:
            self.pw_value.setText(f'<span style="color:{"#ffffff" if isDarkTheme() else "#000000"}">{"•" * 12}</span>')
        mono = QFont(MONO_FAMILY)
        mono.setStyleHint(QFont.TypeWriter)
        mono.setPixelSize(round(15 * self.text_scale))
        self.pw_value.setFont(mono)
        self.eye.setIcon(FIF.HIDE if on else FIF.VIEW)
        self.eye.setToolTip("Hide password and notes" if on else "Show password and notes")
        self._mask_notes()

    def update_chip(self):
        """The password's health problem (weak, reused, …), or "Strong", once the check has run."""
        e = self.entry
        problems = self.window().health.problems(e["uuid"]) if e else None
        self._show_advice(e, problems)
        if not e or not e["password"] or problems is None:
            self.chip.hide()
            return
        text, style = next(((t, s) for issue, t, s in STRENGTH_CHIPS if issue in problems), ("Strong", "good"))
        if text == "Strong" and not self.window().health.full:
            style = None  # strength not measured yet (Password health not opened): no label
        if not style:
            self.chip.hide()
            return
        background, color = CHIP_COLORS[style][isDarkTheme()]
        self.chip.setText(text)
        self.chip.setStyleSheet(f"QLabel {{ background: {background}; color: {color}; border-radius: 10px;"
                                f" padding: 2px 9px; font-size: {round(12 * self.text_scale)}px; }}")
        self.chip.setToolTip("\n".join(problems.values()) if problems else "No problems found in Password health")
        self.chip.show()

    def pause(self, paused):
        """Minimised: stop the 2FA countdown (its ring animates every second); restart it on restore."""
        if paused:
            self.totp_timer.stop()
        elif self.entry and self.entry["totp"]:
            self._tick()
            self.totp_timer.start()

    def _tick(self):
        if not self.entry or not self.entry["totp"]:
            return
        value, left = totp.code(self.entry["totp"])
        half = len(value) // 2
        self.totp_code.setText(f"{value[:half]} {value[half:]}")
        period = self.entry["totp"]["period"]
        self.totp_ring.setRange(0, period)
        self.totp_ring.setValue(left)
        self.totp_left.setText(f"{left}s")


class VaultView(QWidget):
    """The entry list (cards) with the selected entry's details beside it. The folders it shows
    (self.tree) and the New entry button live in the window's sidebar; the search box in the title bar."""

    listTextChanged = Signal(int)  # the list text size (%) changed, e.g. with Ctrl+wheel

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("view-vault")
        self.db = None
        self.folder = None
        self.below = False  # the details below the list rather than beside it (set_details_below)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Entries chosen with "Show in toolbar", above the list and details
        self.chips = EntryChips()
        self.chips.picked.connect(lambda uuid: self.cards.reveal(uuid) if self.showing_cards()
                                  else self.window().show_entry(uuid, own_folder=True))
        self.chips.removed.connect(lambda uuid: self.set_in_toolbar(uuid, False))
        self.chips.copy.connect(self._copy_from_chip)
        root.addWidget(self.chips)

        # Folders (shown in the sidebar)
        self.tree = FolderTree()
        self.folder_delegate = FolderRowDelegate(self.tree)  # row height follows Settings → Row density
        self.tree.setItemDelegate(self.folder_delegate)
        self.tree.entriesDropped.connect(self._on_entries_dropped)
        self.tree.folderDropped.connect(self._on_folder_dropped)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._folder_menu)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(10)  # compact: each level is still clearly offset
        self.tree.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self.tree.currentItemChanged.connect(self._on_folder)
        self.tree.itemClicked.connect(lambda *_: self._show_page())  # e.g. from Settings: back to the list
        self.tree.itemClicked.connect(self._on_folder_clicked)
        for signal in (self.tree.itemExpanded, self.tree.itemCollapsed):  # what's visible changed: fit again
            signal.connect(lambda _item: QTimer.singleShot(0, self._fit_sidebar))
        self.new_btn = SideButton(FIF.ADD, "New entry", checkable=False)  # in the sidebar, by Password health
        self.new_btn.setToolTip(shortcut_text("New entry (Ctrl+N)"))
        self.new_btn.clicked.connect(self.new_entry)

        # The search box (shown in the title bar). Ctrl+F or Ctrl+K: see MainWindow.
        self.search = SearchBox()
        self.search.setPlaceholderText("Search all entries")
        self.search.setToolTip(shortcut_text("Search (Ctrl+F)"))
        # Wait for a short pause in typing before filtering.
        self.search_timer = QTimer(self, singleShot=True, interval=120, timeout=self.refresh)
        self.search.textChanged.connect(self.search_timer.start)
        # Down or Enter moves on to the results (then Ctrl+C copies); with the box empty, Up and Down
        # move through the recently used entries under it instead, and Enter shows the one highlighted.
        local_shortcut("Down", self.search, lambda: self.recent.step(1) if self.recent.isVisible() else self.focus_results())
        local_shortcut("Up", self.search, lambda: self.recent.isVisible() and self.recent.step(-1))
        for keys in ("Return", "Enter"):
            local_shortcut(keys, self.search, lambda: self._pick_recent(self.recent.current_uuid())
                           if self.recent.isVisible() and self.recent.current_uuid() else self.focus_results())
        self.recent = RecentList(self, self.search)  # (moved onto the window when first shown: see _show_recent)
        self.recent.picked.connect(self._pick_recent)
        self.recent.cleared.connect(self._clear_recent)
        self.search.textChanged.connect(lambda text: text and self.recent.hide())  # typing hides it
        self.search.installEventFilter(self)

        # The list's heading: the folder name with sort and check buttons, and under it
        # "302 entries · All changes saved"
        right = QVBoxLayout()
        right.setContentsMargins(14, 14, 4, 4)
        self.list_layout = right
        right.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(8, 0, 0, 0)
        head.setSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.list_title = SubtitleLabel("")
        self.list_title.setMinimumWidth(40)  # cut off rather than push the buttons over each other
        titles.addWidget(self.list_title)
        status = QHBoxLayout()
        status.setSpacing(8)
        self.count = caption("")
        self.save_status = caption("")
        for label in (self.count, self.save_status):
            label.setMinimumWidth(1)
            status.addWidget(label)
        status.addStretch(1)
        titles.addLayout(status)
        head.addLayout(titles, 1)
        self.sort_btn = TransparentToolButton(icon("SCROLL", "UP"))
        self.sort_btn.setToolTip("Sort")
        self.sort_btn.clicked.connect(self._sort_menu)
        head.addWidget(self.sort_btn, 0, Qt.AlignVCenter)
        # The details beside the list or below it (remembered); its icon shows the other layout
        # List or cards (a trial): remembered for each database
        self.cards_btn = TransparentToolButton(FIF.TILES)
        self.cards_btn.setToolTip("Show as cards (trial)")
        self.cards_btn.clicked.connect(lambda: self.set_cards(not self.showing_cards()))
        head.addWidget(self.cards_btn, 0, Qt.AlignVCenter)
        self.layout_btn = TransparentToolButton(AppIcon("layout_below"))
        self.layout_btn.clicked.connect(lambda: self.set_details_below(not self.below))
        head.addWidget(self.layout_btn, 0, Qt.AlignVCenter)
        right.addLayout(head)
        # Show passwords and Check for changes (shown in the title bar)
        self.reveal = TransparentToggleToolButton(FIF.VIEW)
        self.reveal.setToolTip("Show passwords")
        self.reveal.toggled.connect(self._on_reveal)
        self.check_btn = TransparentToolButton(FIF.SYNC)
        self.check_btn.setToolTip("Check for changes made on other devices or apps (F5)")
        self.check_btn.clicked.connect(self.check_for_changes)

        self.model = EntryModel(self)
        self.table = TableView()
        self.table.setModel(self.model)
        self.table.setDragDropMode(QAbstractItemView.DragOnly)
        self.table.setDefaultDropAction(Qt.CopyAction)
        self.delegate = EntryDelegate(self.table, self.model)
        self.table.setItemDelegate(self.delegate)
        self.table.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self.table.setBorderVisible(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        # Deferred (once per batch of changes, and never while the window is being torn down)
        self.gutter_timer = QTimer(self, singleShot=True, interval=0, timeout=self._scroll_gutters)
        for bar in (self.table.verticalScrollBar(), self.table.horizontalScrollBar()):
            bar.rangeChanged.connect(lambda *_: self.gutter_timer.start())
        self.set_density(setting("row_density", "Comfortable"))
        # One card per entry: beside the details, only the first column shows (the card draws the rest),
        # across the list; above them, the columns too (see set_details_below), and their headings sort.
        header = self.table.horizontalHeader()
        header.hide()
        for col in range(1, len(EntryModel.COLUMNS)):
            header.setSectionHidden(col, True)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(EntryModel.TITLE, QHeaderView.Stretch)
        header.setSectionResizeMode(EntryModel.ACTIONS, QHeaderView.Fixed)
        header.setMinimumSectionSize(40)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setHighlightSections(False)
        widths = str(setting("list_column_widths", "")).split(",")  # dragged wider or narrower: remembered
        self._column_widths = {col: int(widths[col]) if col < len(widths) and widths[col].isdigit() else width
                               for col, width in self.COLUMN_WIDTHS.items()}
        for col, width in self._column_widths.items():
            header.resizeSection(col, width)
        header.sectionResized.connect(self._column_resized)
        # Clicking a heading sorts by it (again: the other way round); the Sort menu does the same.
        # Sorted here rather than by the table, so the Password and buttons columns can't be sorted.
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._heading_clicked)
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self._columns_menu)
        column, order = self._saved_sort()
        self.table.sortByColumn(column, order)
        self.table.selectionModel().currentRowChanged.connect(self._on_row)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self._dbl = CellDoubleClick(self.table, self._on_double_click)
        self.tip_timer = QTimer(self, singleShot=True, interval=0, timeout=self._show_button_tip)  # straight away
        entry_keys = (("Ctrl+C", self.copy_password), ("Ctrl+B", self.copy_username),
                      ("Ctrl+U", self.open_url), ("Return", self.edit_entry), ("Enter", self.edit_entry),
                      ("Ctrl+E", self.edit_entry), ("Delete", self.delete_entry),
                      ("Ctrl+T", self.copy_totp), ("Ctrl+D", self.duplicate_entry),
                      ("Ctrl+H", self.show_history),
                      # Single keys, like the card's buttons (U, P and T no longer jump to entries
                      # starting with those letters; the other letters still do)
                      ("U", lambda: self._key_copy("username")), ("P", lambda: self._key_copy("password")),
                      ("T", lambda: self._key_copy("totp")))
        for keys, handler in entry_keys:
            local_shortcut(keys, self.table, handler)
        self.table.setMinimumHeight(120)
        # The same entries as cards (the List / Cards switch; remembered for each database). Enter there
        # copies the password, as a double-click does (CardView.keyPressEvent).
        self.cards = CardView(self)
        for keys, handler in entry_keys:
            if keys not in ("Return", "Enter"):
                local_shortcut(keys, self.cards, handler)
        self.entry_views = QStackedWidget()
        self.entry_views.addWidget(self.table)
        self.entry_views.addWidget(self.cards)
        qconfig.themeChanged.connect(self.cards.viewport().update)

        self.notes = NotesPanel()

        # List text size: Ctrl + mouse wheel, Ctrl+= / Ctrl+- and Ctrl+0 (normal) over the folders,
        # entries and notes, or Settings → List text size. Changes straight away.
        self._wheel_zoom = 0
        for area in (self.table.viewport(), self.tree.viewport(), self.notes.notes.viewport(), self.cards.viewport()):
            area.installEventFilter(self)
        for keys, step in (("Ctrl+=", 1), ("Ctrl++", 1), ("Ctrl+-", -1)):
            local_shortcut(keys, self, lambda step=step: self.zoom_list_text(step))
        local_shortcut("Ctrl+0", self, lambda: self.set_list_text_size(100))

        right.addWidget(self.entry_views, 1)
        list_box = QWidget()
        list_box.setLayout(right)
        list_box.setMinimumWidth(260)
        # The list and the details (or the entry being edited) side by side, or the details below the
        # list (set_details_below); drag the divider to give the list more room
        self.details = QStackedWidget()
        self.details.addWidget(self.notes)
        self.editor = None  # EntryEditPane while an entry is being edited or added
        self._popup = None  # EntryEditor (a pop-up) instead, with the details below the list
        self._editor_anchor = None  # the entry selected when it opened (staying on it keeps it open)
        self.splitter = GripSplitter(Qt.Horizontal, "list_splitter", [list_box, self.details], [380, 900])
        self.splitter.setHandleWidth(6)  # thin: it takes room from the list and details
        root.addWidget(self.splitter)
        self.set_details_below(setting("details_layout", "right") == "below", save=False)
        # The UI library pads each folder row by 20 px on the left; 12 still clears the expand arrows.
        row_qss = "QTreeView::item { padding-left: 12px; }"
        setCustomStyleSheet(self.tree, row_qss, row_qss)
        qconfig.themeChanged.connect(self._set_tree_icons)

        # Normal text sizes of the folder tree and notes (set by the UI library's styles), then the
        # saved list text size.
        self.notes.notes.ensurePolished()
        self._notes_base_px = self.notes.notes.fontInfo().pixelSize() or 14
        self._list_text = list_text_size()
        self.set_list_text_size(self._list_text)

    # ---- loading

    def load(self, db, keep_state=False, select_uuid=None):
        """Shows `db`. With keep_state, stays on the same folder, search and selected entry
        (used after edits and reloads)."""
        folder, query = self.folder, self.search.text()
        current = self.current_entry()
        select_uuid = select_uuid or (current["uuid"] if current and keep_state else None)
        self.db = db
        self.model.icons = EntryIcons(db)
        if not keep_state:  # opening the database (at launch, after unlocking): Settings → Show passwords when unlocked
            self.reveal.setChecked(setting("show_passwords_on_open", False))
        self.folder = None
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.new_btn.setVisible(db.writable)
        self.model.draggable = db.writable
        self.table.setDragEnabled(db.writable)
        self.tree.setDragEnabled(db.writable)
        self.tree.setAcceptDrops(db.writable)
        self.tree.bin_id = db.bin_id
        self.tree.blockSignals(True)
        self.tree._hover = None
        self.tree.clear()
        # All entries and Favourites, then the "Folders" heading and the top-level folders under it
        # (the database's root folder is "All entries").
        root_item = QTreeWidgetItem([f"All entries  ({sum(not e['in_bin'] for e in db.entries)})"])
        root_item.setData(0, Qt.UserRole, None)
        root_item.setFlags(root_item.flags() & ~Qt.ItemIsDragEnabled)
        self.tree.addTopLevelItem(root_item)
        favourites = QTreeWidgetItem([f"Favourites  ({sum(in_folder(e, FAVOURITES) for e in db.entries)})"])
        favourites.setData(0, Qt.UserRole, FAVOURITES)
        favourites.setFlags(favourites.flags() & ~Qt.ItemIsDragEnabled)
        favourites.setToolTip(0, "Star an entry to keep it here (drop entries here to star them)")
        self.tree.addTopLevelItem(favourites)
        notes = QTreeWidgetItem([f"Notes  ({sum(in_folder(e, NOTES) for e in db.entries)})"])
        notes.setData(0, Qt.UserRole, NOTES)
        notes.setFlags(notes.flags() & ~Qt.ItemIsDragEnabled)
        notes.setToolTip(0, "Secure notes: text kept in the vault, with no login (New note adds one)")
        self.tree.addTopLevelItem(notes)
        if db.folders:
            heading = QTreeWidgetItem([""])
            heading.setData(0, Qt.UserRole, FOLDERS_HEADING)
            heading.setData(0, Qt.UserRole + 4, db.writable)
            heading.setFlags(Qt.NoItemFlags)  # not selectable; its + is handled in eventFilter
            heading.setToolTip(0, "New folder" if db.writable else "")
            self.tree.addTopLevelItem(heading)
        items = {None: root_item, FAVOURITES: favourites, NOTES: notes}
        for f in folders_in_order(db.folders, db.bin_id):  # (A to Z)
            n = sum(in_folder(e, f["id"]) for e in db.entries)
            item = QTreeWidgetItem([f"{f['name']}  ({n})"])
            item.setData(0, Qt.UserRole, f["id"])
            item.setData(0, Qt.UserRole + 1, f["in_bin"])
            item.setData(0, Qt.UserRole + 2, f.get("icon"))
            if f["id"] == db.bin_id or f["in_bin"]:
                item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            if f["parent"] is None:
                self.tree.addTopLevelItem(item)
            else:
                items[f["parent"]].addChild(item)
            items[f["id"]] = item
        self.tree.expandAll()
        self._set_tree_icons()
        if not keep_state:  # opening the database: go back to the folder used last time,
            folder = self._remembered_folder(db)  # unless it has since been moved to the Recycle Bin
            select_uuid = select_uuid or setting(self._db_key("last_entry", db), "") or None  # and entry
            self.set_cards(setting(self._db_key("entry_view", db), "list") == "cards", save=False)
            self.cards.set_usage(self._use_counts())  # (then kept up to date by mark_used)
            if folder in items and folder != db.bin_id and items[folder].data(0, Qt.UserRole + 1):
                folder = None
        if folder in items:
            self.folder = folder
            self.tree.setCurrentItem(items[folder])
            self.tree.scrollToItem(items[folder])
        else:
            self.tree.setCurrentItem(root_item)
        self.tree.blockSignals(False)
        if keep_state and query:
            self.search.blockSignals(True)
            self.search.setText(query)
            self.search.blockSignals(False)
        self.refresh(select_uuid=select_uuid)

    def clear(self):
        """Forget everything that came from the database (used when locking)."""
        if self.editor is not None:  # locked mid-edit: the form goes (unsaved changes with it)
            self._close_editor(self.editor)
        if self._popup is not None:  # likewise the pop-up one (details below the list)
            self._popup.reject()
        self.db = None
        self.tree.blockSignals(True)
        self.tree.clear()
        self.tree.blockSignals(False)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.reveal.setChecked(False)  # passwords hidden again after unlocking
        self.model.revealed.clear()
        self.model.set_entries([])
        self.model.icons = None
        self.recent.hide()
        self.chips.set_entries([], None)
        self.delegate.pinned = frozenset()
        self.list_title.setText("")
        self.count.setText("")
        self.save_status.setText("")
        self.notes.set_entry(None)

    # ---- the details beside the list, or below it (with columns in the list)

    # The columns' starting widths (the name takes the rest)
    COLUMN_WIDTHS = {EntryModel.USERNAME: 180, EntryModel.PASSWORD: 130, EntryModel.WEBSITE: 170,
                     EntryModel.FOLDER: 150, EntryModel.MODIFIED: 100, EntryModel.CREATED: 100}
    # When the list is too narrow for them all, they give way from the end of this list
    COLUMN_PRIORITY = [EntryModel.USERNAME, EntryModel.PASSWORD, EntryModel.WEBSITE, EntryModel.MODIFIED,
                       EntryModel.CREATED, EntryModel.FOLDER]
    NAME_MIN_WIDTH = 220  # the name column keeps at least this much

    def set_details_below(self, below, save=True):
        """The details beside the list, or below it (the list then shows columns: username, password,
        website…). Remembered. False if an entry being edited couldn't be saved: the layout stays."""
        if below != self.below and not self.leave_editor():
            return False
        if below != self.below:  # the panels as they are now (dragged, or changed with the window), for coming back
            self.splitter.save_position()
            if not self.below:
                self.notes.details_splitter.save_position()
        self.below = below
        if save:
            settings.setValue("details_layout", "below" if below else "right")
        # Below, a gap between the list's last row and the divider (the details' panel keeps one after it)
        self.list_layout.setContentsMargins(14, 14, 4, 6 if below else 4)
        self._set_splitter()
        self.notes.set_below(below or self.showing_cards())
        self.delegate.columns = below
        header = self.table.horizontalHeader()
        header.setVisible(below)
        header.resizeSection(EntryModel.ACTIONS, self.delegate.actions_width())
        self._fit_columns()
        self.layout_btn.setIcon(AppIcon("layout_right" if below else "layout_below"))
        self.layout_btn.setToolTip("Show the details beside the list" if below else "Show the details below the list")
        self.table.viewport().update()
        return True

    def _chosen_columns(self):
        """The columns ticked in the headings' right-click menu (all of them to start with)."""
        saved = setting("list_columns", "all")
        if saved == "all":
            return set(self.COLUMN_WIDTHS)
        return {int(c) for c in str(saved).split(",") if c.isdigit()} & set(self.COLUMN_WIDTHS)

    def _fit_columns(self):
        """Shows the chosen columns that fit beside the name (the rest give way in COLUMN_PRIORITY's
        order); the folder only where the list mixes folders: All entries, Favourites, Notes, searches."""
        header = self.table.horizontalHeader()
        shown = set()
        if self.below:
            chosen = self._chosen_columns()
            mixed = bool(self.search.text().strip()) or self.folder in (None, *VIEWS)
            room = self.table.viewport().width() - self.NAME_MIN_WIDTH - self.delegate.actions_width()
            for col in self.COLUMN_PRIORITY:
                if col not in chosen or (col == EntryModel.FOLDER and not mixed):
                    continue
                room -= self._column_widths[col]
                if room < 0:
                    break
                shown.add(col)
            shown.add(EntryModel.ACTIONS)
        for col in range(1, len(EntryModel.COLUMNS)):
            if header.isSectionHidden(col) == (col in shown):
                header.setSectionHidden(col, col not in shown)

    def _column_resized(self, col, _old, new):
        if col in self._column_widths and new > 0 and new != self._column_widths[col]:  # (0: hidden)
            self._column_widths[col] = new
            settings.setValue("list_column_widths",
                              ",".join(str(self._column_widths.get(c, 0)) for c in range(len(EntryModel.COLUMNS))))

    def _columns_menu(self, pos):
        """Right-click a heading: which columns to show."""
        menu = CheckableMenu(parent=self)
        chosen = self._chosen_columns()
        for col in sorted(self.COLUMN_WIDTHS):
            action = Action(EntryModel.COLUMNS[col], checkable=True)
            action.setChecked(col in chosen)
            action.triggered.connect(lambda on, c=col: self._choose_column(c, on))
            menu.addAction(action)
        header = self.table.horizontalHeader()
        menu.exec(header.mapToGlobal(pos), ani=False)

    def _choose_column(self, col, on):
        chosen = self._chosen_columns()
        chosen = chosen | {col} if on else chosen - {col}
        settings.setValue("list_columns", ",".join(str(c) for c in sorted(chosen)))
        self._fit_columns()

    def _heading_clicked(self, col):
        """Sorts by that column (clicked again: the other way round). Dates start newest first."""
        if col not in dict(self.SORTS).values():  # the password and the buttons: not sortable
            self.table.horizontalHeader().setSortIndicator(self.model.sort_column, self.model.sort_order)
            return
        if col == self.model.sort_column:
            order = Qt.DescendingOrder if self.model.sort_order == Qt.AscendingOrder else Qt.AscendingOrder
        else:
            order = Qt.DescendingOrder if col in (EntryModel.MODIFIED, EntryModel.CREATED) else Qt.AscendingOrder
        self.sort_by(col, order)

    def _set_tree_icons(self):
        """Icons are rendered for the current theme, so redo them when it changes."""
        it = QTreeWidgetItemIterator(self.tree)
        while it.value():
            item = it.value()
            if getattr(self, "_tree_font", None) is not None:
                item.setData(0, Qt.FontRole, self._tree_font)  # Settings → List text size
            kind = item.data(0, Qt.UserRole)
            own = None  # the folder's own icon from the database (as KeePass shows it), if it has one
            if (kind not in (None, *VIEWS, FOLDERS_HEADING) and not item.data(0, Qt.UserRole + 1)
                    and self.model.icons and item.data(0, Qt.UserRole + 2)):
                own = self.model.icons.folder(item.data(0, Qt.UserRole + 2))
            if kind == FOLDERS_HEADING:
                pass
            elif own:
                item.setIcon(0, own)
            elif kind is None:
                item.setIcon(0, icon("LIBRARY", "FOLDER").icon())
            elif kind == FAVOURITES:
                item.setIcon(0, star_icon(True))
            elif kind == NOTES:
                item.setIcon(0, icon("QUICK_NOTE", "DOCUMENT").icon())
            elif item.data(0, Qt.UserRole + 1):
                item.setIcon(0, FIF.DELETE.icon())
            else:
                item.setIcon(0, FIF.FOLDER.icon())
            it += 1
        self.tree.doItemsLayout()  # the tree caches row heights: recalculate them for the new size
        QTimer.singleShot(0, self._fit_sidebar)

    def _fit_sidebar(self):
        sidebar = getattr(self.window(), "sidebar", None)
        if sidebar is not None:
            sidebar.fit()

    def _show_page(self):
        """Shows the list (after a folder is clicked while Password health or Settings shows)."""
        window = self.window()
        if hasattr(window, "switchTo") and window.stackedWidget.currentWidget() is not self:
            window.switchTo(self)

    @staticmethod
    def _db_key(name, db):
        # One setting per database file (keys can't contain the path itself).
        return f"{name}/" + hashlib.sha1(os.path.normcase(os.path.abspath(db.path)).encode()).hexdigest()[:16]

    @classmethod
    def _folder_key(cls, db):
        return cls._db_key("last_folder", db)

    def _remembered_folder(self, db):
        return setting(self._folder_key(db), "") or None

    # Only entry ids are saved (in Settings, which isn't encrypted): never titles or anything typed
    def _saved_uuids(self, name):
        if self.db is None:
            return []
        return [u for u in str(setting(self._db_key(name, self.db), "")).split(",") if u]

    def _save_uuids(self, name, uuids):
        if self.db is not None:
            settings.setValue(self._db_key(name, self.db), ",".join(uuids))

    def _entries_for(self, uuids):
        by_uuid = {e["uuid"]: e for e in self.db.entries if not e["in_bin"]} if self.db else {}
        return [by_uuid[u] for u in uuids if u in by_uuid]

    # ---- recently used entries (under the empty search box)

    RECENT_MAX = 10

    def mark_used(self, e=None):
        """Copying from an entry or opening its website puts it first among the recently used, and
        counts towards its card's size (see _use_counts)."""
        e = e or self.current_entry()
        if e is None or self.db is None:
            return
        uuids = [e["uuid"]] + [u for u in self._saved_uuids("recent_entries") if u != e["uuid"]]
        self._save_uuids("recent_entries", uuids[:self.RECENT_MAX])
        counts = self._use_counts()
        counts[e["uuid"]] = counts.get(e["uuid"], 0) + 1
        settings.setValue(self._db_key("use_counts", self.db), ",".join(f"{u}:{n}" for u, n in counts.items()))
        self.cards.set_usage(counts, glide=True)  # (a card used enough grows now, not next time)

    def _use_counts(self):
        """{uuid: times used} on this computer (ids only, like the recent entries). Halved every month,
        so what you use now counts for more than what you used last year."""
        if self.db is None:
            return {}
        counts = {}
        for item in str(setting(self._db_key("use_counts", self.db), "")).split(","):
            u, _, n = item.partition(":")
            if u and n.isdigit():
                counts[u] = int(n)
        month = datetime.now().strftime("%Y-%m")
        since = setting(self._db_key("use_counts_month", self.db), "")
        if since != month:
            if since:
                counts = {u: n // 2 for u, n in counts.items() if n // 2}
            settings.setValue(self._db_key("use_counts_month", self.db), month)
            settings.setValue(self._db_key("use_counts", self.db), ",".join(f"{u}:{n}" for u, n in counts.items()))
        return counts

    def _set_splitter(self):
        """Each layout keeps its own divider position (the cards have no divider: the details open in
        a card)."""
        if self.showing_cards():
            return
        if self.below:
            self.splitter.set_layout(Qt.Vertical, "list_splitter_below", [520, 260])
        else:
            self.splitter.set_layout(Qt.Horizontal, "list_splitter", [380, 900])

    def showing_cards(self):
        return self.entry_views.currentWidget() is self.cards

    def set_cards(self, on, save=True):
        """Shows the entries as cards or as the list (remembered for each database)."""
        had_focus = self.table.hasFocus() or self.cards.hasFocus()
        changed = on != self.showing_cards()
        if changed and self.editor is not None and not self.leave_editor():
            return
        if changed and on:  # the details leave the side: they open inside a card
            self.splitter.save_position()
            if not self.below:
                self.notes.details_splitter.save_position()
            self.details.hide()
            self.details.setParent(self.cards.viewport())
            self.notes.set_below(True)  # (the short, wide form fits a card)
            self.notes.use_tab_key("card_tab", "details")
            self.cards.opened = None
        self.entry_views.setCurrentWidget(self.cards if on else self.table)
        if changed and not on:
            self.splitter.insertWidget(1, self.details)
            self.notes.set_below(self.below)
            self.notes.use_tab_key("details_tab", "notes")
            self.details.show()
            self._set_splitter()
        self.layout_btn.setVisible(not on)
        self.table.setFocusProxy(self.cards if on else None)  # (code that focuses the list focuses the cards)
        self.cards_btn.setIcon(FIF.MENU if on else FIF.TILES)
        self.cards_btn.setToolTip("Show as a list" if on else "Show as cards (trial)")
        if save and self.db is not None:
            settings.setValue(self._db_key("entry_view", self.db), "cards" if on else "list")
        if on:
            self.cards.relayout()
        if had_focus:
            (self.cards if on else self.table).setFocus(Qt.OtherFocusReason)

    def _show_recent(self):
        """Shows the recently used entries under the empty search box. Only on a click in it: not when
        the cursor just arrives there (after unlocking, Ctrl+F) or the search is cleared."""
        entries = self._entries_for(self._saved_uuids("recent_entries"))
        if self.search.text() or not self.search.hasFocus() or not entries:
            self.recent.hide()
            return
        window = self.window()
        if self.recent.parent() is not window:  # floats over the whole window, below the title bar
            self.recent.setParent(window)
        self.recent.set_entries(entries, self.model.icons)
        width = max(self.search.width(), 320)
        self.recent.resize(width, self.recent.sizeHint().height())
        self.recent.move(self.search.mapTo(window, QPoint(0, self.search.height() + 4)))
        self.recent.show()
        self.recent.raise_()

    def _pick_recent(self, uuid):
        self.recent.hide()
        self.window().show_entry(uuid)
        self.table.setFocus(Qt.OtherFocusReason)  # ready for Ctrl+C / Ctrl+B, as after a search

    def _clear_recent(self):
        self._save_uuids("recent_entries", [])
        self.recent.hide()

    # ---- entries shown in the toolbar (chips)
    # Kept in the database (store.TOOLBAR_KEY), so every device and copy of it shows the same ones. A
    # read-only database (KDBX 3) can't be changed: its pins are kept in this computer's settings instead.

    def _pins_in_db(self):
        return self.db is not None and self.db.writable

    def in_toolbar(self, e):
        return bool(e["toolbar"]) if self._pins_in_db() else e["uuid"] in self._saved_uuids("toolbar_entries")

    def set_in_toolbar(self, uuid, on):
        if not self._pins_in_db():
            uuids = [u for u in self._saved_uuids("toolbar_entries") if u != uuid] + ([uuid] if on else [])
            self._save_uuids("toolbar_entries", uuids)
            self._update_chips()
            return
        e = next((x for x in self.db.entries if x["uuid"] == uuid), None)
        if e is None or bool(e["toolbar"]) == on:
            return
        when = datetime.now(timezone.utc).isoformat(timespec="milliseconds") if on else ""
        self.window().saver.submit(Op("toolbar", uuid, fields={"on": when}, title=e["title"]),
                                   f"{'Showing' if on else 'Removing'} “{e['title']}” "
                                   f"{'in' if on else 'from'} the toolbar")

    def move_local_pins(self):
        """Entries put in the toolbar before it was kept in the database (Vault 1.5): moved into it,
        in the same order, once."""
        uuids = self._saved_uuids("toolbar_entries")
        if not uuids or not self._pins_in_db():
            return
        start = datetime.now(timezone.utc)
        ops = [Op("toolbar", e["uuid"], fields={"on": (start + timedelta(milliseconds=i)).isoformat(
                   timespec="milliseconds")}, title=e["title"])
               for i, e in enumerate(self._entries_for(uuids)) if not e["toolbar"]]
        settings.remove(self._db_key("toolbar_entries", self.db))
        self.window().saver.submit_many(ops, "Toolbar entries", undoable=False)

    def _copy_from_chip(self, uuid, field):
        """Copies from a chip's right-click menu: shows that entry first (as the card buttons select
        theirs), so it's the one marked as used and still selected when Vault is brought back."""
        self.window().show_entry(uuid, own_folder=True)
        e = self.current_entry()
        if e is not None and e["uuid"] == uuid:
            self._copy_field(e, field)

    def _update_chips(self):
        """Any entry, favourite or not; moving one to the Recycle Bin takes its chip away."""
        if self._pins_in_db():  # in the order they were put there
            entries = sorted((e for e in self.db.entries if e["toolbar"] and not e["in_bin"]),
                             key=lambda e: e["toolbar"])
        else:
            entries = self._entries_for(self._saved_uuids("toolbar_entries"))
        self.chips.set_entries(entries, self.model.icons)
        self.delegate.pinned = frozenset(e["uuid"] for e in entries)  # the cards' pins
        self.pinned_entries = entries  # (the card view's Pinned)
        self.table.viewport().update()
        self.cards.schedule()

    def _on_folder(self, item, _previous):
        if item is None or item.data(0, Qt.UserRole) == FOLDERS_HEADING:
            return
        self.folder = item.data(0, Qt.UserRole)
        if self.db is not None:
            settings.setValue(self._folder_key(self.db), self.folder or "")
        if setting("clear_search_on_folder", True):  # Settings → Clear search when a folder is clicked
            self._clear_search()
        self.refresh()

    def _on_folder_clicked(self, item, _column):
        """Clicking the folder that's already current (still highlighted under the search results)
        changes nothing in the tree, so _on_folder doesn't run: clear the search here instead."""
        if (item.data(0, Qt.UserRole) != FOLDERS_HEADING and self.search.text()
                and setting("clear_search_on_folder", True)):
            self._clear_search()
            self.refresh()

    def _clear_search(self):
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.search_timer.stop()

    def refresh(self, select_uuid=None):
        if self.db is None:
            return
        q = self.search.text().strip().lower()
        if q:
            entries = [e for e in self.db.entries if not e["in_bin"] and q in e["search"]]
            self.list_title.setText("Search results")
        else:
            entries = [e for e in self.db.entries if in_folder(e, self.folder)]
            item = self.tree.currentItem()
            self.list_title.setText(item.text(0).rsplit("  (", 1)[0] if item else self.db.name)
        # Browsing the Backup folder itself: everything there is a backup, so show it normally
        self.model.dim_backups = bool(q) or not any(f["id"] == self.folder and f["backup"] for f in self.db.folders)
        noun = ("note", "notes") if self.folder == NOTES and not q else ("entry", "entries")
        self.count.setText(f"{len(entries)} {noun[len(entries) != 1]}")
        note = self.folder == NOTES  # in Notes, the sidebar's button adds a note instead
        self.new_btn.setText("New note" if note else "New entry")
        self.new_btn.setToolTip(shortcut_text(f"New {'note' if note else 'entry'} (Ctrl+N)"))
        self.new_btn.update()
        self.model.set_entries(entries)
        self._update_chips()  # (titles, icons, stars and the Recycle Bin may have changed)
        if self.below:  # the folder column shows only where the list mixes folders
            self._fit_columns()
        rows = [i for i, e in enumerate(self.model.entries) if e["uuid"] == select_uuid]
        if rows:
            self.table.selectRow(rows[0])
            self.table.scrollTo(self.model.index(rows[0], 0))
        elif entries:
            self.table.selectRow(0)
        else:
            self.notes.set_entry(None)

    # ---- selection and actions

    def current_entry(self):
        index = self.table.currentIndex()
        if not index.isValid():
            return None
        return self.model.data(index, Qt.UserRole)

    def _on_row(self, current, _previous):
        e = self.model.data(current, Qt.UserRole) if current.isValid() else None
        if e is not None and self.db is not None:  # shown again next time the database opens (its id only)
            settings.setValue(self._db_key("last_entry", self.db), e["uuid"])
        self.notes.set_entry(e)
        # Another entry picked while editing: finish the edit (asking about unsaved changes). The same
        # one again (e.g. after the list reloads) keeps the form.
        if self.editor is not None and (e is None or e["uuid"] != self._editor_anchor):
            QTimer.singleShot(0, self.leave_editor)

    def eventFilter(self, obj, event):
        if obj is self.search:
            kind = event.type()
            if kind == QEvent.MouseButtonPress:
                QTimer.singleShot(0, self._show_recent)
            elif kind == QEvent.FocusOut:
                self.recent.hide()
            elif kind == QEvent.KeyPress and event.key() == Qt.Key_Escape and self.recent.isVisible():
                self.recent.hide()
                return True
            return False
        if obj is self.table.viewport() and event.type() == QEvent.Resize and self.below:
            self._fit_columns()  # as many columns as fit
        if obj is self.table.viewport() and self._card_buttons(event):
            return True
        if (obj is self.tree.viewport() and event.type() == QEvent.MouseButtonRelease
                and event.button() == Qt.LeftButton):
            # The + at the right of the "Folders" heading: a new top-level folder
            item = self.tree.itemAt(event.position().toPoint())
            if (item is not None and item.data(0, Qt.UserRole) == FOLDERS_HEADING and self._editable()
                    and event.position().x() > self.tree.viewport().width() - 40):
                self.new_folder(parent=None)
                return True
        elif event.type() == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
            # Ctrl + wheel zooms the list text (one step per notch; touchpads send smaller amounts)
            self._wheel_zoom += event.angleDelta().y()
            while abs(self._wheel_zoom) >= 120:
                step = 1 if self._wheel_zoom > 0 else -1
                self._wheel_zoom -= 120 * step
                self.zoom_list_text(step)
            return True
        return False

    def _button_at(self, pos):
        """(entry, field, tooltip) of the card's copy button under `pos`, or None."""
        row = self.table.rowAt(pos.y())
        if row < 0:
            return None
        e = self.model.entries[row]
        rect = self.delegate.row_rect(self.table.visualRect(self.model.index(row, 0)))
        return next(((e, field, tip) for field, _ico, tip, r in self.delegate.actions(e, rect)
                     if r.contains(pos)), None)

    def _card_buttons(self, event):
        """The copy buttons on the card under the mouse: highlight, tooltip, click. True if handled."""
        kind = event.type()
        if kind in (QEvent.MouseMove, QEvent.Leave):
            pos = event.position().toPoint() if kind == QEvent.MouseMove else None
            if pos != self.delegate.hover_pos:
                self.delegate.hover_pos = pos
                self.table.viewport().update()
            # The button's tooltip: shown quickly, and gone as soon as the mouse leaves that button
            hit = self._button_at(pos) if pos is not None else None
            key = (hit[0]["uuid"], hit[1]) if hit else None
            if key != getattr(self, "_tip_key", None):
                self._tip_key = key
                QToolTip.hideText()
                if key:
                    self.tip_timer.start()
                else:
                    self.tip_timer.stop()
            return False
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
                        QEvent.ToolTip):
            return False
        pos = event.pos() if kind == QEvent.ToolTip else event.position().toPoint()
        hit = self._button_at(pos)
        if hit is None:
            return False
        e, field, tip = hit
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.tip_timer.stop()
            QToolTip.hideText()
            if field == "favourite":  # the star: stars or unstars this card's entry (selected or not)
                self.toggle_favourite(e)
                return True
            if field == "toolbar":  # the pin: shows or hides its chip in the toolbar
                self.set_in_toolbar(e["uuid"], e["uuid"] not in self.delegate.pinned)
                return True
            # Copies straight away, and selects the entry, so it's still marked when Vault is brought back
            # (nothing starts dragging)
            self.table.selectRow(self.model.entries.index(e))
            self._copy_field(e, field)
        return True  # the button has the click (not the card underneath)

    def _show_button_tip(self):
        """The tooltip of the copy button under the mouse: just what it copies (the username; the
        password only while it's shown with the eye in the details, else dots), kept to that button's area."""
        viewport = self.table.viewport()
        pos = viewport.mapFromGlobal(QCursor.pos())
        hit = self._button_at(pos)
        if hit is None:
            return
        e, field, tip = hit
        shown = self.model.is_revealed(e) or (self.notes.revealed and self.notes.entry is e)
        value = {"username": e["username"], "password": e["password"] if shown else MASK,
                 "totp": totp.code(e["totp"])[0] if field == "totp" else "", "favourite": tip, "toolbar": tip}[field]
        rect = next(r for f, _i, _t, r in self.delegate.actions(e, self.delegate.row_rect(self.table.visualRect(
            self.model.index(self.model.entries.index(e), 0)))) if f == field)
        if field == "password" and shown and value:  # colour-coded, like the details
            dark_tip = QToolTip.palette().color(QPalette.ToolTipBase).lightness() < 128
            value = (f'<span style="font-family:\'{MONO_FAMILY}\'; font-size:14px">'
                     f'{password_html(value, setting("color_passwords", True), dark_tip)}</span>')
        else:
            value = value.replace("&", "&amp;").replace("<", "&lt;")
        QToolTip.showText(viewport.mapToGlobal(rect.bottomLeft()) + QPoint(0, 4), f"<qt>{value}</qt>", viewport, rect)

    def _clear_done(self, done):
        if self.delegate.done == done:
            self.delegate.done = None
            self.table.viewport().update()
            self.cards.viewport().update()

    def zoom_list_text(self, step):
        i = LIST_TEXT_SIZES.index(self._list_text) + step
        self.set_list_text_size(LIST_TEXT_SIZES[max(0, min(len(LIST_TEXT_SIZES) - 1, i))])

    # The Sort menu: what to sort by, then which way
    SORTS = [("Name", EntryModel.TITLE), ("Username", EntryModel.USERNAME), ("Website", EntryModel.WEBSITE),
             ("Folder", EntryModel.FOLDER), ("Date modified", EntryModel.MODIFIED), ("Date created", EntryModel.CREATED)]

    def _saved_sort(self):
        try:
            column, order = (int(x) for x in str(setting("list_sort", "")).split(","))
        except ValueError:
            return EntryModel.TITLE, Qt.AscendingOrder
        if column not in dict(self.SORTS).values() or order not in (0, 1):
            return EntryModel.TITLE, Qt.AscendingOrder
        return column, Qt.SortOrder(order)

    def _sort_menu(self):
        menu = CheckableMenu(parent=self)  # ticks the current choices
        column, order = self.model.sort_column, self.model.sort_order
        for name, c in self.SORTS:
            action = Action(name, checkable=True)
            action.setChecked(c == column)
            action.triggered.connect(lambda _=False, c=c: self.sort_by(c, self.model.sort_order))
            menu.addAction(action)
        menu.addSeparator()
        for name, o in (("Ascending (A–Z, oldest first)", Qt.AscendingOrder),
                        ("Descending (Z–A, newest first)", Qt.DescendingOrder)):
            action = Action(name, checkable=True)
            action.setChecked(o == order)
            action.triggered.connect(lambda _=False, o=o: self.sort_by(self.model.sort_column, o))
            menu.addAction(action)
        menu.exec(self.sort_btn.mapToGlobal(QPoint(0, self.sort_btn.height())), ani=False)

    def sort_by(self, column, order):
        settings.setValue("list_sort", f"{column},{order.value}")
        current = self.current_entry()
        self.table.sortByColumn(column, order)
        self.refresh(select_uuid=current["uuid"] if current else None)

    def _scale_header(self, k):
        """The titles, search box and buttons around the list follow the list text size too, so the page
        stays in proportion (a small list under full-size buttons looked odd)."""
        parts = [self.list_title, self.count, self.save_status, self.search, self.sort_btn,
                 self.new_btn, self.notes.title, self.notes.path, self.notes.modified]
        self.tree.setIconSize(QSize(round(16 * k), round(16 * k)))  # folder icons
        if not hasattr(self, "_header_base"):  # their normal sizes, measured once
            for part in parts:
                part.ensurePolished()
            self._header_base = {
                part: (part.fontInfo().pixelSize(),
                       part.height() if part.minimumHeight() == part.maximumHeight() else None,
                       part.iconSize() if hasattr(part, "iconSize") else None)
                for part in parts}
        for part, (px, fixed_height, icon_size) in self._header_base.items():
            font = QFont(part.font())
            font.setPixelSize(max(9, round(px * k)))
            part.setFont(font)
            if fixed_height:
                part.setFixedHeight(round(fixed_height * k))
            if icon_size is not None:
                part.setIconSize(QSize(round(icon_size.width() * k), round(icon_size.height() * k)))

    def set_list_text_size(self, size):
        """Text size (% of normal) of the entry list, folder tree and notes; rows grow with it."""
        size = min(LIST_TEXT_SIZES, key=lambda s: abs(s - size))
        settings.setValue("list_text_size", size)
        self._list_text = size
        k = size / 100
        self.delegate.font.setPixelSize(round(13 * k))
        self.delegate.italic.setPixelSize(round(13 * k))
        self.delegate.small.setPixelSize(round(13 * k))
        self.delegate.mono.setPixelSize(round(13 * k))
        self.set_density(self._density)  # row height and icons follow the text
        # The UI library draws folder names in a fixed 13 px font unless an item carries its own.
        self._tree_font = getFont(round(13 * k))
        self._set_tree_icons()  # also gives every folder item the font
        self.notes.set_notes_px(round(self._notes_base_px * k))
        self.notes.set_text_scale(k)
        self._scale_header(k)
        self.table.viewport().update()
        self.cards.schedule()
        self.listTextChanged.emit(size)

    def _scroll_gutters(self, *_):
        """The UI library's scrollbars float over the rows, so text showed around them: keep a strip
        free for each scrollbar that's showing (12 px, 1 px in from the edge of the borderless list)."""
        # Its style sheet sets the table's margins, so this goes there too.
        t = self.table
        gutters = (13 if t.verticalScrollBar().maximum() > 0 else 0, 13 if t.horizontalScrollBar().maximum() > 0 else 0)
        if gutters != getattr(self, "_gutters", None):
            self._gutters = gutters
            self._table_qss()

    def _table_qss(self):
        """The list's own style: room for its scrollbar (the list has no border of its own)."""
        right, bottom = getattr(self, "_gutters", (0, 0))
        qss = (f"QTableView {{ padding-right: {right}px; padding-bottom: {bottom}px; border: none;"
               f" background: transparent; }}")
        setCustomStyleSheet(self.table, qss, qss)

    def set_density(self, name):
        self._density = name
        row_height, tile = CARD_DENSITIES.get(name, CARD_DENSITIES["Comfortable"])
        k = getattr(self, "_list_text", 100) / 100  # rows and icons grow with the list text size
        self.table.verticalHeader().setDefaultSectionSize(round(row_height * k))
        self.delegate.tile = round(tile * k)
        # The folder tree follows the same density (and text size), but never clips its text.
        font_px = round(13 * k)
        self._folder_row = max(round(FOLDER_ROW_HEIGHTS.get(name, 33) * k), font_px + 8)
        self.folder_delegate.row_height = self._folder_row
        if hasattr(self, "model"):
            self._set_tree_icons()  # applies the row height to every folder

    def set_colorize(self, on):
        self.delegate.colorize = on
        self.notes.set_revealed(self.notes.revealed)
        self.table.viewport().update()

    def set_stripes(self, on):
        self.delegate.stripes = on
        self.table.viewport().update()

    def _on_reveal(self, on):
        """Show passwords: in the details, the key buttons' tooltips and (with the details below the
        list) its password column, for every entry."""
        self.model.set_show_passwords(on)
        self.reveal.setIcon(FIF.HIDE if on else FIF.VIEW)
        self.reveal.setToolTip("Hide passwords" if on else "Show passwords")
        self.notes.set_revealed(on)
        if self.editor is not None:
            self.editor.password.set_revealed(on)

    def toggle_password(self):
        """Shows or hides the selected entry's password: in the details and the list's password column."""
        e = self.current_entry()
        if not e:
            return
        on = not self.notes.revealed
        self.notes.set_revealed(on)
        if not self.model.show_passwords and (id(e) in self.model.revealed) != on:
            self.model.toggle_revealed(e)

    def change_password(self):
        """Edits the selected entry with a newly generated password (from its health advice)."""
        if self.below:  # in the pop-up editor
            e = self.current_entry()
            if e and self._editable():
                self._open_editor(entry=e, generate=True)
            return
        self.edit_entry()
        if self.editor is not None and self.editor.entry is not None:
            self.editor._generate()
            self.editor.password.setFocus()

    def toggle_favourite(self, e=None):
        e = e or self.current_entry()
        if not e or not self._editable():
            return
        on = not e["favourite"]
        self.window().saver.submit(Op("favourite", e["uuid"], fields={"on": on}, title=e["title"]),
                                   f"{'Starring' if on else 'Unstarring'} “{e['title']}”")

    def _on_double_click(self, index):
        """Double-clicking an entry copies its password, then (Settings → Minimise after copying) gets
        Vault out of the way, ready to paste. No password: opens it for editing. In the columns, a
        username or password copies that (an empty one does nothing), and a website opens."""
        self.table.selectRow(index.row())
        e = self.model.data(index, Qt.UserRole)
        col = index.column()
        if col in (EntryModel.USERNAME, EntryModel.PASSWORD):
            self._copy_field(e, "username" if col == EntryModel.USERNAME else "password")
        elif col == EntryModel.WEBSITE and e["url"]:
            self.open_url()
        elif e["password"]:
            self._copy_field(e, "password")
        else:
            self.edit_entry()

    def _key_copy(self, field):
        """U, P or T in the list: copies the selected entry's username, password or 2FA code as its card's
        button does (a tick on the button, then Settings → Minimise after copying)."""
        e = self.current_entry()
        if e:
            self._copy_field(e, field)

    def _copy_field(self, e, field):
        """Copies an entry's username, password or 2FA code (from its card's buttons, a double-click or
        U, P and T): a tick on its button (and its cell, in the columns) for a moment, then Settings →
        Minimise after copying."""
        if field == "totp":
            value, label = (totp.code(e["totp"])[0] if e["totp"] else ""), "2FA code"
        else:
            value, label = e[field], field.capitalize()
        if not value:
            return
        minimise = setting("minimise_on_copy", True)
        self.window().copy_secret(value, label, notify=not minimise)
        self.delegate.done = (e["uuid"], field)
        self.table.viewport().update()
        self.cards.viewport().update()
        QTimer.singleShot(1500, lambda done=self.delegate.done: self._clear_done(done))
        if minimise:
            self._minimise_after_release()

    def _minimise_after_release(self, tries=50):
        """Minimises once the double-click's mouse button is back up (or after a second at most).
        Minimised while it was still down, the list never saw it come up (macOS), so moving the mouse
        then dragged the row: its picture stuck in the middle of the screen."""
        if QApplication.mouseButtons() != Qt.NoButton and tries:
            QTimer.singleShot(20, lambda: self._minimise_after_release(tries - 1))
        else:
            self.window().showMinimized()

    # ---- editing

    def focus_search(self):
        self.window().switchTo(self)
        self.search.setFocus(Qt.ShortcutFocusReason)
        self.search.selectAll()

    def focus_results(self):
        """From the search box to the first result, ready for Ctrl+C / Ctrl+B / Enter."""
        if self.search_timer.isActive():  # still typing: filter now
            self.search_timer.stop()
            self.refresh()
        if self.model.rowCount():
            self.table.setFocus(Qt.ShortcutFocusReason)
            self.table.selectRow(0)

    def _editable(self):
        return self.db is not None and self.db.writable

    def new_entry(self):
        if not self._editable():
            return
        folder = None if self.folder in (self.db.bin_id, *VIEWS) else self.folder
        if folder and any(f["id"] == folder and f["in_bin"] for f in self.db.folders):
            folder = None
        self._open_editor(folder_id=folder, note=self.folder == NOTES)

    def edit_entry(self):
        e = self.current_entry()
        if not e or not self._editable():
            return
        if self.editor is not None and self.editor.entry is not None and self.editor.entry["uuid"] == e["uuid"]:
            self.editor.title.setFocus()  # already editing it
            return
        self._open_editor(entry=e)

    # ---- editing in the details pane

    def _open_editor(self, entry=None, folder_id=None, note=False, generate=False):
        """Shows the form in the details pane, beside the list (any other edit is finished first); with
        the details below the list, or cards, in a pop-up instead (the strip is too short for it)."""
        if self.below or self.showing_cards():
            self._open_popup_editor(entry, folder_id, note, generate)
            return
        if not self.leave_editor():
            return
        self._show_page()
        pane = EntryEditPane(self.details, self.db, entry, folder_id, note)
        pane.password.set_revealed(self.model.show_passwords)  # follows the title bar's Show passwords
        pane.saved.connect(lambda: self._editor_saved(pane))
        pane.cancelled.connect(lambda: self._close_editor(pane))
        current = self.current_entry()
        self._editor_anchor = current["uuid"] if current else None
        self.editor = pane
        self.details.addWidget(pane)
        self.details.setCurrentWidget(pane)
        pane.title.setFocus()
        if entry is None:
            pane.title.selectAll()

    def _close_editor(self, pane):
        if pane is not self.editor:
            return
        self.editor = None
        self.details.setCurrentWidget(self.notes)
        self.details.removeWidget(pane)
        pane.deleteLater()
        if self.isVisible():
            self.table.setFocus()

    def _open_popup_editor(self, entry, folder_id, note, generate):
        editor = self._popup = EntryEditor(self.window(), self.db, entry, folder_id, note)
        if entry is not None:  # a new entry's generated password shows anyway
            editor.show_pw.setChecked(self.model.show_passwords)
        if generate:  # from its health advice: a new password
            editor._generate()
            editor.password.setFocus()
        op = editor.op if editor.exec() else None
        self._popup = None
        editor.deleteLater()
        if self.db is not None:  # (not locked meanwhile: that closes it, unsaved)
            self._submit_edit(entry, op)

    def _editor_saved(self, pane):
        op, entry = pane.op, pane.entry
        self._close_editor(pane)
        self._submit_edit(entry, op)

    def _submit_edit(self, entry, op):
        """Saves what the editor (pane or pop-up) changed, if anything."""
        if op is None:  # nothing changed
            return
        if entry is None:
            self.window().saver.submit(op, f"New {'note' if op.fields.get('note') else 'entry'} “{op.title}”")
            self.load(self.db, keep_state=True, select_uuid=op.uuid)
            self._auto_icon(op)
        else:
            self.window().saver.submit(op, f"Edit of “{entry['title']}”")
            if "url" in op.fields:
                self._auto_icon(op)

    def leave_editor(self):
        """Before showing something else in the details pane: asks whether to save changes being made.
        False if they couldn't be saved (e.g. no title), so the form stays."""
        pane = self.editor
        if pane is None:
            return True
        if pane.has_changes():
            title = pane.title.text().strip() or (pane.entry["title"] if pane.entry else "the new entry")
            box = MessageBox("Save changes?", f"You've changed “{title}” and haven't saved it yet.", self.window())
            box.yesButton.setText("Save")
            box.cancelButton.setText("Don't save")
            if box.exec():
                pane.save()
                return self.editor is None  # saved (else the form shows what's wrong)
        self._close_editor(pane)
        return True

    def _auto_icon(self, op):
        """Downloads the site's icon for a new entry or a changed website, if enabled."""
        url = (op.all_fields or op.fields).get("url", "")
        if setting("icons_auto", True) and favicon.site_host(url):
            self.window().icons.fetch([{"uuid": op.uuid, "title": op.title, "url": url}])

    def delete_entry(self):
        e = self.current_entry()
        if not e or not self._editable():
            return
        permanent = e["in_bin"] or not self.db.recycle_bin_enabled
        if permanent:
            box = MessageBox("Delete permanently?",
                             f"“{e['title']}” will be deleted for good. This can't be undone "
                             "(except from Vault's backups).", self.window())
            box.yesButton.setText("Delete permanently")
        else:
            box = MessageBox("Move to Recycle Bin?",
                             f"“{e['title']}” will be moved to the Recycle Bin. "
                             "You can still find it there.", self.window())
            box.yesButton.setText("Move to Recycle Bin")
        box.cancelButton.setText("Cancel")
        if box.exec():
            self.window().saver.submit(Op("delete" if permanent else "trash", e["uuid"], title=e["title"]))
            self.window().undo_toast("Deleted" if permanent else "Moved to Recycle Bin", f"“{e['title']}”")

    def undo(self):
        if not self._editable():
            return
        label = self.window().saver.undo()
        if label is None:
            InfoBar.info("Nothing to undo", "", orient=Qt.Horizontal, isClosable=True,
                         position=InfoBarPosition.TOP_RIGHT, duration=1500, parent=self.window())
        else:
            InfoBar.success("Undone", label, orient=Qt.Horizontal, isClosable=True,
                            position=InfoBarPosition.TOP_RIGHT, duration=2000, parent=self.window())

    def check_for_changes(self):
        if self.db is not None:
            self.window().saver.check_external(manual=True)

    def duplicate_entry(self):
        e = self.current_entry()
        if not e or not self._editable():
            return
        op = store.duplicate_op(self.db.kp, e["uuid"])
        self.window().saver.submit(op, f"Duplicate of “{e['title']}”")
        self.load(self.db, keep_state=True, select_uuid=op.uuid)

    def move_entry(self):
        e = self.current_entry()
        if not e or not self._editable():
            return
        dialog = FolderPickerDialog(self.window(), self.db, f"Move “{e['title']}” to", e["folder_id"])
        if dialog.exec() and dialog.folder != e["folder_id"]:
            self.window().saver.submit(Op("move", e["uuid"], folder=dialog.folder, title=e["title"]),
                                       f"Move of “{e['title']}”")

    def copy_totp(self):
        e = self.current_entry()
        if e and e["totp"]:
            self.window().copy_secret(totp.code(e["totp"])[0], "2FA code")

    def download_icon(self):
        e = self.current_entry()
        if e and self._editable():
            self.window().icons.fetch([e], announce=True)

    # ---- folders

    def _folder_record(self, folder_id):
        return next((f for f in self.db.folders if f["id"] == folder_id), None)

    def new_folder(self, parent=False):
        if not self._editable():
            return
        if parent is False:
            parent = self.folder
        if parent in VIEWS:
            parent = None
        record = self._folder_record(parent)
        if record and record["in_bin"]:
            parent = None
        dialog = NameDialog(self.window(), "New folder", "Folder name", "",
                            f"Inside: {' › '.join(record['path']) if record and not record['in_bin'] else self.db.name}")
        if dialog.exec():
            op = Op("folder_create", uuidlib.uuid4().hex, fields={"name": dialog.name}, folder=parent,
                    title=dialog.name)
            self.window().saver.submit(op, f"New folder “{dialog.name}”")
            self.folder = op.uuid
            self.load(self.db, keep_state=True)

    def rename_folder(self, folder_id):
        record = self._folder_record(folder_id)
        if not record or not self._editable():
            return
        dialog = NameDialog(self.window(), "Rename folder", "Folder name", record["name"])
        if dialog.exec() and dialog.name != record["name"]:
            self.window().saver.submit(Op("folder_rename", folder_id, fields={"name": dialog.name}, title=dialog.name),
                                       f"Rename of “{record['name']}”")

    def change_folder_icon(self, folder_id):
        record = self._folder_record(folder_id)
        if not record or not self._editable():
            return
        dialog = IconPickerDialog(self.window(), f"Icon for folder “{record['name']}”",
                                  record.get("icon", (store.FOLDER_ICON, None)), "Plain folder", store.FOLDER_ICON)
        if dialog.exec() and dialog.choice:
            self.window().saver.submit(Op("folder_icon", folder_id, title=record["name"], **dialog.choice),
                                       f"Icon of folder “{record['name']}”")

    def change_entry_icon(self):
        e = self.current_entry()
        if not e or not self._editable():
            return
        dialog = IconPickerDialog(self.window(), f"Icon for “{e['title']}”", e["icon"], "Default (letter)", 0)
        if dialog.exec() and dialog.choice:
            self.window().saver.submit(Op("set_icon", e["uuid"], title=e["title"], **dialog.choice),
                                       f"Icon of “{e['title']}”")

    def delete_folder(self, folder_id):
        record = self._folder_record(folder_id)
        if not record or not self._editable() or folder_id == self.db.bin_id:
            return
        count = sum(in_folder(e, folder_id) for e in self.db.entries)
        permanent = record["in_bin"] or not self.db.recycle_bin_enabled
        contents = f" and the {count} entr{'y' if count == 1 else 'ies'} in it" if count else ""
        if permanent:
            box = MessageBox("Delete folder permanently?",
                             f"“{record['name']}”{contents} will be deleted for good.", self.window())
            box.yesButton.setText("Delete permanently")
        else:
            box = MessageBox("Move folder to Recycle Bin?",
                             f"“{record['name']}”{contents} will be moved to the Recycle Bin.", self.window())
            box.yesButton.setText("Move to Recycle Bin")
        box.cancelButton.setText("Cancel")
        if box.exec():
            kind = "folder_delete" if permanent else "folder_trash"
            self.window().saver.submit(Op(kind, folder_id, title=record["name"]), f"Folder “{record['name']}”")
            self.window().undo_toast("Deleted folder" if permanent else "Moved folder to Recycle Bin",
                                     f"“{record['name']}”")

    def _on_entries_dropped(self, uuids, target):
        if not self._editable() or target == NOTES:  # (the tree doesn't offer Notes as a drop target)
            return
        by_id = {e["uuid"]: e for e in self.db.entries}
        if target == FAVOURITES:  # dropped on Favourites: starred, and left in their folders
            starring = [by_id[u] for u in uuids if u in by_id and not by_id[u]["favourite"]]
            names = ", ".join(f"“{e['title']}”" for e in starring[:3]) + (" …" if len(starring) > 3 else "")
            self.window().saver.submit_many(
                [Op("favourite", e["uuid"], fields={"on": True}, title=e["title"]) for e in starring],
                f"Starring {names}")
            return
        moving = [by_id[u] for u in uuids if u in by_id and by_id[u]["folder_id"] != target]
        if not moving:
            return
        names = ", ".join(f"“{e['title']}”" for e in moving[:3]) + (" …" if len(moving) > 3 else "")
        if target is not None and target == self.db.bin_id:
            ops = [Op("trash", e["uuid"], title=e["title"]) for e in moving]
            self.window().saver.submit_many(ops, f"Delete of {names}")
            self.window().undo_toast("Moved to Recycle Bin", names)
        else:
            ops = [Op("move", e["uuid"], folder=target, title=e["title"]) for e in moving]
            self.window().saver.submit_many(ops, f"Move of {names}")
            record = self._folder_record(target)
            self.window().undo_toast("Moved", f"{names} to {record['name'] if record else self.db.name}")

    def _on_folder_dropped(self, folder_id, target):
        record = self._folder_record(folder_id)
        if not record or not self._editable() or record["parent"] == target or folder_id == target:
            return
        if target is not None and target == self.db.bin_id:
            self.delete_folder(folder_id)  # asks first, like the menu
            return
        self.window().saver.submit(Op("folder_move", folder_id, folder=target, title=record["name"]),
                                   f"Move of folder “{record['name']}”")
        destination = self._folder_record(target)
        self.window().undo_toast("Moved folder", f"“{record['name']}” into "
                                 f"{destination['name'] if destination else self.db.name}")

    def move_folder(self, folder_id):
        record = self._folder_record(folder_id)
        if not record or not self._editable():
            return
        dialog = FolderPickerDialog(self.window(), self.db, f"Move folder “{record['name']}” into", record["parent"],
                                    exclude=folder_id)
        if dialog.exec() and dialog.folder != record["parent"]:
            self.window().saver.submit(Op("folder_move", folder_id, folder=dialog.folder, title=record["name"]),
                                       f"Move of folder “{record['name']}”")

    def _folder_menu(self, pos):
        item = self.tree.itemAt(pos)
        if item is None or not self._editable() or item.data(0, Qt.UserRole) in (*VIEWS, FOLDERS_HEADING):
            return
        folder_id = item.data(0, Qt.UserRole)
        in_bin = bool(item.data(0, Qt.UserRole + 1))
        is_bin = folder_id is not None and folder_id == self.db.bin_id
        menu = RoundMenu(parent=self)
        if not in_bin:
            menu.addAction(Action(icon("FOLDER_ADD", "ADD"), "New folder inside…",
                                  triggered=lambda: self.new_folder(folder_id)))
        if folder_id is not None and not is_bin:
            menu.addAction(Action(FIF.EDIT, "Rename…", triggered=lambda: self.rename_folder(folder_id)))
            menu.addAction(Action(icon("PHOTO", "PALETTE"), "Change icon…",
                                  triggered=lambda: self.change_folder_icon(folder_id)))
            menu.addAction(Action(icon("MOVE", "FOLDER"), "Move to…", triggered=lambda: self.move_folder(folder_id)))
            menu.addSeparator()
            permanent = in_bin or not self.db.recycle_bin_enabled
            menu.addAction(Action(FIF.DELETE, "Delete permanently…" if permanent else "Move to Recycle Bin…",
                                  triggered=lambda: self.delete_folder(folder_id)))
        if is_bin:
            empty = Action(FIF.DELETE, "Empty Recycle Bin…", triggered=self.empty_recycle_bin)
            empty.setEnabled(any(e["in_bin"] for e in self.db.entries) or
                             any(f["parent"] == folder_id for f in self.db.folders))
            menu.addAction(empty)
        if menu.actions():
            menu.exec(self.tree.viewport().mapToGlobal(pos), ani=False)

    def empty_recycle_bin(self):
        """Permanently deletes everything in the Recycle Bin, after asking. One change, so Undo
        brings it all back."""
        bin_id = self.db.bin_id
        if not bin_id or not self._editable():
            return
        entries = [e for e in self.db.entries if e["folder_id"] == bin_id]  # directly in the bin
        folders = [f for f in self.db.folders if f["parent"] == bin_id]    # deleting these takes their contents
        total_entries = sum(e["in_bin"] for e in self.db.entries)
        if not entries and not folders:
            return
        parts = [f"{total_entries} entr{'y' if total_entries == 1 else 'ies'}"] if total_entries else []
        if folders:
            nested = sum(1 for f in self.db.folders if f["in_bin"] and f["id"] != bin_id)
            parts.append(f"{nested} folder{'s' if nested != 1 else ''}")
        what = " and ".join(parts)
        box = MessageBox("Empty Recycle Bin?", f"{what} will be deleted permanently.", self.window())
        box.yesButton.setText("Empty Recycle Bin")
        box.cancelButton.setText("Cancel")
        if not box.exec():
            return
        ops = [Op("delete", e["uuid"], title=e["title"]) for e in entries]
        ops += [Op("folder_delete", f["id"], title=f["name"]) for f in folders]
        self.window().saver.submit_many(ops, "Emptying the Recycle Bin")
        self.window().undo_toast("Recycle Bin emptied", f"{what} deleted.")

    def set_save_status(self, text):
        self.save_status.setText(f"·  {text}" if text else "")

    def copy_username(self):
        e = self.current_entry()
        if e:
            self.window().copy_secret(e["username"], "Username")

    def copy_password(self):
        e = self.current_entry()
        if e:
            self.window().copy_secret(e["password"], "Password")

    def copy_url(self):
        e = self.current_entry()
        if e:
            self.window().copy_secret(e["url"], "Website")

    def open_url(self):
        e = self.current_entry()
        if e and e["url"]:
            QDesktopServices.openUrl(QUrl.fromUserInput(e["url"]))
            self.mark_used(e)

    def _new_entry_action(self):
        """New entry (New note in Notes), for the list's right-click menus."""
        kind = "note" if self.folder == NOTES else "entry"
        action = Action(FIF.ADD, f"New {kind}", triggered=self.new_entry)
        action.setShortcut(QKeySequence("Ctrl+N"))
        return action

    def _context_menu(self, pos, index=None, at=None):
        """The list's right-click menu (or the cards', which pass the entry's `index` and the global `at`)."""
        index = self.table.indexAt(pos) if index is None else index
        at = at or self.table.viewport().mapToGlobal(pos)
        if not index.isValid():  # empty space below the entries: New entry (New note in Notes)
            if self._editable():  # (an edit in progress is finished first, as with the button)
                menu = RoundMenu(parent=self)
                menu.addAction(self._new_entry_action())
                menu.exec(at, ani=False)
            return
        self.table.selectRow(index.row())
        e = self.model.data(index, Qt.UserRole)
        menu = RoundMenu(parent=self)
        actions = [
            (FIF.PEOPLE, "Copy username", "Ctrl+B", self.copy_username, e["username"]),
            (FIF.COPY, "Copy password", "Ctrl+C", self.copy_password, e["password"]),
            (FIF.LINK, "Copy website", None, self.copy_url, e["url"]),
            (icon("GLOBE", "LINK"), "Open website", "Ctrl+U", self.open_url, e["url"]),
        ]
        for ico, text, keys, handler, value in actions:
            action = Action(ico, text, triggered=handler)
            if keys:
                action.setShortcut(QKeySequence(keys))
            action.setEnabled(bool(value))
            menu.addAction(action)
        menu.addSeparator()
        shown = self.notes.revealed
        action = Action(FIF.HIDE if shown else FIF.VIEW, "Hide password" if shown else "Show password",
                        triggered=self.toggle_password)
        action.setEnabled(bool(e["password"]))
        menu.addAction(action)
        if e["totp"]:
            totp_action = Action(icon("STOP_WATCH", "HISTORY"), "Copy 2FA code", triggered=self.copy_totp)
            totp_action.setShortcut(QKeySequence("Ctrl+T"))
            menu.addAction(totp_action)
        if self._editable():
            menu.addSeparator()
            menu.addAction(self._new_entry_action())
            menu.addAction(Action(star_icon(not e["favourite"]),
                                  "Remove from Favourites" if e["favourite"] else "Add to Favourites",
                                  triggered=self.toggle_favourite))
            edit = Action(FIF.EDIT, "Edit…", triggered=self.edit_entry)
            edit.setShortcut(QKeySequence("Enter"))
            menu.addAction(edit)
            duplicate = Action(FIF.COPY, "Duplicate", triggered=self.duplicate_entry)
            duplicate.setShortcut(QKeySequence("Ctrl+D"))
            menu.addAction(duplicate)
            menu.addAction(Action(icon("MOVE", "FOLDER"), "Move to…", triggered=self.move_entry))
            fetch = Action(icon("GLOBE", "PHOTO"), "Download site icon", triggered=self.download_icon)
            fetch.setEnabled(bool(favicon.site_host(e["url"])))
            menu.addAction(fetch)
            menu.addAction(Action(icon("PHOTO", "PALETTE"), "Change icon…", triggered=self.change_entry_icon))
            permanent = e["in_bin"] or not self.db.recycle_bin_enabled
            delete = Action(FIF.DELETE, "Delete permanently…" if permanent else "Move to Recycle Bin…",
                            triggered=self.delete_entry)
            delete.setShortcut(QKeySequence("Del"))
            menu.addAction(delete)
        if not e["in_bin"]:  # its chip along the top (read-only databases too)
            menu.addSeparator()
            shown = self.in_toolbar(e)
            menu.addAction(Action(FIF.UNPIN if shown else FIF.PIN, "Remove from toolbar" if shown else "Show in toolbar",
                                  triggered=lambda: self.set_in_toolbar(e["uuid"], not shown)))
        menu.addSeparator()
        history = Action(icon("HISTORY"), "History…", triggered=self.show_history)
        history.setShortcut(QKeySequence("Ctrl+H"))
        menu.addAction(history)
        menu.exec(at, ani=False)

    def show_history(self):
        """Earlier versions of the selected entry; restore one, or copy an old password."""
        e = self.current_entry()
        if not e or self.db is None:
            return
        dialog = HistoryDialog(self.window(), e, self.db.history(e["uuid"]), self._editable())
        if dialog.exec() and dialog.op:
            self.window().saver.submit(dialog.op, f"Restore of “{e['title']}”")


# ---------------------------------------------------------------- editing

def run_in_background(parent, fn, on_done):
    """Runs fn() on a worker thread, then calls on_done(result, error) on the GUI thread."""
    box = {}

    def work():
        try:
            box["result"] = fn()
        except Exception as exc:  # handed to on_done
            box["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()

    def poll():
        if thread.is_alive():
            QTimer.singleShot(40, poll)
        else:
            on_done(box.get("result"), box.get("error"))

    QTimer.singleShot(40, poll)


def mono_font_qss(size=15):
    return f"font-family: '{MONO_FAMILY}', monospace; font-size: {size}px;"


class ColoredPasswordEdit(LineEdit):
    """Password field in a monospaced font that colour-codes characters while shown."""

    def __init__(self, parent=None):
        super().__init__(parent)
        qss = f"LineEdit {{ {mono_font_qss()} }}"
        setCustomStyleSheet(self, qss, qss)
        self.setEchoMode(QLineEdit.Password)
        self.textChanged.connect(self._recolor)
        qconfig.themeChanged.connect(self._recolor)

    def set_revealed(self, on):
        self.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
        self._recolor()

    def _recolor(self):
        # QLineEdit can't style individual characters directly; input-method text formats can.
        attributes = []
        if self.echoMode() == QLineEdit.Normal and setting("color_passwords", True):
            dark = isDarkTheme()
            cursor = self.cursorPosition()
            for i, ch in enumerate(self.text()):
                kind = char_kind(ch)
                fmt = QTextCharFormat()
                if kind in PASSWORD_COLORS:
                    fmt.setForeground(QColor(PASSWORD_COLORS[kind][dark]))
                    fmt.setFontWeight(QFont.DemiBold)
                else:
                    fmt.setForeground(QColor(PASSWORD_PLAIN[dark]))
                attributes.append(QInputMethodEvent.Attribute(
                    QInputMethodEvent.TextFormat, i - cursor, 1, fmt))
        QApplication.sendEvent(self, QInputMethodEvent("", attributes))


class PasswordGenerator(SimpleCardWidget):
    """Password / passphrase generator; emits each new value with its entropy in bits."""

    generated = Signal(str, float)
    closed = Signal()  # options hidden (or their height changed)

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        top = QHBoxLayout()
        self.mode = SegmentedWidget()
        self.mode.addItem("password", "Password", lambda: self._set_mode("password"))
        self.mode.addItem("passphrase", "Passphrase", lambda: self._set_mode("passphrase"))
        top.addWidget(self.mode)
        top.addStretch(1)
        again = TransparentToolButton(FIF.SYNC)
        again.setToolTip("Generate another")
        again.clicked.connect(self.generate)
        top.addWidget(again)
        self.close_btn = TransparentToolButton(FIF.CLOSE)
        self.close_btn.setToolTip("Hide generator options")
        self.close_btn.clicked.connect(self.hide)
        self.close_btn.clicked.connect(self.closed)
        top.addWidget(self.close_btn)
        root.addLayout(top)

        # Password options
        self.password_opts = QWidget()
        p = QVBoxLayout(self.password_opts)
        p.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(BodyLabel("Length"))
        self.length = Slider(Qt.Horizontal)
        self.length.setRange(8, 64)
        self.length.setValue(int(setting("gen/length", 20)))
        row.addWidget(self.length, 1)
        self.length_label = BodyLabel("")
        self.length_label.setFixedWidth(28)
        row.addWidget(self.length_label)
        p.addLayout(row)
        boxes = QHBoxLayout()
        self.classes = {}
        for key, text in (("upper", "A–Z"), ("lower", "a–z"), ("digits", "0–9"), ("symbols", "!@#$")):
            box = CheckBox(text)
            box.setChecked(setting(f"gen/{key}", True))
            self.classes[key] = box
            boxes.addWidget(box)
        boxes.addStretch(1)
        p.addLayout(boxes)
        self.avoid = CheckBox("Avoid look-alike characters (l 1 I | O 0 o)")
        self.avoid.setChecked(setting("gen/avoid", False))
        p.addWidget(self.avoid)
        root.addWidget(self.password_opts)

        # Passphrase options
        self.phrase_opts = QWidget()
        q = QVBoxLayout(self.phrase_opts)
        q.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(BodyLabel("Words"))
        self.word_count = Slider(Qt.Horizontal)
        self.word_count.setRange(3, 10)
        self.word_count.setValue(int(setting("gen/words", 5)))
        row.addWidget(self.word_count, 1)
        self.words_label = BodyLabel("")
        self.words_label.setFixedWidth(28)
        row.addWidget(self.words_label)
        q.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(BodyLabel("Separator"))
        self.separator = ComboBox()
        self.separator.addItems(["-", ".", "_", "space", "none"])
        self.separator.setCurrentText(setting("gen/separator", "-"))
        row.addWidget(self.separator)
        self.capitalize = CheckBox("Capitalise")
        self.capitalize.setChecked(setting("gen/capitalize", True))
        row.addWidget(self.capitalize)
        self.add_number = CheckBox("Add a number")
        self.add_number.setChecked(setting("gen/number", False))
        row.addWidget(self.add_number)
        row.addStretch(1)
        q.addLayout(row)
        root.addWidget(self.phrase_opts)

        for slider in (self.length, self.word_count):
            slider.valueChanged.connect(self.generate)
        for box in (*self.classes.values(), self.avoid, self.capitalize, self.add_number):
            box.stateChanged.connect(self.generate)
        self.separator.currentTextChanged.connect(self.generate)
        mode = setting("gen/mode", "password")
        self.mode.setCurrentItem(mode)
        self._mode = mode
        self._show_mode()

    def _set_mode(self, mode):
        self._mode = mode
        self._show_mode()
        self.generate()
        self.closed.emit()  # password and passphrase options differ in height

    def _show_mode(self):
        self.password_opts.setVisible(self._mode == "password")
        self.phrase_opts.setVisible(self._mode == "passphrase")

    def generate(self):
        self.length_label.setText(str(self.length.value()))
        self.words_label.setText(str(self.word_count.value()))
        # Keep at least one character type ticked.
        if not any(b.isChecked() for b in self.classes.values()):
            self.classes["lower"].setChecked(True)
            return  # setChecked triggers generate again
        if self._mode == "password":
            value, bits = generator.generate_password(
                self.length.value(), upper=self.classes["upper"].isChecked(),
                lower=self.classes["lower"].isChecked(), digits=self.classes["digits"].isChecked(),
                symbols=self.classes["symbols"].isChecked(), avoid_look_alikes=self.avoid.isChecked())
        else:
            separator = {"space": " ", "none": ""}.get(self.separator.currentText(), self.separator.currentText())
            value, bits = generator.generate_passphrase(
                self.word_count.value(), separator, self.capitalize.isChecked(), self.add_number.isChecked())
        self._save_options()
        self.generated.emit(value, bits)

    def _save_options(self):
        settings.setValue("gen/mode", self._mode)
        settings.setValue("gen/length", self.length.value())
        settings.setValue("gen/words", self.word_count.value())
        settings.setValue("gen/separator", self.separator.currentText())
        settings.setValue("gen/avoid", self.avoid.isChecked())
        settings.setValue("gen/capitalize", self.capitalize.isChecked())
        settings.setValue("gen/number", self.add_number.isChecked())
        for key, box in self.classes.items():
            settings.setValue(f"gen/{key}", box.isChecked())


STRENGTH_COLORS = ["#d13438", "#ca5010", "#5c9e31", "#107c10"]  # weak, fair, good, excellent


class EntryForm:
    """The entry form (title, username, password with generator, website, 2FA, folder, notes) and its
    checks, shared by the pop-up editor (EntryEditor) and the one in the details pane (EntryEditPane).
    The host provides viewLayout (where the form goes), widget (the area username suggestions float
    in) and yesButton (Enter in a field clicks it). After validate(), `op` holds the change (or None)."""

    in_pane = False  # in the details pane: the notes take the spare height, and the form scrolls there

    def _build_form(self, db, entry=None, folder_id=None, note=False):
        self.db = db
        self.entry = entry
        self.op = None
        self._generated = None  # (value, bits) of the last generated password
        raw = entry["raw"] if entry else {f: "" for f in store.FIELDS}
        self.note = entry["note"] if entry else note  # a secure note: just a title, folder and the text
        kind = "note" if self.note else "entry"

        self.viewLayout.setSpacing(8)
        self.heading = SubtitleLabel(f"Edit {kind}" if entry else f"New {kind}")
        self.viewLayout.addWidget(self.heading)

        # The fields scroll if the window is too short to show them all (nothing gets squashed).
        self.body = QWidget(objectName="formBody")
        # Only the form itself: a plain "background: transparent" reached its tooltips too (drawn black)
        self.body.setStyleSheet("QWidget#formBody { background: transparent; }")
        self.form = QVBoxLayout(self.body)
        self.form.setContentsMargins(0, 0, 10, 0)  # room for the scroll bar
        self.form.setSpacing(6)
        self.scroll = ScrollArea()
        self.scroll.setFocusPolicy(Qt.NoFocus)  # clicking the form's background mustn't steal focus from fields
        self.scroll.setWidgetResizable(True)
        self.scroll.enableTransparentBackground()
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self.scroll.setWidget(self.body)
        self.viewLayout.addWidget(self.scroll, 1 if self.in_pane else 0)

        self.title = LineEdit()
        self.title.setText(raw["title"])
        self.title.setPlaceholderText("e.g. Wi-Fi details" if self.note else "e.g. GitHub")
        self.username = LineEdit()
        self.username.setText(raw["username"])
        self.url = LineEdit()
        self.url.setText(raw["url"])
        self.url.setPlaceholderText("https://")
        self.password = ColoredPasswordEdit()
        self.password.setText(raw["password"])
        self.password.textChanged.connect(self._update_strength)

        self._field("Title", self.title)
        # The login fields, in a box of their own: hidden for a note (unless it has a login after all,
        # e.g. one added in KeePassXC, which mustn't be hidden while it's edited)
        self.login_box = QWidget()
        outer, self.form = self.form, QVBoxLayout(self.login_box)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(6)
        self.form.addWidget(caption("Username"))
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(self.username, 1)
        self.copy_username = copy_button("Copy username", lambda: self._copy_typed(self.username, "Username"))
        row.addWidget(self.copy_username)
        self.form.addLayout(row)
        self._setup_username_suggestions()

        self.form.addWidget(caption("Password"))
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(self.password, 1)
        self.show_pw = TransparentToggleToolButton(FIF.VIEW)
        self.show_pw.setToolTip("Show password")
        self.show_pw.toggled.connect(self._on_show)
        row.addWidget(self.show_pw)
        if self.in_pane:  # the title bar's Show passwords button shows or hides it instead
            self.show_pw.hide()
        self.copy_password = copy_button("Copy password", lambda: self._copy_typed(self.password, "Password"))
        row.addWidget(self.copy_password)
        self.gen_btn = TransparentPushButton(icon("SYNC", "ROBOT"), "Generate")
        self.gen_btn.setToolTip("Generate a new password (and show the options)")
        self.gen_btn.clicked.connect(self._generate)
        row.addWidget(self.gen_btn)
        self.form.addLayout(row)

        strength = QHBoxLayout()
        self.strength_bar = ProgressBar()
        self.strength_bar.setRange(0, 100)
        strength.addWidget(self.strength_bar, 1)
        self.strength_label = caption("")
        self.strength_label.setFixedWidth(150)
        strength.addWidget(self.strength_label)
        self.form.addLayout(strength)

        self.generator = PasswordGenerator()
        self.generator.generated.connect(self._use_generated)
        self.generator.closed.connect(self._fit)
        if self.in_pane:  # there's room: the options show from the start (Generate makes a password)
            self.generator.close_btn.hide()
            self.generator.length_label.setText(str(self.generator.length.value()))
            self.generator.words_label.setText(str(self.generator.word_count.value()))
        else:
            self.generator.hide()
        self.form.addWidget(self.generator)

        self._field("Website", self.url)

        self.otp = LineEdit()
        self.otp.setText(raw["otp"])
        self.otp.setPlaceholderText("Optional: the site's 2FA secret key or otpauth:// link")
        self._field("2FA (authenticator code)", self.otp)
        self.form = outer
        self.form.addWidget(self.login_box)
        self.login_box.setVisible(not self.note or any(raw[f] for f in ("username", "password", "url", "otp")))

        self.folder = ComboBox()
        current = entry["folder_id"] if entry else folder_id
        choices = [("Top level (no folder)", None)] + [(" › ".join(f["path"]), f["id"]) for f in db.folders
                                       if not f["in_bin"] or f["id"] == current]
        for text, folder in choices:
            self.folder.addItem(text, userData=folder)
        ids = [folder for _, folder in choices]
        self.folder.setCurrentIndex(ids.index(current) if current in ids else 0)
        self._field("Folder", self.folder)

        self.form.addWidget(caption("Notes"))
        self.notes = PlainTextEdit()
        self.notes.setPlainText(raw["notes"])
        if self.in_pane:  # the notes get whatever height is left
            self.notes.setMinimumHeight(120)
            self.form.addWidget(self.notes, 1)
        else:
            self.notes.setFixedHeight(76)
            self.form.addWidget(self.notes)

        self.error = CaptionLabel("")
        self.error.setTextColor("#d13438", "#ff99a4")
        self.error.hide()
        self.viewLayout.addWidget(self.error)

        for line in (self.title, self.username, self.password, self.url):
            line.returnPressed.connect(self.yesButton.click)
        if entry is None and not self.note:  # new entries start with a generated password
            self._generate()
        self._update_strength()

    def _field(self, label, widget):
        self.form.addWidget(caption(label))
        self.form.addWidget(widget)

    def _copy_typed(self, line, label):
        """Copies what's in a field now, saved or not (e.g. a new entry's password, to paste into the
        site's sign-up form before saving). Not counted as using an entry: there may not be one yet."""
        self.window().copy_secret(line.text(), label, used=False)

    # ---- username suggestions
    # A dropdown list that floats over the fields below the Username field, so the dialog doesn't
    # change size. It's a child of the dialog, not a separate pop-up window: a pop-up captures the
    # next click anywhere, so the first click on Cancel only closed it.

    SUGGESTION_ROWS = 6  # visible at once; the rest scroll
    SUGGESTION_ROW_HEIGHT = 30

    def _setup_username_suggestions(self):
        counts = Counter(e["raw"]["username"] for e in self.db.entries
                         if not e["in_bin"] and e["raw"]["username"] and not e["raw"]["username"].startswith("{REF:"))
        self._usernames = [name for name, _ in counts.most_common()]  # most used first
        self.suggestions = ListWidget(self.widget)  # floats inside the dialog's card
        self.suggestions.setFocusPolicy(Qt.NoFocus)  # typing stays in the Username field
        self.suggestions.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.suggestions.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.suggestions.scrollDelegate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        # Pick on press (like a dropdown), so nothing that happens before release can lose the click.
        self.suggestions.itemPressed.connect(lambda item: self._use_suggestion(item.text()))
        setCustomStyleSheet(  # opaque, since it covers the fields underneath
            self.suggestions,
            "ListWidget { border: 1px solid rgba(0, 0, 0, 0.14); border-radius: 6px; background: #ffffff; }",
            "ListWidget { border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 6px; background: #2c2c2c; }")
        shadow = QGraphicsDropShadowEffect(self.suggestions)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 60))
        self.suggestions.setGraphicsEffect(shadow)
        self.suggestions.hide()
        if not self._usernames:
            return
        self.username.textEdited.connect(lambda _: self._update_suggestions())
        self.username.installEventFilter(self)
        self.scroll.verticalScrollBar().valueChanged.connect(lambda _: self._hide_suggestions())

    def _update_suggestions(self):
        text = self.username.text().strip().lower()
        # Every matching username; typing more narrows the list. Each word (or *-separated part)
        # can appear anywhere in the name, in any order: "simon", "sim*mail", "simon gmail".
        parts = [p for p in re.split(r"[\s*]+", text) if p]
        matches = [n for n in self._usernames
                   if all(p in n.lower() for p in parts) and n.lower() != text]
        if not matches or not self.username.hasFocus():
            self._hide_suggestions()
            return
        self.suggestions.clear()
        self.suggestions.addItems(matches)
        for i in range(self.suggestions.count()):
            self.suggestions.item(i).setSizeHint(QSize(0, self.SUGGESTION_ROW_HEIGHT))
        top_left = self.username.mapTo(self.widget, QPoint(0, self.username.height() + 2))
        rows = min(len(matches), self.SUGGESTION_ROWS)
        room = self.widget.height() - top_left.y() - 16  # stay inside the editor
        height = max(min(rows * self.SUGGESTION_ROW_HEIGHT + 14, room), 2 * self.SUGGESTION_ROW_HEIGHT + 14)
        self.suggestions.setGeometry(top_left.x(), top_left.y(), self.username.width(), height)
        self.suggestions.scrollToTop()
        self.suggestions.show()
        self.suggestions.raise_()

    def _hide_suggestions(self):
        self.suggestions.hide()

    def _use_suggestion(self, name):
        self.username.setText(name)
        self.username.setFocus()
        self._hide_suggestions()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "username", None):
            kind = event.type()
            if kind == QEvent.FocusIn:
                QTimer.singleShot(0, self._update_suggestions)
            elif kind == QEvent.FocusOut:
                # Hide shortly after leaving the field, but not while the mouse is on the list.
                QTimer.singleShot(150, lambda: self.username.hasFocus() or self.suggestions.underMouse()
                                  or self._hide_suggestions())
            elif kind == QEvent.KeyPress and self.suggestions.isVisible():
                key, rows, row = event.key(), self.suggestions.count(), self.suggestions.currentRow()
                if key == Qt.Key_Down:
                    self.suggestions.setCurrentRow(min(row + 1, rows - 1))
                    return True
                if key == Qt.Key_Up:
                    self.suggestions.setCurrentRow(max(row - 1, -1))
                    if row - 1 < 0:
                        self.suggestions.clearSelection()
                    return True
                if key in (Qt.Key_Return, Qt.Key_Enter) and row >= 0:
                    self._use_suggestion(self.suggestions.item(row).text())
                    return True
                if key == Qt.Key_Escape:  # hide the list, don't close the dialog
                    self._hide_suggestions()
                    return True
        return super().eventFilter(obj, event)

    def entry_raw(self, name):
        return self.entry["raw"][name] if self.entry else ""

    def _on_show(self, on):
        self.password.set_revealed(on)
        self.show_pw.setIcon(FIF.HIDE if on else FIF.VIEW)

    def _generate(self):
        """Always makes a new password; also shows the generator options if they're hidden."""
        self.generator.show()
        self.generator.generate()
        self._fit()

    def _fit(self):
        """Sizes the form to its contents, scrolling only if the window is too short."""
        self.body.adjustSize()
        needed = self.body.sizeHint().height()
        self.body.setMinimumHeight(needed)  # never squash fields; scroll instead
        if self.in_pane:  # the pane's layout gives the form the height it has
            return
        window = self.parent().window() if self.parent() else None
        available = (window.height() if window else 800) - 196  # title, buttons and margins
        self.scroll.setFixedHeight(max(200, min(needed, available)))

    def _use_generated(self, value, bits):
        self._generated = (value, bits)
        if not self.in_pane:  # the pop-up shows a new password; the pane follows Show passwords
            self.show_pw.setChecked(True)
        self.password.setText(value)

    def _update_strength(self):
        value = self.password.text()
        if not value:
            self.strength_bar.setValue(0)
            self.strength_label.setText("No password")
            return
        bits = self._generated[1] if self._generated and self._generated[0] == value else generator.estimate_bits(value)
        label, score, level = generator.strength_label(bits)
        color = QColor(STRENGTH_COLORS[level])
        self.strength_bar.setCustomBarColor(color, color)
        self.strength_bar.setValue(max(score, 4))
        self.strength_label.setText(f"{label} · ~{int(bits)} bits")

    def validate(self):
        if not self.title.text().strip():
            self.error.setText(f"Give the {'note' if self.note else 'entry'} a title.")
            self.error.show()
            self.title.setFocus()
            return False
        otp_error = totp.validate(self.otp.text())
        if otp_error and self.otp.text().strip() != self.entry_raw("otp"):
            self.error.setText(otp_error)
            self.error.show()
            self.otp.setFocus()
            return False
        values = self._values()
        folder = self.folder.currentData()
        if self.entry is None:
            if self.note:
                values["note"] = True  # tagged as a note when it's created
            self.op = Op("create", uuidlib.uuid4().hex, fields=values, all_fields=values, folder=folder,
                         title=values["title"])
        else:
            changed = {k: v for k, v in values.items() if v != self.entry["raw"][k]}
            if changed or folder != self.entry["folder_id"]:
                self.op = Op("update", self.entry["uuid"], fields=changed, all_fields=values, folder=folder,
                             base_mtime=self.entry["base_mtime"], base_version=store.base_version(self.entry),
                             title=values["title"])
        return True

    def _values(self):
        return dict(title=self.title.text().strip(), username=self.username.text(), password=self.password.text(),
                    url=self.url.text().strip(), notes=self.notes.toPlainText(), otp=self.otp.text().strip())

    def has_changes(self):
        """Anything typed or changed (a new entry's generated password alone doesn't count)."""
        values = self._values()
        if self.entry is None:
            return any(values[k] for k in ("title", "username", "url", "notes", "otp"))
        return (any(values[k] != self.entry["raw"][k] for k in values)
                or self.folder.currentData() != self.entry["folder_id"])


class EntryEditor(EntryForm, MessageBoxBase):
    """Create or edit an entry in a pop-up (used from Password health, and with the details below the
    list). Ctrl+S saves, Esc cancels. After exec(), `op` holds the change (or None)."""

    def __init__(self, parent, db, entry=None, folder_id=None, note=False):
        MessageBoxBase.__init__(self, parent)
        self._build_form(db, entry, folder_id, note)
        self.yesButton.setText("Save" if entry else "Add note" if note else "Add entry")
        self.yesButton.setToolTip(shortcut_text("Save (Ctrl+S)"))
        local_shortcut("Ctrl+S", self, self.yesButton.click)
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(560)
        self._fit()
        self.title.setFocus()


class EntryEditPane(EntryForm, QWidget):
    """Create or edit an entry in the details pane, beside the list: the same form as the pop-up, with
    Save and Cancel at the bottom (Ctrl+S saves, Esc cancels). Emits saved (op in `op`) or cancelled."""

    saved = Signal()
    cancelled = Signal()
    in_pane = True

    def __init__(self, parent, db, entry=None, folder_id=None, note=False):
        QWidget.__init__(self, parent)
        self.viewLayout = QVBoxLayout(self)
        self.viewLayout.setContentsMargins(18, 20, 26, 14)  # as the details it replaces
        self.widget = self  # username suggestions float over the pane
        self.yesButton = PrimaryPushButton("Save" if entry else "Add note" if note else "Add entry")
        self.cancelButton = PushButton("Cancel")
        self._build_form(db, entry, folder_id, note)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)
        for button in (self.cancelButton, self.yesButton):
            button.setMinimumWidth(110)
            buttons.addWidget(button)
        self.viewLayout.addSpacing(4)
        self.viewLayout.addLayout(buttons)
        self.yesButton.setToolTip(shortcut_text("Save (Ctrl+S)"))
        self.cancelButton.setToolTip("Cancel (Esc)")
        self.yesButton.clicked.connect(self.save)
        self.cancelButton.clicked.connect(self.cancelled)
        local_shortcut("Ctrl+S", self, self.save)
        # Esc closes the username suggestions first, if they're showing
        local_shortcut("Esc", self, lambda: self._hide_suggestions() if self.suggestions.isVisible()
                       else self.cancelled.emit())
        self._fit()

    def save(self):
        self.op = None
        if self.validate():
            self.saved.emit()


class NameDialog(MessageBoxBase):
    """Asks for a name (new folder, rename). After exec(), `name` holds it."""

    def __init__(self, parent, title, label, value="", hint=""):
        super().__init__(parent)
        self.name = value
        self.viewLayout.addWidget(SubtitleLabel(title))
        if hint:
            self.viewLayout.addWidget(caption(hint))
        self.viewLayout.addWidget(caption(label))
        self.edit = LineEdit()
        self.edit.setText(value)
        self.edit.selectAll()
        self.edit.returnPressed.connect(self.yesButton.click)
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText("OK")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(420)
        self.edit.setFocus()

    def validate(self):
        self.name = self.edit.text().strip()
        return bool(self.name)


class IconPickerDialog(MessageBoxBase):
    """Choose an entry's or folder's icon: one of KeePass's standard icons (as KeePass and KeePassXC
    show them), the default, or an image file. After exec(), `choice` holds the Op fields to apply."""

    COLUMNS = 12

    def __init__(self, parent, title, current, default_label, default_id):
        super().__init__(parent)
        self.choice = None
        self.default_id = default_id
        current_id, current_custom = current
        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(SubtitleLabel(title))
        self.viewLayout.addWidget(caption("KeePass's standard icons: they show the same in KeePass and KeePassXC."))

        grid = QGridLayout()
        grid.setSpacing(4)
        self.buttons = QButtonGroup(self)
        for number, path in sorted(self._standard_icons().items()):
            button = TransparentToggleToolButton(QIcon(str(path)))
            button.setFixedSize(40, 40)
            button.setIconSize(QSize(24, 24))
            button.setToolTip(path.stem.split("_", 1)[-1].replace("_", " "))
            button.setChecked(current_custom is None and number == current_id and number != default_id)
            self.buttons.addButton(button, number)
            grid.addWidget(button, number // self.COLUMNS, number % self.COLUMNS)
        self.buttons.idClicked.connect(self._standard_chosen)
        self.viewLayout.addLayout(grid)

        row = QHBoxLayout()
        default = PushButton(default_label)
        default.clicked.connect(self._default_chosen)
        row.addWidget(default)
        image = PushButton(icon("PHOTO", "FOLDER"), "Use an image file…")
        image.clicked.connect(self._image_chosen)
        row.addWidget(image)
        row.addStretch(1)
        self.chosen = caption("")
        row.addWidget(self.chosen)
        self.viewLayout.addLayout(row)
        self.yesButton.setText("Apply")
        self.cancelButton.setText("Cancel")
        self.yesButton.setEnabled(False)  # until something is chosen
        self.widget.setMinimumWidth(self.COLUMNS * 44 + 60)

    @staticmethod
    def _standard_icons():
        icons = {}
        for path in STANDARD_ICON_DIR.glob("C*.svg"):
            match = re.match(r"C(\d+)_", path.name)
            if match:
                icons[int(match.group(1))] = path
        return icons

    def _set(self, choice, label):
        self.choice = choice
        self.chosen.setText(label)
        self.yesButton.setEnabled(True)

    def _uncheck_all(self):
        self.buttons.setExclusive(False)
        for button in self.buttons.buttons():
            button.setChecked(False)
        self.buttons.setExclusive(True)

    def _standard_chosen(self, number):
        self._set({"icon": "", "icon_id": number}, f"Chosen: {self.buttons.button(number).toolTip()}")

    def _default_chosen(self):
        self._uncheck_all()
        self._set({"icon": "", "icon_id": self.default_id}, "Chosen: default")

    def _image_chosen(self):
        path = ask_path(self, "Choose an icon image", str(Path.home()),
                        "Images (*.png *.jpg *.jpeg *.ico *.bmp *.gif *.svg)")
        if not path:
            return
        try:
            png = favicon._to_png(Path(path).read_bytes())
        except OSError:
            png = None
        if not png:
            InfoBar.warning("Icon", "That file isn't an image Vault can use.", orient=Qt.Horizontal,
                            isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=3000, parent=self.window())
            return
        self._uncheck_all()
        self._set({"icon": png, "icon_name": Path(path).stem}, f"Chosen: {Path(path).name}")


class FolderPickerDialog(MessageBoxBase):
    """Asks for a folder (outside the Recycle Bin). After exec(), `folder` holds its id (None = root)."""

    def __init__(self, parent, db, title, current=None, exclude=None):
        super().__init__(parent)
        self.folder = current
        self.viewLayout.addWidget(SubtitleLabel(title))
        self.combo = ComboBox()
        excluded = set()
        if exclude:  # a folder can't move into itself or its subfolders
            excluded = {exclude} | {f["id"] for f in db.folders if exclude in folder_ancestors(db, f["id"])}
        choices = [(db.name, None)] + [(" › ".join(f["path"]), f["id"]) for f in db.folders
                                       if not f["in_bin"] and f["id"] not in excluded]
        for text, folder in choices:
            self.combo.addItem(text, userData=folder)
        ids = [folder for _, folder in choices]
        self.combo.setCurrentIndex(ids.index(current) if current in ids else 0)
        self.viewLayout.addWidget(self.combo)
        self.yesButton.setText("Move")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(460)

    def validate(self):
        self.folder = self.combo.currentData()
        return True


def folder_ancestors(db, folder_id):
    by_id = {f["id"]: f for f in db.folders}
    out = []
    while folder_id in by_id:
        folder_id = by_id[folder_id]["parent"]
        if folder_id is not None:
            out.append(folder_id)
    return out


class IconFetcher(QObject):
    """Downloads site icons in the background and stores them in the database."""

    ICON_THREADS = 8

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.running = False

    def fetch(self, entries, label="Site icon", announce=False):
        saver = self.window.saver
        db = saver.db
        if db is None or not db.writable or self.running:
            return
        jobs = [(e["uuid"], e["title"], e["url"]) for e in entries if favicon.site_host(e["url"])]
        if not jobs:
            if announce:
                self._info("No website", "This entry has no website address to get an icon from.")
            return
        self.running = True
        progress = {"done": 0}
        allow_ddg = setting("icons_duckduckgo", False)
        bar = None
        if len(jobs) > 1:
            bar = InfoBar.info("Downloading site icons", f"0 of {len(jobs)}…", orient=Qt.Horizontal,
                               isClosable=False, position=InfoBarPosition.BOTTOM_RIGHT, duration=-1,
                               parent=self.window)

        def work():
            def one(job):
                png = favicon.fetch(job[2], allow_ddg)
                progress["done"] += 1
                return job, png
            with ThreadPoolExecutor(self.ICON_THREADS) as pool:
                return list(pool.map(one, jobs))

        def update_progress():
            if self.running and bar is not None:
                bar.contentLabel.setText(f"{progress['done']} of {len(jobs)}…")
                QTimer.singleShot(300, update_progress)

        def done(results, error):
            self.running = False
            if bar is not None:
                bar.close()
            if error or saver.db is not db:
                return
            ops = [Op("set_icon", uuid, icon=png, icon_name=favicon.site_host(url) or "", title=title)
                   for (uuid, title, url), png in results if png]
            saver.submit_many(ops, label)
            missing = len(jobs) - len(ops)
            if announce or len(jobs) > 1:
                text = f"Updated {len(ops)} icon{'s' if len(ops) != 1 else ''}."
                if missing:
                    text += f" {missing} site{'s' if missing != 1 else ''} had no icon we could get."
                    if not allow_ddg:
                        text += " Turning on the DuckDuckGo fallback in Settings may help."
                self._info("Site icons", text)

        update_progress()
        run_in_background(self, work, done)

    def _info(self, title, text):
        InfoBar.info(title, text, orient=Qt.Vertical, isClosable=True, position=InfoBarPosition.TOP_RIGHT,
                     duration=5000, parent=self.window)


class HistoryDialog(MessageBoxBase):
    """An entry's earlier versions (newest first): see what changed, copy an old password, or restore a
    version. Restoring is an ordinary edit, so it can be undone and the current version goes into history."""

    WHEN, USERNAME, PASSWORD, CHANGED = range(4)
    LABELS = {"title": "Title", "username": "Username", "password": "Password", "url": "Website", "notes": "Notes"}

    def __init__(self, parent, entry, versions, writable):
        super().__init__(parent)
        self.entry, self.versions, self.op = entry, versions, None
        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(SubtitleLabel(f"History of “{entry['title']}”"))
        self.viewLayout.addWidget(caption(
            "Earlier versions, newest first. Restoring one keeps the current version in history, and can be undone."
            if versions else "No earlier versions yet. Each time you change this entry, the old version is kept here."))
        self.table = TableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Saved", "Username", "Password", "Changed"])
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        for col, width in ((self.WHEN, 150), (self.USERNAME, 170), (self.PASSWORD, 220)):
            self.table.setColumnWidth(col, width)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setRowCount(len(versions))
        newer = entry["raw"]
        for row, version in enumerate(versions):
            changed = [label for key, label in self.LABELS.items() if version[key] != newer[key]]
            when = version["modified"].strftime("%b %d, %Y %H:%M") if version["modified"] else ""
            for col, text in ((self.WHEN, when), (self.USERNAME, version["username"]),
                              (self.CHANGED, ", ".join(changed) or "No visible change")):
                self.table.setItem(row, col, QTableWidgetItem(text))
            newer = version
        self.table.setVisible(bool(versions))
        self.viewLayout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.reveal = TransparentTogglePushButton(FIF.VIEW, "Show passwords")
        self.reveal.toggled.connect(self._show_passwords)
        self.copy = TransparentPushButton(FIF.COPY, "Copy password")
        self.copy.clicked.connect(self._copy)
        for button in (self.reveal, self.copy):
            button.setVisible(bool(versions))
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.viewLayout.addLayout(buttons)
        self._show_passwords(False)

        self.yesButton.setText("Restore this version")
        self.yesButton.setVisible(bool(versions) and writable)
        self.cancelButton.setText("Close")
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.doubleClicked.connect(lambda _: self.yesButton.isVisible() and self.yesButton.click())
        if versions:
            self.table.selectRow(0)
        self._update_buttons()
        self.widget.setMinimumWidth(min(820, parent.width() - 80))
        self.widget.setMinimumHeight(min(420 if versions else 0, parent.height() - 120))

    def _row(self):
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def _show_passwords(self, on):
        for row, version in enumerate(self.versions):
            password = version["password"]
            item = QTableWidgetItem(password if on else ("•" * min(len(password), 12) if password else ""))
            if on:
                item.setFont(QFont(MONO_FAMILY))
            self.table.setItem(row, self.PASSWORD, item)

    def _update_buttons(self):
        row = self._row()
        self.copy.setEnabled(row is not None and bool(self.versions[row]["password"]))
        self.yesButton.setEnabled(row is not None and self._restore_fields(row) != {})

    def _copy(self):
        row = self._row()
        if row is not None:
            self.window().copy_secret(self.versions[row]["password"], "Old password")

    def _restore_fields(self, row):
        version, raw = self.versions[row], self.entry["raw"]
        return {key: version[key] for key in self.LABELS if version[key] != raw[key]}

    def validate(self):
        row = self._row()
        if row is None:
            return False
        fields = self._restore_fields(row)
        if fields:
            e = self.entry
            self.op = Op("update", e["uuid"], fields=fields, all_fields={**e["raw"], **fields}, folder=False,
                         base_mtime=e["base_mtime"], base_version=store.base_version(e),
                         title=fields.get("title", e["title"]))
        return True


def show_strength(bar, label, value):
    """A password's estimated strength on a bar and label (for master passwords)."""
    if not value:
        bar.setValue(0)
        label.setText("")
        return
    bits = generator.estimate_bits(value)
    text, score, level = generator.strength_label(bits)
    color = QColor(STRENGTH_COLORS[level])
    bar.setCustomBarColor(color, color)
    bar.setValue(max(score, 4))
    label.setText(f"{text} · ~{int(bits)} bits")


def strength_row(dialog):
    """Adds a strength bar and label to a dialog; returns them."""
    row = QHBoxLayout()
    bar = ProgressBar()
    bar.setRange(0, 100)
    bar.setFixedWidth(160)
    row.addWidget(bar)
    label = caption("")
    row.addWidget(label, 1)
    dialog.viewLayout.addLayout(row)
    return bar, label


class NewDatabaseDialog(MessageBoxBase):
    """Creates a new, empty database: a name, where to keep it, and a master password (twice).
    Afterwards `path` and `password` hold what to open."""

    def __init__(self, parent, start_dir):
        super().__init__(parent)
        self.path, self.password = "", None
        self.viewLayout.setSpacing(8)
        self.viewLayout.addWidget(SubtitleLabel("New database"))
        self.viewLayout.addWidget(caption(
            "A new, empty KeePass database (KDBX 4) that KeePassXC and KeePass apps open too. Keep it in a "
            "synced folder such as Google Drive to use it on your other devices."))
        self.name = LineEdit()
        self.name.setPlaceholderText("Name, e.g. Passwords")
        self.name.setText("Passwords")
        self.viewLayout.addWidget(self.name)
        place = QHBoxLayout()
        self.folder = str(start_dir)
        self.place_label = caption("")
        place.addWidget(self.place_label, 1)
        change = PushButton(FIF.FOLDER, "Change…")
        change.clicked.connect(self._choose_folder)
        place.addWidget(change)
        self.viewLayout.addLayout(place)
        self.name.textChanged.connect(self._update_place)
        self.new = PasswordLineEdit()
        self.new.setPlaceholderText("Master password")
        self.repeat = PasswordLineEdit()
        self.repeat.setPlaceholderText("Master password again")
        for line in (self.new, self.repeat):
            line.setClearButtonEnabled(False)
            line.returnPressed.connect(self.yesButton.click)
            self.viewLayout.addWidget(line)
        self.strength_bar, self.strength_label = strength_row(self)
        self.new.textChanged.connect(lambda text: show_strength(self.strength_bar, self.strength_label, text))
        self.viewLayout.addWidget(caption(
            "Choose a long password you'll remember, e.g. four or five unrelated words. "
            "It can't be recovered if you forget it."))
        self.error = caption("")
        self.error.setStyleSheet("color: #d13438;")
        self.error.hide()
        self.viewLayout.addWidget(self.error)
        self.yesButton.setText("Create")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(520)
        self._update_place()
        QTimer.singleShot(0, lambda: (self.name.setFocus(), self.name.selectAll()))

    def _file(self):
        name = re.sub(r'[<>:"/\\|?*]', "", self.name.text()).strip() or "Passwords"
        return Path(self.folder) / f"{name}.kdbx"

    def _update_place(self):
        self.place_label.setText(f"Saved as {self._file()}")

    def _choose_folder(self):
        folder = ask_path(self, "Where to keep the database", self.folder, folder=True)
        if folder:
            self.folder = folder
            self._update_place()

    def _fail(self, text, focus):
        self.error.setText(text)
        self.error.show()
        focus.setFocus()
        return False

    def validate(self):
        if not self.new.text():
            return self._fail("Choose a master password.", self.new)
        if self.new.text() != self.repeat.text():
            return self._fail("The two passwords don't match.", self.repeat)
        path = self._file()
        try:
            store.create_new_database(path, self.new.text(), self.name.text().strip() or path.stem)
        except FileExistsError:
            return self._fail(f"{path.name} already exists there. Choose another name.", self.name)
        except OSError as exc:
            return self._fail(f"Couldn't create it: {exc.strerror or exc}", self.name)
        self.path, self.password = str(path), self.new.text()
        return True


class ChangeMasterDialog(MessageBoxBase):
    """Change the master password and/or key file. Asks for the current password first, the new one
    twice, and shows how strong it is. The result is in `password` / `keyfile`."""

    def __init__(self, parent, db):
        super().__init__(parent)
        self.db = db
        self.password = None
        self.keyfile = db.kp.keyfile or ""
        self.viewLayout.setSpacing(8)
        self.viewLayout.addWidget(SubtitleLabel("Change master password"))
        self.viewLayout.addWidget(caption(
            "This changes what opens this database, everywhere you use it: KeePassXC and your other devices "
            "will need the new password too. A backup that still opens with the current password is kept."))
        self.current = PasswordLineEdit()
        self.current.setPlaceholderText("Current master password")
        self.new = PasswordLineEdit()
        self.new.setPlaceholderText("New master password")
        self.repeat = PasswordLineEdit()
        self.repeat.setPlaceholderText("New master password again")
        for line in (self.current, self.new, self.repeat):
            line.setClearButtonEnabled(False)
            self.viewLayout.addWidget(line)
            line.returnPressed.connect(self.yesButton.click)
        self.new.textChanged.connect(self._update_strength)
        self.strength_bar, self.strength_label = strength_row(self)

        keys = QHBoxLayout()
        self.key_label = caption("")
        keys.addWidget(self.key_label, 1)
        choose = TransparentPushButton(FIF.FOLDER, "Choose key file…")
        choose.clicked.connect(self._choose_keyfile)
        keys.addWidget(choose)
        self.remove_key = TransparentPushButton(FIF.REMOVE, "No key file")
        self.remove_key.clicked.connect(lambda: self._set_keyfile(""))
        keys.addWidget(self.remove_key)
        self.viewLayout.addLayout(keys)
        self.error = caption("")
        self.error.setStyleSheet("color: #d13438;")
        self.error.hide()
        self.viewLayout.addWidget(self.error)
        self._set_keyfile(self.keyfile)
        self._update_strength()
        self.yesButton.setText("Change password")
        self.cancelButton.setText("Cancel")
        self.widget.setMinimumWidth(520)
        QTimer.singleShot(0, self.current.setFocus)

    def _set_keyfile(self, path):
        self.keyfile = path
        self.key_label.setText(f"Key file: {Path(path).name}" if path else "No key file (password only)")
        self.remove_key.setVisible(bool(path))

    def _choose_keyfile(self):
        start = str(Path(self.keyfile).parent) if self.keyfile else str(Path(self.db.path).parent)
        path = ask_path(self, "Choose key file", start)
        if path:
            self._set_keyfile(path)

    def _update_strength(self):
        show_strength(self.strength_bar, self.strength_label, self.new.text())

    def _fail(self, text, focus):
        self.error.setText(text)
        self.error.show()
        focus.setFocus()
        focus.selectAll()
        return False

    def validate(self):
        if not hmac.compare_digest((self.current.text() or "").encode(), (self.db.kp.password or "").encode()):
            return self._fail("That isn't the current master password.", self.current)
        if not self.new.text() and not self.keyfile:
            return self._fail("Choose a new password (or a key file).", self.new)
        if self.new.text() != self.repeat.text():
            return self._fail("The two new passwords don't match.", self.repeat)
        if self.new.text() == self.current.text() and self.keyfile == (self.db.kp.keyfile or ""):
            return self._fail("That's the same as the current password.", self.new)
        if self.keyfile and not Path(self.keyfile).is_file():
            return self._fail("The key file can't be found.", self.new)
        self.password = self.new.text()
        return True


class FindIconsDialog(MessageBoxBase):
    """Finds the website and icon for entries that have no website, from their names (see
    sitefinder.py): a grid of guesses to tick or correct. Apply leaves the changes in `ops`."""

    USE, ENTRY, SITE, ICON, STATUS = range(5)
    result = Signal(int, int, object, object)  # row, request number, domain, PNG (from worker threads)

    def __init__(self, parent, entries):
        import sitefinder  # loaded only when this (occasional) tool is opened
        super().__init__(parent)
        self.entries = entries
        self.ops = []
        self._requests = [0] * len(entries)  # newest request per row; older answers are ignored
        self._typed = set()  # rows whose website the user typed: never replaced by a new guess
        self._pending = 0
        self._filling = False
        self._pool = ThreadPoolExecutor(8)
        self.result.connect(self._on_result)

        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(SubtitleLabel("Find site icons"))
        self.viewLayout.addWidget(caption(
            "For entries without a website, Vault guesses the site from the entry's name and gets its icon. "
            "Untick any that are wrong, or type the right website, then Apply."))
        top = QHBoxLayout()
        top.addWidget(BodyLabel("Country"))
        self.country = ComboBox()
        self.country.addItems(list(sitefinder.COUNTRIES))
        saved = setting("icon_country", sitefinder.DEFAULT_COUNTRY)
        self.country.setCurrentText(saved if saved in sitefinder.COUNTRIES else sitefinder.DEFAULT_COUNTRY)
        self.country.currentTextChanged.connect(self._country_changed)
        top.addWidget(self.country)
        top.addStretch(1)
        self.progress = caption("")
        top.addWidget(self.progress)
        self.viewLayout.addLayout(top)

        self.table = TableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Use", "Entry", "Suggested website", "Icon", ""])
        self.table.setRowCount(len(entries))
        self.table.verticalHeader().hide()
        self.table.setWordWrap(False)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setIconSize(QSize(20, 20))
        header = self.table.horizontalHeader()
        for col, width in ((self.USE, 56), (self.ENTRY, 260), (self.SITE, 260), (self.ICON, 56)):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        header.setStretchLastSection(True)
        self._filling = True
        for row, e in enumerate(entries):
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            use.setCheckState(Qt.Unchecked)
            name = QTableWidgetItem(e["title"])
            name.setFlags(Qt.ItemIsEnabled)
            name.setToolTip(" › ".join(e["path"]) or "Root")
            site = QTableWidgetItem("")
            site.setToolTip("Type or correct the website, e.g. bbc.co.uk")
            for col, item in ((self.USE, use), (self.ENTRY, name), (self.SITE, site)):
                self.table.setItem(row, col, item)
            for col in (self.ICON, self.STATUS):
                item = QTableWidgetItem("")
                item.setFlags(Qt.ItemIsEnabled)
                self.table.setItem(row, col, item)
        self._filling = False
        self.table.itemChanged.connect(self._item_changed)
        self.viewLayout.addWidget(self.table, 1)

        self.fill_url = CheckBox("Also fill in the Website field of the entries you tick")
        self.fill_url.setChecked(setting("icon_fill_url", True))
        self.fill_url.toggled.connect(lambda on: settings.setValue("icon_fill_url", on))
        self.viewLayout.addWidget(self.fill_url)
        self.yesButton.setText("Apply")
        self.cancelButton.setText("Close")
        self.widget.setMinimumSize(min(900, int(parent.width() * 0.9)), int(parent.height() * 0.8))
        QTimer.singleShot(0, self.search)

    # ---- searching
    def _country_changed(self, country):
        settings.setValue("icon_country", country)
        self.search()

    def search(self):
        """Guesses every row's website from its name (again), for the chosen country."""
        import sitefinder
        country = self.country.currentText()
        ddg = setting("icons_duckduckgo", False)
        for row, e in enumerate(self.entries):
            if row not in self._typed:
                self._request(row, "Searching…", lambda title=e["title"]: sitefinder.find(title, country, ddg))

    def _request(self, row, status, job):
        self._requests[row] += 1
        number = self._requests[row]
        self._set_status(row, status)
        self._pending += 1
        self._update_progress()

        def run():
            try:
                domain, png = job()
            except Exception:
                domain, png = None, None
            self.result.emit(row, number, domain, png)  # delivered on the GUI thread
        self._pool.submit(run)

    def _on_result(self, row, number, domain, png):
        self._pending -= 1
        self._update_progress()
        if number != self._requests[row]:
            return  # superseded (country changed, or the website was edited meanwhile)
        self._filling = True
        if domain:
            self.table.item(row, self.SITE).setText(domain)
        icon_item = self.table.item(row, self.ICON)
        icon_item.setData(Qt.UserRole, png)
        pixmap = QPixmap()
        icon_item.setIcon(QIcon(pixmap) if png and pixmap.loadFromData(png) else QIcon())
        self.table.item(row, self.USE).setCheckState(Qt.Checked if png else Qt.Unchecked)
        self._filling = False
        self._set_status(row, "Found" if png else "No match: type the website")

    def _item_changed(self, item):
        if self._filling or item.column() != self.SITE:
            return
        import sitefinder
        typed = item.text().strip()
        if typed:
            self._typed.add(item.row())
        else:
            self._typed.discard(item.row())  # cleared: guess this one again next time
        ddg = setting("icons_duckduckgo", False)
        self._filling = True
        self.table.item(item.row(), self.ICON).setData(Qt.UserRole, None)
        self.table.item(item.row(), self.ICON).setIcon(QIcon())
        self.table.item(item.row(), self.USE).setCheckState(Qt.Unchecked)
        self._filling = False
        if typed:
            self._request(item.row(), "Checking…", lambda: sitefinder.icon_for(typed, ddg))
        else:
            self._set_status(item.row(), "")

    def _set_status(self, row, text):
        self.table.item(row, self.STATUS).setText(text)

    def _update_progress(self):
        self.progress.setText(f"Searching… {self._pending} left" if self._pending else
                              f"{sum(1 for r in range(self.table.rowCount()) if self._icon(r))} of "
                              f"{len(self.entries)} found")

    def _icon(self, row):
        return self.table.item(row, self.ICON).data(Qt.UserRole)

    # ---- applying
    def validate(self):
        fill = self.fill_url.isChecked()
        for row, e in enumerate(self.entries):
            png = self._icon(row)
            host = favicon.site_host(self.table.item(row, self.SITE).text())
            if self.table.item(row, self.USE).checkState() != Qt.Checked or not png or not host:
                continue
            self.ops.append(Op("set_icon", e["uuid"], icon=png, icon_name=host, title=e["title"]))
            if fill and not e["url"]:
                self.ops.append(Op("update", e["uuid"], fields={"url": f"https://{host}"},
                                   base_mtime=e["base_mtime"], base_version=store.base_version(e), title=e["title"]))
        return True

    def done(self, code):
        self._pool.shutdown(wait=False, cancel_futures=True)  # stop searching when the dialog closes
        super().done(code)


class ConflictDialog(MessageBoxBase):
    """Asks what to do when an entry was changed or deleted elsewhere. `choice` is set to
    "mine", "theirs" or "both"."""

    def __init__(self, parent, conflict):
        super().__init__(parent)
        self.choice = "theirs"
        name = conflict.op.title or "An entry"
        self.viewLayout.addWidget(SubtitleLabel("Changed in two places"))
        if conflict.reason == "changed":
            text = (f"“{name}” was changed by another device or app after you started editing it.\n\n"
                    "Keep mine: your version is saved; theirs is kept in the entry's history.\n"
                    "Keep theirs: your edit is discarded.\n"
                    "Keep both: your version is saved as a separate copy.")
            mine, theirs = "Keep mine", "Keep theirs"
        else:
            text = (f"“{name}” was deleted by another device or app after you started editing it.\n\n"
                    "Restore it with your changes, or leave it deleted?")
            mine, theirs = "Restore with my changes", "Leave it deleted"
        body = BodyLabel(text)
        body.setWordWrap(True)
        self.viewLayout.addWidget(body)
        self.yesButton.setText(mine)
        self.cancelButton.setText(theirs)
        if conflict.reason == "changed":
            both = PushButton("Keep both")
            both.clicked.connect(self._both)
            self.buttonLayout.insertWidget(1, both, 1, Qt.AlignVCenter)
        self.widget.setMinimumWidth(520)

    def validate(self):
        self.choice = "mine"
        return True

    def _both(self):
        self.choice = "both"
        self.accept()


class SaveController(QObject):
    """Auto-saves edits, merges changes made elsewhere, and reloads when the file changes.

    Edits are applied to the open database straight away and saved after a short pause.
    `unsaved` holds edits not yet on disk, so they can be re-applied if the file turns out
    to have been changed by another device or app in the meantime.
    """

    status = Signal(str)
    reloaded = Signal()  # the snapshot was rebuilt from a changed file

    SAVE_DELAY_MS = 1500

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.db = None
        self.unsaved = []
        self.queued = []  # (ops, label, undoable, force) batches made while a save is running
        self.undo_stack = []
        self.busy = False  # a save or reload is running
        self.failed = False
        self.last_backup = 0.0
        self.flush_callbacks = []
        self.last_stat = None
        self.save_timer = QTimer(self, singleShot=True, interval=self.SAVE_DELAY_MS, timeout=self.save_now)
        self.retry_timer = QTimer(self, singleShot=True, interval=15000, timeout=self.save_now)
        self.poll_timer = QTimer(self, interval=4000, timeout=self.check_external)

    def attach(self, db):
        self.db = db
        self.unsaved, self.queued, self.flush_callbacks = [], [], []
        self.undo_stack = []  # (label, inverse ops) for this session
        self.own = {}  # the modified times our own edits produced (see store.apply_op): not conflicts
        self.busy = self.failed = False
        self.last_backup = 0.0
        self.last_stat = self._stat()
        self.poll_timer.start()
        self.status.emit("All changes saved" if db.writable else "Read-only")

    def pause(self, paused):
        """Minimised: stop checking the file every few seconds; check once on restore instead."""
        if paused:
            self.poll_timer.stop()
        elif self.db is not None:
            self.poll_timer.start()
            QTimer.singleShot(0, self.check_external)

    def detach(self):
        self.save_timer.stop()
        self.retry_timer.stop()
        self.poll_timer.stop()
        self.db = None
        self.undo_stack = []  # holds old values (passwords), so drop it when locking
        self.own = {}

    @property
    def pending(self):
        return bool(self.unsaved or self.queued or self.busy)

    def _stat(self):
        try:
            st = os.stat(self.db.path)
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None

    # ---- edits

    def submit(self, op, label=None, undoable=True):
        self.submit_many([op], label or op.title, undoable)

    def submit_many(self, ops, label="", undoable=True, force=False):
        """Applies several edits as one step (one snapshot rebuild, one undo step)."""
        if not ops:
            return
        if self.busy:
            self.queued.append((ops, label, undoable, force))
            self.status.emit("Saving…")
            return
        self._apply_batch(ops, label, undoable, force)

    def _apply_batch(self, ops, label, undoable, force):
        kp = self.db.kp
        inverses = []
        for op in ops:
            inverse = store.inverse_op(kp, op) if undoable else None
            conflict = store.apply_op(kp, op, force=force, own=self.own)
            if conflict is None:
                self.unsaved.append(op)
                inverses.append(inverse)
                continue
            # The entry changed elsewhere since the editor was opened (e.g. brought in by a reload).
            for resolved in self._resolve(conflict):
                if resolved is conflict.op:  # "keep mine": don't ask again about this entry's other edits
                    store.seen_theirs(kp, resolved, self.own)
                inverses.append(store.inverse_op(kp, resolved) if undoable else None)
                store.apply_op(kp, resolved, force=True, own=self.own)
                self.unsaved.append(resolved)
        inverses = [i for i in reversed(inverses) if i]
        if undoable and inverses:
            self.undo_stack.append((label, inverses))
            del self.undo_stack[:-50]
        self.db.build_snapshot()
        self.reloaded.emit()
        self.status.emit("Unsaved changes")
        self.save_timer.start()

    def undo(self):
        """Undoes the most recent change made in this session. Returns its label, or None."""
        if not self.undo_stack or self.db is None:
            return None
        label, inverses = self.undo_stack.pop()
        self.submit_many(inverses, label, undoable=False, force=True)
        return label

    def _resolve(self, conflict):
        """Asks the user; returns the operations to apply (with force=True)."""
        dialog = ConflictDialog(self.window, conflict)
        dialog.exec()
        if dialog.choice == "mine":
            return [conflict.op]
        if dialog.choice == "both":
            return [store.keep_both_op(conflict.op)]
        return []

    # ---- saving

    def save_now(self):
        if self.busy or not self.unsaved or self.db is None:
            return
        self.busy = True
        self.status.emit("Saving…")
        backup = time.time() - self.last_backup > store.BACKUP_INTERVAL
        db = self.db
        run_in_background(self, lambda: store.save_database(db.kp, db.path, db.digest, backup=backup),
                          lambda result, error: self._saved(db, result, error, backup))

    def _saved(self, db, new_digest, error, backup):
        if db is not self.db:
            return
        if isinstance(error, store.FileChanged):
            self._merge(error.data)
            return
        self.busy = False
        if error:
            self.failed = True
            self.status.emit("Couldn't save — will retry")
            InfoBar.error("Couldn't save your changes", f"{error}\nVault will keep trying.", orient=Qt.Vertical,
                          isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=8000, parent=self.window)
            if self.flush_callbacks:
                self._ask_flush_failed(error)
            else:
                self.retry_timer.start()
            return
        db.digest = new_digest
        release_after_work()
        if backup:
            self.last_backup = time.time()
            self._warn_if_no_backup()
        self.unsaved.clear()
        self.failed = False
        self.last_stat = self._stat()
        queued, self.queued = self.queued, []
        for batch in queued:
            self._apply_batch(*batch)
        if not self.unsaved:
            self.status.emit("All changes saved")
            callbacks, self.flush_callbacks = self.flush_callbacks, []
            for callback in callbacks:
                callback()
        elif self.flush_callbacks:
            self.save_now()

    def _warn_if_no_backup(self):
        """Saved, but the backup before it couldn't be written: said once per session."""
        if store.backup_error is None or getattr(self, "_warned_no_backup", False):
            return
        self._warned_no_backup = True
        InfoBar.warning("Saved, but without a backup",
                        f"Vault couldn't write its backups folder ({store.backup_error}). Your changes are "
                        "saved. To keep backups, move Vault to a folder you can write to.",
                        orient=Qt.Vertical, isClosable=True, position=InfoBarPosition.TOP_RIGHT,
                        duration=-1, parent=self.window)

    def _merge(self, data):
        """The file changed elsewhere: reload it and re-apply our unsaved edits on top."""
        self.status.emit("Merging changes from another device…")
        db = self.db
        run_in_background(self, lambda: store.open_kp(data, db.kp.password, db.kp.keyfile),
                          lambda fresh, error: self._merged(db, data, fresh, error))

    def _merged(self, db, data, fresh, error):
        if db is not self.db:
            return
        self.busy = False
        if error:
            self._saved(db, None, error, False)
            return
        replayed = []
        for op in self.unsaved:
            conflict = store.apply_op(fresh, op, own=self.own)  # (our earlier edits re-applied here aren't conflicts)
            if conflict is None:
                replayed.append(op)
            else:
                for resolved in self._resolve(conflict):
                    if resolved is conflict.op:  # "keep mine": don't ask again about this entry's other edits
                        store.seen_theirs(fresh, resolved, self.own)
                    store.apply_op(fresh, resolved, force=True, own=self.own)
                    replayed.append(resolved)
        db.replace_kp(fresh, data)
        release_after_work()
        self.unsaved = replayed
        self.last_stat = self._stat()
        self.reloaded.emit()
        InfoBar.info("Merged", "The database had been changed elsewhere; your edits were added on top.",
                     orient=Qt.Horizontal, isClosable=True, position=InfoBarPosition.TOP_RIGHT,
                     duration=4000, parent=self.window)
        if self.unsaved:
            self.save_now()
        else:
            self._saved(db, db.digest, None, False)

    def change_credentials(self, password, keyfile, done):
        """A new master password / key file. Saved on its own once other edits are saved, always with a
        backup of the file as it was (which still opens with the old password). If the save fails, the
        old password stays. Calls done(error or None)."""
        def start():
            db = self.db
            if db is None or self.unsaved:
                done(RuntimeError("Your other changes couldn't be saved first."))
                return
            old = store.set_credentials(db.kp, password, keyfile)
            self.busy = True
            self.save_timer.stop()
            self.status.emit("Saving…")
            run_in_background(self, lambda: store.save_database(db.kp, db.path, db.digest, backup=True),
                              lambda new_digest, error: finished(db, old, new_digest, error))

        def finished(db, old, new_digest, error):
            self.busy = False
            if error:
                store.restore_credentials(db.kp, old)
                if isinstance(error, store.FileChanged):
                    error = RuntimeError("The database was just changed on another device. "
                                         "Vault will load those changes; then try again.")
                    QTimer.singleShot(0, lambda: self.check_external(manual=False))
            else:
                db.digest = new_digest
                self.last_backup = time.time()
                self.last_stat = self._stat()
                self._warn_if_no_backup()
            self.status.emit("All changes saved")
            queued, self.queued = self.queued, []
            for batch in queued:
                self._apply_batch(*batch)
            done(error)

        self.flush(start)

    def flush(self, callback):
        """Calls `callback` once everything is saved (immediately if nothing is pending)."""
        if not self.pending or self.db is None:
            callback()
            return
        self.flush_callbacks.append(callback)
        self.save_timer.stop()
        self.save_now()

    def _ask_flush_failed(self, error):
        box = MessageBox("Couldn't save your changes",
                         f"{error}\n\nTry again, or continue and lose the unsaved changes?", self.window)
        box.yesButton.setText("Try again")
        box.cancelButton.setText("Continue without saving")
        if box.exec():
            self.save_now()
        else:
            self.unsaved, self.queued = [], []
            callbacks, self.flush_callbacks = self.flush_callbacks, []
            for callback in callbacks:
                callback()

    # ---- changes made elsewhere

    def check_external(self, manual=False):
        """Reloads the database if another device or app changed the file. Runs every few seconds;
        `manual` (the Check for changes button / F5) checks even if the file looks untouched."""
        if self.db is None:
            return
        if self.pending:
            if manual:  # saving detects outside changes and merges them with ours
                self.save_timer.stop()
                self.save_now()
                self._info("Checking for changes", "Saving your edits; anything changed elsewhere is merged in.")
            return
        stat = self._stat()
        if stat is None:
            if manual:
                self._info("Can't read the file", "The database file isn't available right now. Is Google "
                           "Drive running?", warning=True)
            return
        if stat == self.last_stat and not manual:
            return
        self.last_stat = stat
        db = self.db
        self.busy = True

        def load():
            data = Path(db.path).read_bytes()
            if store.digest(data) == db.digest:
                return None
            return data, store.open_kp(data, db.kp.password, db.kp.keyfile)

        run_in_background(self, load, lambda result, error: self._external_loaded(db, result, error, manual))

    def _info(self, title, text, warning=False):
        (InfoBar.warning if warning else InfoBar.info)(
            title, text, orient=Qt.Horizontal, isClosable=True, position=InfoBarPosition.TOP_RIGHT,
            duration=3000, parent=self.window)

    def _external_loaded(self, db, result, error, manual=False):
        self.busy = False
        if db is not self.db or error or result is None:
            if manual and db is self.db:
                if error:
                    self._info("Couldn't check for changes", str(error), warning=True)
                else:
                    self._info("Up to date", "No changes have been made elsewhere.")
            if self.db is not None:
                self._after_load()
            return
        data, fresh = result
        db.replace_kp(fresh, data)
        release_after_work()
        self.reloaded.emit()
        self.status.emit(f"Updated from elsewhere at {datetime.now():%H:%M}")
        self._info("Updated", "Loaded changes made by another device or app.")
        self._after_load()

    def _after_load(self):
        """After checking the file: the edits made meanwhile, then whoever was waiting for everything to
        be saved (Lock, closing): with nothing to save they'd otherwise wait for a save that never comes."""
        queued, self.queued = self.queued, []
        for batch in queued:
            self._apply_batch(*batch)
        if self.unsaved:
            if self.flush_callbacks:
                self.save_timer.stop()
                self.save_now()
            return
        callbacks, self.flush_callbacks = self.flush_callbacks, []
        for callback in callbacks:
            callback()


# ---------------------------------------------------------------- other screens

ISSUE_COLORS = {"weak": "#d13438", "reused": "#ca5010", "empty": "#8764b8", "expired": "#c239b3", "old": "#0f6cbd"}


class HealthCard(CardWidget):
    def __init__(self, issue, parent=None):
        super().__init__(parent)
        self.issue = issue
        self.setFixedHeight(84)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(0)
        self.count = TitleLabel("–")
        self.count.setTextColor(QColor(ISSUE_COLORS[issue]), QColor(ISSUE_COLORS[issue]).lighter(150))
        layout.addWidget(self.count)
        layout.addWidget(caption(health.ISSUES[issue][0]))

    def set_selected(self, on):
        self.setProperty("selected", on)
        self.setStyleSheet(f"HealthCard {{ border: 2px solid {ISSUE_COLORS[self.issue]}; border-radius: 6px; }}"
                           if on else "")


class HealthView(QWidget):
    """Password health report: weak, reused, empty, expired and old passwords."""

    COLUMNS = ["Problem", "Title", "Username", "Folder", "Details"]
    updated = Signal()  # a check finished (or the database closed): the score and labels can change

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("view-health")
        self.db = None
        self.issues = []
        self._by_entry, self.checked = {}, False
        # Measure password strength (weak passwords) in every check, from unlocking on. (Waiting until
        # Password health was opened saved no memory once a few entries had been looked at.)
        self.strength = True
        self.full = False  # the last check included strength
        self._strengths = {}  # {password: bits} until locked, so checks after an edit are quick
        self.filter = None
        self.dirty = True
        # After unlocking or an edit, checked a little later (zxcvbn takes a moment for big databases)
        self.check_timer = QTimer(self, singleShot=True, interval=1500, timeout=self.refresh)
        root = QVBoxLayout(self)
        root.setContentsMargins(36, 28, 36, 28)
        root.setSpacing(14)

        head = QHBoxLayout()
        back = TransparentToolButton(FIF.LEFT_ARROW)  # it's opened from Settings
        back.setToolTip("Back to Settings")
        back.clicked.connect(self._back)
        head.addWidget(back, 0, Qt.AlignTop)
        head.addSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(TitleLabel("Password health"))
        self.subtitle = caption("Entries in the Recycle Bin and Backup folders aren't checked. "
                                "Double-click an entry to fix it.")
        titles.addWidget(self.subtitle)
        head.addLayout(titles, 1)
        refresh = PushButton(FIF.SYNC, "Check again")
        refresh.clicked.connect(self.refresh)
        head.addWidget(refresh, 0, Qt.AlignVCenter)
        root.addLayout(head)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.cards = {}
        for issue in health.ISSUES:
            card = HealthCard(issue)
            card.clicked.connect(lambda i=issue: self._toggle_filter(i))
            self.cards[issue] = card
            cards.addWidget(card)
        root.addLayout(cards)

        self.table = TableWidget()
        self.table.setColumnCount(len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setDefaultSectionSize(36)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        for col, width in enumerate((210, 220, 200, 170)):
            self.table.setColumnWidth(col, width)
        self.table.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self._dbl = CellDoubleClick(self.table, self._open)
        root.addWidget(self.table, 1)
        self.empty = BodyLabel("")
        self.empty.setAlignment(Qt.AlignCenter)
        root.addWidget(self.empty)

    def set_db(self, db):
        self.db = db
        self.dirty = True
        if db is None:
            self.issues = []
            self._by_entry, self.checked, self.full = {}, False, False
            self._strengths = {}  # new dict: a check still running keeps its own (and then drops it)
            self.check_timer.stop()
            self._show()
            self.updated.emit()
        elif self.isVisible():
            self.refresh()
        else:  # for the score and the password labels: soon, in the background
            self.check_timer.start()
            if not self.checked:
                self.updated.emit()  # "Checking…"

    def showEvent(self, event):
        super().showEvent(event)
        if self.dirty and self.db is not None:
            self.refresh()

    def refresh(self):
        if self.db is None:
            return
        self.dirty = False
        self.check_timer.stop()
        entries = list(self.db.entries)
        self.empty.setText("Checking passwords…")
        db, cache, strength = self.db, self._strengths, self.strength
        run_in_background(self, lambda: health.report(entries, strength_cache=cache, strength=strength),
                          lambda issues, error: self._done(db, issues, error, strength))

    def _done(self, db, issues, error, strength=True):
        if db is not self.db:  # locked or reloaded meanwhile
            return
        if error:
            self.empty.setText(f"Couldn't check passwords: {error}")
            return
        self.issues = issues or []
        self._by_entry = {}
        for issue in self.issues:
            self._by_entry.setdefault(issue["entry"]["uuid"], {})[issue["issue"]] = (
                issue["detail"] or health.ISSUES[issue["issue"]][0])
        self.checked, self.full = True, strength
        # Every password's strength is remembered (until locked): the checker's word lists can go
        generator.unload_strength_checker()
        self._show()
        self.updated.emit()

    def problems(self, uuid):
        """An entry's problems as {issue: detail} ({} if none), or None until a check has run. Before
        Password health has been opened, weak passwords aren't included (see `full`)."""
        return self._by_entry.get(uuid, {}) if self.checked else None

    def score(self):
        """(0-100, entries to fix), or None until password strength has been measured (Password health
        opened). Passwords that are only old don't lower the score; weak, reused, missing and expired do."""
        if not self.full or self.db is None:
            return None
        live = [e for e in self.db.entries if not e["in_bin"] and not e["backup"]]
        to_fix = {i["entry"]["uuid"] for i in self.issues if i["issue"] != "old"}
        return (round(100 * (len(live) - len(to_fix)) / len(live)) if live else 100), len(to_fix)

    def _back(self):
        """Back to Settings, scrolled to the Password health card this was opened from."""
        settings_view = self.window().settings_view
        self.window().switchTo(settings_view)
        QTimer.singleShot(0, lambda: settings_view.ensureWidgetVisible(settings_view.health_card, 0, 40))

    def _toggle_filter(self, issue):
        self.filter = None if self.filter == issue else issue
        self._show()

    def _show(self):
        counts = health.summary(self.issues)
        for issue, card in self.cards.items():
            card.count.setText(str(counts[issue]))
            card.set_selected(self.filter == issue)
        rows = [i for i in self.issues if self.filter in (None, i["issue"])]
        self.table.setRowCount(len(rows))
        self.rows = rows
        for r, issue in enumerate(rows):
            e = issue["entry"]
            values = [health.ISSUES[issue["issue"]][0], e["title"], e["username"], e["folder"], issue["detail"]]
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                if c == 0:
                    item.setForeground(QColor(ISSUE_COLORS[issue["issue"]]))
                self.table.setItem(r, c, item)
        if self.db is None:
            self.empty.setText("")
        elif not self.issues:
            self.empty.setText("No problems found. 🎉")
        else:
            self.empty.setText("")

    def _open(self, index):
        """Edits the entry right here, so the list of problems stays on screen."""
        if not 0 <= index.row() < len(self.rows) or self.db is None:
            return
        uuid = self.rows[index.row()]["entry"]["uuid"]
        if not self.db.writable:
            self.window().show_entry(uuid)
            return
        e = next((x for x in self.db.entries if x["uuid"] == uuid), None)
        if e is None:
            return
        editor = EntryEditor(self.window(), self.db, entry=e)
        if editor.exec() and editor.op:
            self.window().saver.submit(editor.op, f"Edit of “{e['title']}”")
            if "url" in editor.op.fields:
                self.window().vault._auto_icon(editor.op)
            if self.dirty:
                self.refresh()


class SettingsView(ScrollArea):
    def __init__(self, on_colorize, on_density, on_fetch_missing, on_refresh_icons, on_quick_unlock, on_idle_minutes,
                 on_list_text, on_find_icons, on_check_updates, parent=None):
        super().__init__(parent)
        self.setObjectName("view-settings")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # it fits the width (long texts wrap)
        self.enableTransparentBackground()
        self.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        page = QWidget(objectName="settingsPage")
        page.setStyleSheet("QWidget#settingsPage { background: transparent; }")  # not its tooltips (black)
        self.setWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(36, 28, 36, 36)
        root.setSpacing(14)
        root.addWidget(TitleLabel("Settings"))

        themes = ComboBox()
        for name in THEMES:
            themes.addItem(name, theme_swatch(name))
        themes.setCurrentText(theme_name())
        themes.currentTextChanged.connect(self._set_theme)
        system = "macOS's" if sys.platform == "darwin" else "Windows'"
        root.addWidget(self._row("Theme", f"Colours for the whole app. System follows {system} light or dark mode.",
                                 themes))
        self.list_text = ComboBox()
        self.list_text.addItems([f"{size}%" for size in LIST_TEXT_SIZES])
        self.list_text.setCurrentText(f"{list_text_size()}%")
        self.list_text.currentTextChanged.connect(lambda text: (on_list_text(int(text.rstrip("%"))),
                                                                self._preview_list_text(int(text.rstrip("%")))))
        row = self._row(
            "List text size", shortcut_text("Text size of the entry list, folders and notes. Quickest: Ctrl + mouse wheel "
                                   "over the list (Ctrl+0 for normal)."), self.list_text)
        # A sample entry row at the chosen size, so the change shows here too.
        preview = QHBoxLayout()
        preview.setContentsMargins(0, 6, 0, 0)
        preview.setSpacing(18)
        preview.addWidget(caption("Preview:"))
        self.preview_title = BodyLabel("GitHub")
        self.preview_user, self.preview_pass = BodyLabel("alice@example.com"), BodyLabel("•" * 8)
        for label in (self.preview_title, self.preview_user, self.preview_pass):
            preview.addWidget(label)
        preview.addStretch(1)
        row.layout().itemAt(0).layout().addLayout(preview)
        self._preview_list_text(list_text_size())
        root.addWidget(row)
        clipboard = ComboBox()
        clipboard.addItems(list(CLIPBOARD_CHOICES))
        clipboard.setCurrentText(duration_text(clipboard_seconds()))
        clipboard.currentTextChanged.connect(lambda name: settings.setValue("clipboard_seconds", CLIPBOARD_CHOICES[name]))
        root.addWidget(self._row(
            "Clear clipboard after", "How long copied usernames, passwords and 2FA codes stay on the clipboard "
            "before Vault wipes them.", clipboard))
        root.addWidget(self._row(
            "Minimise after copying", "Copying a username or password from the list (its buttons, "
            "double-clicking an entry for the password, or with the details below the list, double-clicking "
            "its username or password) gets Vault out of the way, ready to paste. Off: Vault stays open.",
            self._bool_switch("minimise_on_copy")))
        idle = ComboBox()
        idle.addItems(list(IDLE_LOCK_CHOICES))
        idle.setCurrentText(next(k for k, v in IDLE_LOCK_CHOICES.items() if v == idle_lock_minutes()))
        idle.currentTextChanged.connect(lambda name: (settings.setValue("lock_idle_minutes", IDLE_LOCK_CHOICES[name]),
                                                      on_idle_minutes(IDLE_LOCK_CHOICES[name])))
        root.addWidget(self._row(
            "Lock when not used", "Lock the database after this long without keyboard or mouse use in Vault "
            "(also while it's minimised).", idle))
        lock_keys = "Control-Command-Q" if sys.platform == "darwin" else "Windows+L"
        root.addWidget(self._row(
            "Lock with the computer", f"Also lock the moment you lock the computer ({lock_keys}, or the screen "
            "saver asking for your password), switch user, or the computer goes to sleep.",
            self._bool_switch("lock_with_system")))
        verifier = quickunlock.get_verifier()
        if verifier:
            root.addWidget(self._row(
                f"Unlock with {verifier.label}",
                f"After you've unlocked with your master password, unlock again with {verifier.label} until "
                "you quit Vault. Your master password is never saved.",
                self._bool_switch("quick_unlock", on_quick_unlock)))
        root.addWidget(self._row(
            "Show passwords when unlocked",
            "Start with passwords shown (the eye in the title bar on) each time you open or unlock the "
            "database. Off: they start hidden. Locking always hides them.",
            self._bool_switch("show_passwords_on_open", default=False)))
        root.addWidget(self._row(
            "Colour-code passwords",
            "When shown, colour uppercase, lowercase, digits and symbols differently.",
            self._bool_switch("color_passwords", on_colorize)))
        density = ComboBox()
        density.addItems(list(CARD_DENSITIES))
        density.setCurrentText(setting("row_density", "Comfortable"))
        density.currentTextChanged.connect(lambda name: settings.setValue("row_density", name))
        density.currentTextChanged.connect(on_density)
        root.addWidget(self._row("Row density", "How tightly entries are packed in the list.", density))
        root.addWidget(self._row("Striped list", "Shade every other entry in the list, to follow a row by eye.",
                                 self._bool_switch("list_stripes", lambda on: self.window().vault.set_stripes(on))))
        root.addWidget(self._row(
            "Clear search when a folder is clicked",
            "Clicking a folder in the sidebar while search results show clears the search and shows that "
            "folder. Off: the search results stay until you clear the search.",
            self._bool_switch("clear_search_on_folder")))

        root.addSpacing(8)
        root.addWidget(SubtitleLabel("Database"))
        change = PushButton(AppIcon("lock"), "Change…")
        change.clicked.connect(lambda: self.window().change_master_password())
        root.addWidget(self._row(
            "Master password", "Change the password (or key file) that opens the open database. A backup that "
            "opens with the old password is kept.", change))

        root.addSpacing(8)
        root.addWidget(SubtitleLabel("Site icons"))
        root.addWidget(self._row(
            "Download icons automatically",
            "Get the website's icon when you add an entry or change its website. Icons are saved in the "
            "database, so KeePass and KeePassXC show them too.",
            self._bool_switch("icons_auto")))
        root.addWidget(self._row(
            "Use DuckDuckGo as a fallback",
            "Icons come straight from each website. If a site has none, ask DuckDuckGo's icon service "
            "(this tells DuckDuckGo which site you're looking up).",
            self._bool_switch("icons_duckduckgo", default=False)))
        buttons = QWidget()
        b = QHBoxLayout(buttons)
        b.setContentsMargins(0, 0, 0, 0)
        missing = PushButton(icon("DOWNLOAD", "GLOBE"), "Download missing icons")
        missing.clicked.connect(on_fetch_missing)
        b.addWidget(missing)
        refresh = PushButton(FIF.SYNC, "Refresh all icons")
        refresh.clicked.connect(on_refresh_icons)
        b.addWidget(refresh)
        root.addWidget(self._row("Update icons", "For entries that have a website address. Refreshing picks up "
                                 "sites that have changed their icon.", buttons))
        finder = PushButton(FIF.SEARCH, "Find icons by name…")
        finder.clicked.connect(on_find_icons)
        root.addWidget(self._row(
            "Entries without a website", "Guess each entry's website from its name (e.g. “British Gas” → "
            "britishgas.co.uk) and get its icon. You check every guess before anything changes.", finder))
        # Password health's score; click for the full report (MainWindow connects it)
        root.addSpacing(8)
        root.addWidget(SubtitleLabel("Password health"))
        self.health_card = HealthButton()
        self.health_card.setCheckable(False)
        self.health_card.setToolTip("Open the full report: weak, reused, missing and expired passwords")
        self.health_card.setCursor(Qt.PointingHandCursor)
        root.addWidget(self.health_card)
        # Updates: only when asked (docs/decisions/0001-updates-on-request.md)
        root.addSpacing(8)
        root.addWidget(SubtitleLabel("Updates"))
        self.check_updates = PushButton(FIF.SYNC, "Check for updates")
        self.check_updates.clicked.connect(on_check_updates)
        root.addWidget(self._row(
            f"Vault {VERSION}", "Vault never checks or updates by itself. This asks GitHub once whether there's a "
            "newer version; nothing is downloaded until you choose Update now.", self.check_updates))
        root.addStretch(1)
        root.addWidget(caption(f"Vault {VERSION}"), 0, Qt.AlignRight)

    def show_list_text_size(self, size):
        """Keeps the choice in step when the size is changed with Ctrl+wheel or the shortcuts."""
        self.list_text.blockSignals(True)
        self.list_text.setCurrentText(f"{size}%")
        self.list_text.blockSignals(False)
        self._preview_list_text(size)

    def _preview_list_text(self, size):
        """The sample entry row, in the same fonts the entry list uses at this size."""
        k = size / 100
        for label in (self.preview_title, self.preview_user):
            label.setFont(getFont(round(13 * k)))
        mono = QFont(MONO_FAMILY)
        mono.setPixelSize(round(14 * k))
        self.preview_pass.setFont(mono)

    def _set_theme(self, name):
        settings.setValue("theme", name)
        apply_theme(name, self.window())

    @staticmethod
    def _bool_switch(key, on_change=None, default=True):
        sw = SwitchButton()
        sw.setChecked(setting(key, default))
        sw.checkedChanged.connect(lambda on: settings.setValue(key, on))
        if on_change:
            sw.checkedChanged.connect(on_change)
        return sw

    @staticmethod
    def _row(title, desc, control):
        card = SimpleCardWidget()
        layout = QHBoxLayout(card)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(BodyLabel(title))
        # Wrapped to the window's width (one long line made the page wider than the window, and the
        # switches and choices went off its right edge)
        detail = caption(desc)
        detail.setWordWrap(True)
        detail.setMinimumWidth(1)
        text.addWidget(detail)
        layout.addLayout(text, 1)
        layout.addWidget(control, 0, Qt.AlignVCenter)
        return card


class UnlockDialog(MessageBoxBase):
    """Asks for the database file, master password and optional key file, then opens it.
    With Quick Unlock (`quick`, from earlier this session), an empty password means "use Touch ID /
    Windows Hello" instead."""

    def __init__(self, parent, quick=None):
        super().__init__(parent)
        self.db = None
        self.path = setting("last_file", "")
        self.keyfile = setting("last_keyfile", "")
        self.password = None  # the password that worked, for Quick Unlock next time
        self.quick = quick
        self.quick_failed = False
        self.verifier = quickunlock.get_verifier() if quick else None
        self._worker = None

        # A lock screen across the whole window (the window's own background, the padlock and name
        # above the fields), rather than a box over a darkened copy of the window
        mode, _accent, background = THEMES.get(theme_name(), THEMES["System"])
        self.setMaskColor(QColor(background or DEFAULT_BACKGROUNDS[isDarkTheme()]))
        self.widget.setGraphicsEffect(None)
        self.widget.setStyleSheet("QFrame#centerWidget { background: transparent; border: none; }")
        self.buttonGroup.setStyleSheet("QFrame#buttonGroup { background: transparent; border: none; }")
        self.viewLayout.setSpacing(10)
        badge = QLabel()
        badge.setPixmap(self._padlock(72))
        self.viewLayout.addWidget(badge, 0, Qt.AlignHCenter)
        name = TitleLabel("Vault")
        self.viewLayout.addWidget(name, 0, Qt.AlignHCenter)
        self.viewLayout.addSpacing(10)

        # Just the database's name, the password and Unlock; choosing another file, making a new one
        # or using a key file are small links underneath.
        self.file_label = caption("")
        self.file_label.setAlignment(Qt.AlignCenter)
        self.viewLayout.addWidget(self.file_label)

        self.pw = PasswordLineEdit()
        self.pw.setPlaceholderText("Master password")
        self.pw.returnPressed.connect(self.yesButton.click)
        self.pw.textChanged.connect(self._update_button)
        self.viewLayout.addWidget(self.pw)

        key_row = QHBoxLayout()  # only while a key file is chosen
        key_row.addStretch(1)
        self.key_label = caption("")
        key_row.addWidget(self.key_label)
        self.key_clear = TransparentToolButton(FIF.CLOSE)
        self.key_clear.setFixedSize(24, 24)
        self.key_clear.setIconSize(QSize(10, 10))
        self.key_clear.setToolTip("Don't use a key file")
        self.key_clear.clicked.connect(lambda: self._set_keyfile(""))
        key_row.addWidget(self.key_clear)
        key_row.addStretch(1)
        self.viewLayout.addLayout(key_row)

        self.error = CaptionLabel("")
        self.error.setTextColor("#d13438", "#ff99a4")
        self.error.setWordWrap(True)
        self.error.setAlignment(Qt.AlignCenter)
        self.error.hide()
        self.viewLayout.addWidget(self.error)

        links = QHBoxLayout()
        links.setSpacing(2)
        links.addStretch(1)
        choose = self._link("Open another…", "Open a different KeePass database file", self._choose_file)
        self.new_btn = self._link("New database…", "Create a new, empty database", self._new_database)
        key_btn = self._link("Key file…", "Unlock with a key file as well as (or instead of) the password",
                             self._choose_keyfile)
        for link in (choose, self.new_btn, key_btn):
            links.addWidget(link)
        links.addStretch(1)
        self.links = links

        self.yesButton.setText("Unlock")
        self.cancelButton.setText("Quit")
        self.cancelButton.hide()  # closing the window quits; the screen needs only Unlock
        self.vBoxLayout.addLayout(self.links)  # under the Unlock button
        self.vBoxLayout.addSpacing(12)
        self.widget.setMinimumWidth(420)
        self.widget.setMaximumWidth(420)
        self._set_path(self.path if self.path and Path(self.path).exists() else "")
        self._set_keyfile(self.keyfile if self.keyfile and Path(self.keyfile).exists() else "")
        self.pw.setFocus()

    @staticmethod
    def _link(text, tip, on_click):
        """A small, quiet text button for the lock screen's less-used choices."""
        link = HyperlinkButton(url="", text=text)
        link.setToolTip(tip)
        link.clicked.connect(on_click)
        font = link.font()
        font.setPixelSize(12)
        link.setFont(font)
        return link

    def _padlock(self, size):
        """Vault's padlock on an accent-coloured rounded square: white on the light theme's deeper accent,
        black on the dark theme's bright one."""
        ratio = self.devicePixelRatioF()
        picture = QPixmap(round(size * ratio), round(size * ratio))
        picture.fill(Qt.transparent)
        picture.setDevicePixelRatio(ratio)
        p = QPainter(picture)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(themeColor()))
        p.drawRoundedRect(QRectF(0, 0, size, size), size / 4.2, size / 4.2)
        s = round(size * 0.5)
        QIcon(AppIcon("lock").path(Theme.LIGHT if isDarkTheme() else Theme.DARK)).paint(
            p, QRect((size - s) // 2, (size - s) // 2, s, s))
        p.end()
        return picture

    def _quick_ready(self):
        return bool(self.quick and self.verifier and self.quick.matches(self.path, self.keyfile))

    def _update_button(self):
        if self._worker is None:
            quick = self._quick_ready() and not self.pw.text()
            self.yesButton.setText(f"Unlock with {self.verifier.label}" if quick else "Unlock")

    def _start_dir(self, current):
        if current:
            return str(Path(current).parent)
        return str(google_drive_folder() or Path.home())

    def _set_path(self, path):
        self.path = path
        self.file_label.setText(Path(path).name if path else "No database yet: choose one, or make a new one")
        self.file_label.setToolTip(path)
        self._update_button()

    def _set_keyfile(self, path):
        self.keyfile = path
        self.key_label.setText(f"Key file: {Path(path).name}" if path else "")
        self.key_label.setToolTip(path)
        self.key_label.setVisible(bool(path))
        self.key_clear.setVisible(bool(path))
        self._update_button()

    def _choose_file(self):
        path = ask_path(self, "Open KeePass database", self._start_dir(self.path),
                        "KeePass databases (*.kdbx *.k);;All files (*)")
        if path:
            self._set_path(path)
            self.pw.setFocus()

    def _new_database(self):
        """Creates a database, then opens it straight away."""
        dialog = NewDatabaseDialog(self.window(), self._start_dir(self.path))
        if dialog.exec() and dialog.path:
            self._set_path(dialog.path)
            self._set_keyfile("")
            self.pw.setText(dialog.password)
            dialog.password = None
            self.yesButton.click()

    def _choose_keyfile(self):
        path = ask_path(self, "Choose key file", self._start_dir(self.keyfile or self.path))
        if path:
            self._set_keyfile(path)

    def _show_error(self, text):
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def validate(self):
        """Starts unlocking in the background; the dialog closes itself when it succeeds."""
        if self._worker is not None:
            return False
        if not self.path:
            self._show_error("Choose your database file first.")
            return False
        if not self.pw.text() and self._quick_ready():
            self._start_quick()
            return False
        if not self.pw.text() and not self.keyfile:
            self._show_error("Enter your master password.")
            return False
        self._unlock(self.pw.text())
        return False

    def _start_quick(self):
        """Asks Touch ID / Windows Hello, then unlocks with the password kept from earlier."""
        self._show_error("")
        self.yesButton.setEnabled(False)
        self.yesButton.setText(f"Waiting for {self.verifier.name}…")
        pending = self.verifier.verify(int(self.window().winId()), "unlock your database")
        self._worker = pending  # blocks a second attempt meanwhile

        def poll():
            outcome = pending.result()
            if outcome is None:
                QTimer.singleShot(100, poll)
                return
            self._worker = None
            approved, message = outcome
            if approved:
                self._unlock(self.quick.password(), quick=True, derived_key=self.quick.derived_key())
            else:
                self.yesButton.setEnabled(True)
                self._update_button()
                self._show_error(message)
                self.pw.setFocus()

        poll()

    def _unlock(self, password, quick=False, derived_key=None):
        self._show_error("")
        self.yesButton.setEnabled(False)
        self.yesButton.setText("Unlocking…")
        result = {}

        def work(path=self.path, password=password, keyfile=self.keyfile):
            from pykeepass.exceptions import CredentialsError, HeaderChecksumError, PayloadChecksumError
            try:
                result["db"] = Database(path, password, keyfile, derived_key=derived_key)
            except CredentialsError:
                result["error"] = "Wrong password or key file."
            except (HeaderChecksumError, PayloadChecksumError):
                result["error"] = "The database file is damaged or isn't a KeePass file."
            except FileNotFoundError:
                result["error"] = "The database file can't be found. Is Google Drive running?"
            except Exception as exc:  # show anything unexpected rather than crash
                result["error"] = f"Couldn't open the database: {exc}"

        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()
        self._poll(result, password, quick)

    def _poll(self, result, password, quick):
        if self._worker.is_alive():
            QTimer.singleShot(50, lambda: self._poll(result, password, quick))
            return
        self._worker = None
        self.yesButton.setEnabled(True)
        if "db" in result:
            self.db = result["db"]
            self.password = password
            self.pw.clear()
            settings.setValue("last_file", self.path)
            settings.setValue("last_keyfile", self.keyfile)
            self.accept()
            return
        if quick and result["error"].startswith("Wrong password"):
            # The master password was changed elsewhere (e.g. in KeePassXC): forget the old one.
            self.quick, self.quick_failed = None, True
            result["error"] = "The master password has changed. Enter the new one to unlock."
        self._update_button()
        self._show_error(result["error"])
        self.pw.selectAll()
        self.pw.setFocus()


class IdleWatcher(QObject):
    """Calls `on_idle` after a period with no keyboard or mouse input anywhere in the app.
    Only while armed (unlocked) and set to a time: otherwise there's no timer and no input watching."""

    INPUT_EVENTS = {QEvent.KeyPress, QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.Wheel}

    def __init__(self, minutes, on_idle):
        super().__init__()
        self.timer = QTimer(self, singleShot=True, timeout=on_idle)
        self.armed = self.watching = False
        self.set_minutes(minutes)

    def set_minutes(self, minutes):
        """0 = never."""
        self.minutes = minutes
        self.timer.setInterval(max(minutes, 0) * 60_000)
        self._update()

    def arm(self, armed):
        """True once unlocked, False when locked: there's nothing to lock until the database is open."""
        self.armed = armed
        self._update()

    def _update(self):
        on = self.armed and self.minutes > 0
        if on != self.watching:
            app = QApplication.instance()
            app.installEventFilter(self) if on else app.removeEventFilter(self)
            self.watching = on
        self.timer.start() if on else self.timer.stop()

    def eventFilter(self, obj, event):
        if event.type() in self.INPUT_EVENTS:
            self.timer.start()
        return False


class PrivacyCover(QWidget):
    """Covers the whole window with a plain screen (padlock + "Vault") so that pictures the system
    takes of the window, such as macOS's minimise animation and Dock thumbnail, or Windows' taskbar
    previews, don't show any passwords."""

    def __init__(self, window):
        super().__init__(window)
        self.hide()

    def show_over(self):
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()

    def paintEvent(self, _event):
        p = QPainter(self)
        self.draw(p, self.rect())

    @staticmethod
    def draw(p, rect):
        p.setRenderHint(QPainter.Antialiasing)
        mode, _, background = THEMES.get(theme_name(), THEMES["System"])
        p.fillRect(rect, QColor(background or DEFAULT_BACKGROUNDS[1 if isDarkTheme() else 0]))
        size = 96
        c = rect.center()
        QIcon(str(RESOURCE_DIR / "icons" / "vault.png")).paint(p, QRect(c.x() - size // 2, c.y() - size, size, size))
        p.setPen(QColor("#ffffff" if isDarkTheme() else "#1f1f1f"))
        font = getFont(28, QFont.DemiBold)
        p.setFont(font)
        p.drawText(QRect(0, c.y() + 12, rect.width(), 44), Qt.AlignHCenter | Qt.AlignTop, "Vault")

    @classmethod
    def image(cls, size, ratio=1.0):
        """The cover as a picture, `size` in window units, `ratio` device pixels per unit."""
        img = QImage(round(size.width() * ratio), round(size.height() * ratio), QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(ratio)
        p = QPainter(img)
        cls.draw(p, QRect(0, 0, size.width(), size.height()))
        p.end()
        return img


class SideButton(QAbstractButton):
    """A sidebar row below the folders (New entry, Settings): highlighted, like a folder row, while its
    page shows."""

    def __init__(self, fluent_icon, text, parent=None, checkable=True):
        super().__init__(parent)
        self.fluent_icon = fluent_icon
        self.setText(text)
        self.setCheckable(checkable)
        self.setFont(getFont(14))
        self.setFixedHeight(36)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.NoFocus)

    def event(self, e):
        if e.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self.update()
        return super().event(e)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        c = 255 if isDarkTheme() else 0
        r = QRectF(self.rect()).adjusted(4, 2, -4, -2)
        if self.isChecked() or self.underMouse():
            p.setBrush(QColor(c, c, c, 15 if self.isChecked() else 9))
            p.drawRoundedRect(r, 5, 5)
        if self.isChecked():
            p.setBrush(QColor(themeColor()))
            p.drawRoundedRect(QRectF(r.x(), r.y() + r.height() * 0.27, 3, r.height() * 0.46), 1.5, 1.5)
        s = 16
        self.fluent_icon.render(p, QRect(int(r.x()) + 14, (self.height() - s) // 2, s, s))
        p.setPen(QColor(Qt.white if c else Qt.black))
        p.setFont(self.font())
        p.drawText(r.adjusted(44, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, self.text())


class HealthButton(QAbstractButton):
    """The sidebar's Password health card: a ring with the score, and how many entries need fixing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.score, self.to_fix, self.open = None, 0, False
        self.setCheckable(True)
        self.setFixedHeight(64)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip("Weak, reused, missing and expired passwords")

    def event(self, e):
        if e.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self.update()
        return super().event(e)

    def set_score(self, result, open_db):
        """result: (score 0-100, entries to fix) or None while checking (or locked)."""
        self.score, self.to_fix = result if result else (None, 0)
        self.open = open_db
        self.update()

    @staticmethod
    def rating(score):
        if score >= 90:
            return "Excellent", QColor("#107c10"), QColor("#6ccb5f")
        if score >= 75:
            return "Good", QColor(themeColor()), QColor(themeColor())
        if score >= 50:
            return "Fair", QColor("#ca5010"), QColor("#f7894a")
        return "Needs work", QColor("#d13438"), QColor("#ff99a4")

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dark = isDarkTheme()
        c = 255 if dark else 0
        r = QRectF(self.rect()).adjusted(4.5, 1.5, -4.5, -1.5)
        p.setBrush(QColor(255, 255, 255, (16 if self.underMouse() else 10) if dark else (230 if self.underMouse() else 170)))
        p.setPen(QPen(QColor(themeColor()) if self.isChecked() else QColor(c, c, c, 24), 1.2))
        p.drawRoundedRect(r, 8, 8)

        ring = QRectF(r.x() + 12, r.center().y() - 17, 34, 34)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(c, c, c, 28), 4))
        p.drawEllipse(ring)
        if self.score is not None:
            label, light, dark_color = self.rating(self.score)
            pen = QPen(dark_color if dark else light, 4)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(ring, 90 * 16, -round(360 * 16 * self.score / 100))
            font = getFont(12, QFont.DemiBold)
            p.setFont(font)
            p.setPen(QColor(Qt.white if dark else Qt.black))
            p.drawText(ring, Qt.AlignCenter, str(self.score))
            if self.to_fix:
                detail = f"{label} · {self.to_fix} to fix"
            else:
                detail = f"{label} · nothing to fix"
        else:
            detail = "Checking…" if self.open else ""
        if not self.isCheckable():  # in Settings: a chevron, as it opens the full report
            s = 14
            FIF.CHEVRON_RIGHT_MED.render(p, QRect(int(r.right()) - s - 14, int(r.center().y()) - s // 2, s, s))
        x = ring.right() + 12
        p.setPen(QColor(Qt.white if dark else Qt.black))
        p.setFont(getFont(14, QFont.DemiBold))
        p.drawText(QRectF(x, r.y() + 11, r.right() - x - 6, 20), Qt.AlignLeft | Qt.AlignVCenter, "Password health")
        p.setPen(QColor("#a3a9af" if dark else "#5c656d"))
        p.setFont(getFont(12))
        p.drawText(QRectF(x, r.y() + 32, r.right() - x - 6, 18), Qt.AlignLeft | Qt.AlignVCenter, detail)


class Sidebar(QWidget):
    """The window's left column: All entries, Favourites and the folders, then New entry. (Settings, with
    Password health in it, is a button in the title bar.)"""

    def __init__(self, window):
        super().__init__(window)
        self.main = window
        vault = window.vault
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 56, 6, 12)  # below the title bar
        layout.setSpacing(2)
        layout.addWidget(vault.tree, 1)
        layout.addSpacing(8)
        layout.addWidget(vault.new_btn)
        window.stackedWidget.currentChanged.connect(self.update_selection)
        self.setFixedWidth(250)

    def update_selection(self, *_):
        page = self.main.stackedWidget.currentWidget()
        self.main.settings_btn.setChecked(page in (self.main.settings_view, self.main.health))
        self.main.vault.folder_delegate.inactive = page is not self.main.vault
        self.main.vault.tree.viewport().update()

    def fit(self):
        """Wide enough for the longest folder name and its count (between 230 and 340 px)."""
        tree = self.main.vault.tree
        if not tree.topLevelItemCount():
            return
        margins = self.layout().contentsMargins()
        wanted = tree.sizeHintForColumn(0) + 36 + margins.left() + margins.right()
        self.setFixedWidth(max(230, min(340, wanted)))


class MainWindow(FluentWindow):
    COVER_DELAY_MS = 150  # time for the covered frame to reach the screen before minimising
    LATE_TRIMS_MS = (35_000, 65_000)  # light memory trims after minimising, once idle worker threads have exited
    _locked = True  # see the `locked` property

    def __init__(self):
        use_system_ui_font()  # before any widget asks for a font
        super().__init__()
        if sys.platform == "darwin":
            self._use_mac_window_controls()
        self.stackedWidget.setAnimationEnabled(False)  # switch pages instantly (no 0.25 s slide)
        # Clicking minimise gave it the keyboard focus, so after restoring, typing went nowhere
        # (not into the password box, search or list): the title bar's buttons never take it.
        for button in self.titleBar.findChildren(QAbstractButton):
            button.setFocusPolicy(Qt.NoFocus)
        self.privacy_cover = PrivacyCover(self)
        # Light trims once minimised (Windows): idle worker threads exit by themselves, Qt's image threads 30 s
        # after the last repaint and Windows' own about 60 s in, and each exit pages every loaded DLL back in
        # (the working set crept from 1.5 to 10 MB). One after each, then nothing; restoring cancels them.
        # Not on macOS: no such thread clean-up there.
        self.late_trim = QTimer(self, singleShot=True)
        self.late_trim.timeout.connect(self._late_trim)
        self._late_trims_left = []
        self.setWindowTitle("Vault")
        self.setWindowTitle("Vault")
        self.resize(1360, 800)
        self.locked = True
        self._copied = None
        self.quick = None  # quickunlock.Sealed: the master password, encrypted in memory, until Vault quits
        self._live_resize = False  # Windows: dragging the left edge (see nativeEvent)
        self._unlock_when_restored = False  # locked while minimised: ask for the password when reopened

        self.vault = VaultView()
        self.addSubInterface(self.vault, FIF.HOME, "Vault")
        self.navigationInterface.addItem(
            routeKey="lock", icon=AppIcon("lock"), text="Lock",
            onClick=self.lock, selectable=False, position=NavigationItemPosition.BOTTOM)
        self.health = HealthView()
        self.addSubInterface(self.health, icon("HEART", "CERTIFICATE"), "Password health")
        self.settings_view = SettingsView(on_colorize=self.vault.set_colorize, on_density=self.vault.set_density,
                                          on_fetch_missing=lambda: self.fetch_icons(missing_only=True),
                                          on_refresh_icons=lambda: self.fetch_icons(missing_only=False),
                                          on_quick_unlock=self._set_quick_unlock,
                                          on_idle_minutes=lambda minutes: self.idle.set_minutes(minutes),
                                          on_list_text=self.vault.set_list_text_size,
                                          on_find_icons=self.find_icons_by_name,
                                          on_check_updates=self.check_for_updates)
        self.addSubInterface(self.settings_view, FIF.SETTING, "Settings", NavigationItemPosition.BOTTOM)
        self.vault.listTextChanged.connect(self.settings_view.show_list_text_size)
        # The sidebar (folders, Password health, Settings) instead of the UI library's icon strip,
        # and the search box and lock button in the title bar
        self.navigationInterface.hide()
        self.sidebar = Sidebar(self)
        self.hBoxLayout.insertWidget(0, self.sidebar)
        self._setup_title_bar()
        self.health.updated.connect(self._on_health_checked)
        for keys, action in (("Ctrl+F", self.vault.focus_search), ("Ctrl+K", self.vault.focus_search),
                             ("Ctrl+N", self.vault.new_entry), ("Ctrl+Z", self.vault.undo),
                             ("F5", self.vault.check_for_changes), ("Ctrl+L", self.lock)):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.WindowShortcut)
            shortcut.activated.connect(lambda action=action: self._unlocked_shortcut(action))
        self.icons = IconFetcher(self)
        self.idle = IdleWatcher(idle_lock_minutes(), self._on_idle)
        # Lock with the computer (locking, sleep, switching user); see systemlock.py.
        self._system_lock_watch = systemlock.watch(int(self.winId()), lambda: QTimer.singleShot(0, self._on_system_lock))
        self._taskbar_padlock(True)  # starts locked
        self.saver = SaveController(self)
        self.saver.status.connect(self.vault.set_save_status)
        self.saver.reloaded.connect(self._on_reloaded)
        self._closing = False
        self._updating = False  # a check or an update is running
        if sys.platform == "darwin":  # Vault > Check for Updates… (macOS puts it in the app menu)
            from PySide6.QtGui import QAction
            from PySide6.QtWidgets import QMenuBar
            self._menu_bar = QMenuBar()  # no parent: macOS's own menu bar
            check = QAction("Check for Updates…", self)
            check.setMenuRole(QAction.MenuRole.ApplicationSpecificRole)
            check.triggered.connect(self.check_for_updates)
            self._menu_bar.addMenu("Vault").addAction(check)

        # Window size and position (including maximised) are remembered.
        geometry = settings.value("window_geometry")
        if geometry is None or not self.restoreGeometry(geometry):
            screen = QApplication.primaryScreen().availableGeometry()
            self.move(screen.center() - self.rect().center())
        QApplication.instance().aboutToQuit.connect(self.save_geometry)

        # Full screen: Control-Command-F on macOS (like the green button), F11 on Windows.
        self._was_maximized = False
        full_screen = QShortcut(self)
        full_screen.setKeys(QKeySequence.StandardKey.FullScreen)
        full_screen.setContext(Qt.WindowShortcut)
        full_screen.activated.connect(self.toggle_full_screen)

    def _setup_title_bar(self):
        """The search box, centred in the title bar, and a lock button by the window buttons. Both
        hide while Vault is locked (the title bar stays above the unlock screen)."""
        bar = self.titleBar
        search = self.vault.search
        search.setMinimumWidth(220)
        search.setMaximumWidth(520)
        search.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        i = bar.hBoxLayout.indexOf(bar.titleLabel) + 1
        bar.hBoxLayout.insertStretch(i, 1)
        bar.hBoxLayout.insertWidget(i + 1, search, 0, Qt.AlignVCenter)
        # Settings (with Password health in it): a second click goes back to the list
        self.settings_btn = TransparentToggleToolButton(FIF.SETTING)
        self.settings_btn.setToolTip("Settings and Password health")
        self.settings_btn.setFocusPolicy(Qt.NoFocus)
        self.settings_btn.clicked.connect(lambda: self.switchTo(
            self.vault if self.stackedWidget.currentWidget() in (self.settings_view, self.health)
            else self.settings_view))
        self.settings_view.health_card.clicked.connect(lambda: self.switchTo(self.health))
        self.lock_btn = TransparentToolButton(AppIcon("lock"))
        self.lock_btn.setToolTip(shortcut_text("Lock (Ctrl+L)"))
        self.lock_btn.setFocusPolicy(Qt.NoFocus)
        self.lock_btn.clicked.connect(self.lock)
        right = bar.hBoxLayout.count() - 1  # before the window buttons
        for i, button in enumerate((self.vault.reveal, self.vault.check_btn, self.settings_btn, self.lock_btn)):
            button.setFocusPolicy(Qt.NoFocus)
            bar.hBoxLayout.insertWidget(right + 2 * i, button, 0, Qt.AlignVCenter)
            bar.hBoxLayout.insertSpacing(right + 2 * i + 1, 10 if button is self.lock_btn else 2)
        if sys.platform != "darwin":
            bar.hBoxLayout.setContentsMargins(16, 0, 0, 0)
        # Searching from Password health or Settings shows the list again
        search.textChanged.connect(lambda text: text and self.vault._show_page())
        self.locked = self.locked  # hides them for now

    @property
    def locked(self):
        return self._locked

    @locked.setter
    def locked(self, value):
        self._locked = value
        if hasattr(self, "lock_btn"):  # the search box and the title bar's buttons only while unlocked
            for part in (self.vault.search, self.vault.reveal, self.vault.check_btn, self.settings_btn,
                         self.lock_btn):
                part.setVisible(not value)

    def _unlocked_shortcut(self, action):
        """Window-wide shortcuts work only while unlocked, and not behind an open dialog."""
        if not self.locked and QApplication.activeModalWidget() is None:
            action()

    def _on_health_checked(self):
        self.settings_view.health_card.set_score(self.health.score(), self.health.db is not None)
        self.vault.notes.update_chip()
        self.vault.cards.schedule()  # the problems marked on the cards

    def toggle_full_screen(self):
        if self.isFullScreen():
            self.showMaximized() if self._was_maximized else self.showNormal()
        else:
            self._was_maximized = self.isMaximized()
            self.save_geometry()
            self.showFullScreen()

    def _use_mac_window_controls(self):
        """macOS: the native traffic-light buttons at the top left, like every Mac app, instead of the
        Windows-style buttons the UI library draws on the right."""
        try:
            self.setSystemTitleBarButtonVisible(True)
        except Exception:  # keep the drawn buttons rather than have none
            return
        bar = self.titleBar
        for button in (bar.minBtn, bar.maxBtn, bar.closeBtn):
            button.hide()
        bar.iconLabel.hide()  # Mac windows don't show an icon in the title bar
        # A taller title bar, like Finder's and Safari's, via an empty (invisible) toolbar: macOS then
        # places the traffic lights lower and further in by itself. Moving them by hand instead left
        # macOS's hover area (which shows ×, −, +) where they had been, so from below the symbols
        # appeared late.
        try:
            import AppKit
            import objc
            window = objc.objc_object(c_void_p=int(self.winId())).window()
            toolbar = AppKit.NSToolbar.alloc().initWithIdentifier_("VaultTitleBar")
            toolbar.setShowsBaselineSeparator_(False)
            window.setToolbar_(toolbar)
            window.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnifiedCompact)
            self._native_traffic_lights = True
        except Exception:  # fall back to placing them by hand (systemTitleBarRect)
            self._native_traffic_lights = False
        # The traffic lights take the top-left 74 px (see systemTitleBarRect) and are centred 20 px
        # down: start the title after them and centre it on their row.
        bar.hBoxLayout.setContentsMargins(92, 0, 0, 8)
        # The sidebar's Back arrow sat where the traffic lights go; Vault doesn't need page history.
        self.navigationInterface.setReturnButtonVisible(False)
        self.navigationInterface.panel.vBoxLayout.setContentsMargins(0, 34, 0, 5)

    def _updateSystemButtonRect(self):
        """macOS: the UI library moves the traffic lights on every repaint; with the toolbar (see
        _use_mac_window_controls) macOS places them itself, so leave them be."""
        if not getattr(self, "_native_traffic_lights", False):
            super()._updateSystemButtonRect()

    def systemTitleBarRect(self, size):
        """macOS: where the traffic lights go. FluentWindow puts them at the top right, like Windows'
        buttons; Mac apps with a tall title bar (Finder, Safari) have them at the top left with the close
        button 20 px in, level with the title. The library centres the minimise button in this rect;
        6 px down from the top edge, so they don't crowd it (centred 20 px down in the 48 px title bar)."""
        return QRect(0, 0 if self.isFullScreen() else 6, 94, size.height())

    # ---- hiding contents when minimised

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            # Minimised (most of the time): nothing ticks. Restored: catch up straight away.
            self.vault.notes.pause(self.isMinimized())
            self.vault.cards.sync_tick()
            if not self.locked:
                self.saver.pause(self.isMinimized())
            if self.isMinimized():
                # Unlocked, no cover: macOS says "minimised" before its animation, which would show it.
                if self.locked:
                    self.privacy_cover.show_over()
                QTimer.singleShot(1500, lambda: self.isMinimized() and trim_memory())
                if sys.platform == "win32":
                    self._late_trims_left = list(self.LATE_TRIMS_MS)
                    self.late_trim.start(self._late_trims_left[0])
            else:
                self.late_trim.stop()
                if self.privacy_cover.isVisible():
                    if getattr(self, "_unlock_when_restored", False):
                        QTimer.singleShot(self.COVER_DELAY_MS, self._uncover)  # until the unlock screen is up
                    else:
                        self.privacy_cover.hide()  # it's only needed while minimised: no flash of it on restore
            if not self.isMinimized() and getattr(self, "_unlock_when_restored", False):
                self._unlock_when_restored = False
                QTimer.singleShot(self.COVER_DELAY_MS, self._show_unlock)

    def _late_trim(self):
        """One of the light trims after minimising; then the next, if any (the delays count from minimising)."""
        if not self.isMinimized():
            return
        trim_memory(light=True)
        done = self._late_trims_left.pop(0)
        if self._late_trims_left:
            self.late_trim.start(self._late_trims_left[0] - done)

    def _uncover(self):
        if not self.isMinimized():
            self.privacy_cover.hide()

    def _taskbar_padlock(self, on):
        """While locked, the taskbar thumbnail and its hover preview (Windows) or the minimised window in
        the Dock (macOS) show the padlock screen. Otherwise, after locking while minimised, the system's
        last picture of the window (taken before it locked) would still show the passwords there."""
        if sys.platform == "win32":
            taskbarpreview.set_iconic(int(self.winId()), on)
        elif sys.platform == "darwin":
            import macdock
            macdock.set_padlock(int(self.winId()), PrivacyCover.image(self.size(), 2.0) if on else None)

    def _send_taskbar_picture(self, msg):
        hwnd = int(self.winId())
        if msg.message == taskbarpreview.WM_DWMSENDICONICTHUMBNAIL:
            max_w, max_h = taskbarpreview.thumbnail_limit(msg.lParam)
            image = PrivacyCover.image(self.size()).scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            taskbarpreview.set_thumbnail(hwnd, image)
        else:  # the full-size preview while hovering over the thumbnail
            taskbarpreview.set_live_preview(hwnd, PrivacyCover.image(self.size(), self.devicePixelRatioF()))

    def nativeEvent(self, eventType, message):
        """Windows: smooth resizing from the left or top edge. By default Windows first copies the old
        picture of the window into the resized frame, anchored to the left/top, so while dragging those
        edges the controls jump sideways until Vault redraws. Telling Windows to keep only a 1-pixel
        "valid" area makes it copy nothing, so each frame shows Vault's own redraw."""
        handled, result = super().nativeEvent(eventType, message)
        if sys.platform != "win32":
            return handled, result
        msg = MSG.from_address(int(message))
        live = getattr(self, "_live_resize", None)  # None while the window is still being created
        if msg.message == 0x0214 and msg.wParam in (1, 4, 7) and live is False:
            # WM_SIZING from the left edge or a left corner: hide the right-aligned controls (which
            # would otherwise lag a frame behind and jump) until the drag ends.
            self._set_live_resize(True)
        elif msg.message == 0x0232 and live:  # WM_EXITSIZEMOVE: drag finished
            self._set_live_resize(False)
        elif systemlock.is_lock_message(msg.message, msg.wParam) and live is not None:
            QTimer.singleShot(0, self._on_system_lock)  # Windows locked or going to sleep
        elif msg.message in (taskbarpreview.WM_DWMSENDICONICTHUMBNAIL,
                             taskbarpreview.WM_DWMSENDICONICLIVEPREVIEWBITMAP) and live is not None:
            self._send_taskbar_picture(msg)
            return True, 0
        if handled:
            if msg.message == 0x0083 and msg.wParam:  # WM_NCCALCSIZE, while resizing/moving
                params = cast(msg.lParam, LPNCCALCSIZE_PARAMS).contents
                r = params.rgrc[0]  # the new client area (already adjusted by the library)
                params.rgrc[1] = params.rgrc[2] = RECT(r.left, r.top, r.left + 1, r.top + 1)
                return True, 0x0400  # WVR_VALIDRECTS
        return handled, result

    def _live_resize_widgets(self):
        v, bar = self.vault, self.titleBar
        return [v.search, v.sort_btn, v.reveal, v.check_btn, self.settings_btn, self.lock_btn, bar.minBtn,
                bar.maxBtn, bar.closeBtn]

    def _set_live_resize(self, on):
        self._live_resize = on
        for widget in self._live_resize_widgets():
            policy = widget.sizePolicy()
            policy.setRetainSizeWhenHidden(True)  # keep their space, so nothing else moves
            widget.setSizePolicy(policy)
            widget.setVisible(not on)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # The title bar spans the whole window (the UI library starts it after its icon strip)
        self.titleBar.move(0, 0)
        self.titleBar.resize(self.width(), self.titleBar.height())
        if hasattr(self, "privacy_cover") and self.privacy_cover.isVisible():
            self.privacy_cover.setGeometry(self.rect())
        if sys.platform == "win32" and getattr(self, "locked", False):
            taskbarpreview.invalidate(int(self.winId()))  # the thumbnail's shape follows the window's

    # ---- updates on request (updater.py; docs/decisions/0001-updates-on-request.md)

    def _update_box(self, title, text, yes=None):
        """A message over the window: with `yes`, that button and Later (True if `yes` was chosen)."""
        box = MessageBox(title, text, self)
        if yes:
            box.yesButton.setText(yes)
            box.cancelButton.setText("Later")
        else:
            box.cancelButton.hide()
        return bool(box.exec())

    def check_for_updates(self):
        """One request to GitHub; nothing is downloaded unless Update now is chosen."""
        if self._updating:
            return
        self._updating = True
        self.settings_view.check_updates.setEnabled(False)
        self.settings_view.check_updates.setText("Checking…")
        run_in_background(self, lambda: updater.check(VERSION), self._update_checked)

    def _update_checked(self, found, error):
        self._updating = False
        self.settings_view.check_updates.setEnabled(True)
        self.settings_view.check_updates.setText("Check for updates")
        if error:
            self._update_box("Couldn't check for updates", str(error))
        elif found is None:
            self._update_box(f"You have the newest build (v{VERSION})",
                             "Vault never updates by itself; check again here whenever you like.")
        elif not FROZEN:
            self._update_box(f"{found.tag} is available", "This Vault runs from its source code: update it with git pull.")
        elif self._update_box(f"{found.tag} is available",
                              f"This is v{VERSION}. Update now downloads {found.tag} from GitHub, checks it against "
                              "the fingerprint GitHub publishes for it, installs it and restarts Vault (you'll unlock "
                              "again). Nothing is installed if the check fails.", yes="Update now"):
            self._update_now(found)

    def _update_now(self, found):
        self._updating = True
        bar = InfoBar.info(f"Updating to {found.tag}", "Downloading and checking it…", orient=Qt.Horizontal,
                           isClosable=False, position=InfoBarPosition.TOP_RIGHT, duration=-1, parent=self)

        def work():
            path = updater.download(found)
            if sys.platform == "darwin":
                return updater.install_mac(path, found.tag)  # the new Vault.app, in place of this one
            return updater.unpack(path, found.tag)  # installed by itself once this Vault has quit

        def done(target, error):
            bar.close()
            if error:
                self._updating = False
                self._update_box("Not updated", str(error))
                return
            if not self.locked:
                self.vault.notes.save_notes()
            self.saver.flush(lambda: self._restart_into(target))  # unsaved edits first

        run_in_background(self, work, done)

    def _restart_into(self, target):
        """Hands over to the new Vault (it waits for this one to quit), then quits."""
        try:
            if sys.platform == "darwin":
                updater.relaunch_mac(target)
            else:  # the new build copies itself into this Vault's folder (Windows may ask for permission)
                updater.hand_over(target, updater.running_folder())
        except (updater.UpdateError, OSError) as exc:
            self._updating = False
            self._update_box("Not updated", str(exc))
            return
        self._closing = True
        self.close()
        QApplication.quit()

    def save_geometry(self):
        if not self.isFullScreen():  # next time, open as it was before going full screen
            settings.setValue("window_geometry", self.saveGeometry())

    def _on_reloaded(self):
        self.vault.load(self.saver.db, keep_state=True)
        self.health.set_db(self.saver.db)

    def show_entry(self, uuid, edit=False, own_folder=False):
        """Shows an entry in the main view (clearing the search), optionally editing it: under All
        items, or (`own_folder`, the toolbar's chips) in the folder it's in."""
        self.switchTo(self.vault)
        v = self.vault
        entry = next((e for e in v.db.entries if e["uuid"] == uuid), None)
        item = (v.tree._item_for(entry["folder_id"]) if own_folder and entry and not entry["in_bin"]
                else None)  # (an entry at the top of the database has no folder of its own: All items)
        v.folder = item.data(0, Qt.UserRole) if item else None
        v.tree.setCurrentItem(item or v.tree.topLevelItem(0))
        if item:
            v.tree.scrollToItem(item)  # (opening the folders it's inside)
        v.search.blockSignals(True)
        v.search.clear()
        v.search.blockSignals(False)
        if entry and entry["in_bin"] and v.db.bin_id:  # show the Recycle Bin folder instead
            v.load(v.db, select_uuid=uuid)
        v.refresh(select_uuid=uuid)
        if edit:
            QTimer.singleShot(150, v.edit_entry)

    def fetch_icons(self, missing_only):
        db = self.saver.db
        if db is None or not db.writable:
            return
        entries = [e for e in db.entries if not e["in_bin"] and favicon.site_host(e["url"])
                   and not (missing_only and e["icon"][1])]
        if not entries:
            InfoBar.info("Site icons", "Every entry with a website already has an icon." if missing_only
                         else "No entries have a website address.", orient=Qt.Horizontal, isClosable=True,
                         position=InfoBarPosition.TOP_RIGHT, duration=3000, parent=self)
            return
        self.icons.fetch(entries, "Missing icons download" if missing_only else "Icon refresh")

    def find_icons_by_name(self):
        """Settings → Find icons by name: guesses websites for entries that have none (see FindIconsDialog)."""
        db = self.saver.db
        if db is None or not db.writable:
            InfoBar.info("Find site icons", "Unlock an editable database first.", orient=Qt.Horizontal,
                         isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=3000, parent=self)
            return
        entries = [e for e in db.entries if not e["in_bin"] and e["title"].strip() and not favicon.site_host(e["url"])]
        if not entries:
            InfoBar.info("Find site icons", "Every entry already has a website.", orient=Qt.Horizontal,
                         isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=3000, parent=self)
            return
        dialog = FindIconsDialog(self, entries)
        if dialog.exec() and dialog.ops:
            self.saver.submit_many(dialog.ops, "Find site icons")
            count = sum(op.kind == "set_icon" for op in dialog.ops)
            self.undo_toast(f"Added {count} site icon{'s' if count != 1 else ''}", "From Find site icons.")

    def undo_toast(self, title, detail):
        """A confirmation message with an Undo button."""
        # Build it before showing, so its size includes the Undo button.
        bar = InfoBar(InfoBarIcon.SUCCESS, title, detail, orient=Qt.Horizontal, isClosable=True,
                      duration=8000, position=InfoBarPosition.BOTTOM_RIGHT, parent=self)
        button = TransparentPushButton(FIF.RETURN, "Undo")
        button.clicked.connect(lambda: (self.vault.undo(), bar.close()))
        bar.addWidget(button)
        bar.show()

    def copy_secret(self, text, label, notify=True, used=True):
        """`used`: counts as using the selected entry (Recently used); every copy from the list is of the
        selected entry (its card's buttons select it first). Not for the entry form's own copy buttons."""
        if not text:
            return
        QApplication.clipboard().setMimeData(secret_mime_data(text))
        self._copied = text
        if used:
            self.vault.mark_used()
        seconds = clipboard_seconds()
        if seconds:
            QTimer.singleShot(seconds * 1000, lambda: self._clear_clipboard(text))
        if notify:
            note = f"Clipboard clears in {duration_text(seconds).replace('1 minute', 'a minute')}." if seconds else ""
            InfoBar.success(f"{label} copied", note, orient=Qt.Horizontal, isClosable=True,
                            position=InfoBarPosition.TOP_RIGHT, duration=2000, parent=self)

    def _clear_clipboard(self, text=None):
        """Clears the clipboard if it still holds something we copied."""
        cb = QApplication.clipboard()
        if self._copied and cb.text() == self._copied and (text is None or text == self._copied):
            cb.clear()
            self._copied = None

    def _on_idle(self):
        if not self.locked and idle_lock_minutes() > 0:
            self.lock()

    def _on_system_lock(self):
        """The computer was locked, put to sleep or switched to another user."""
        if not self.locked and setting("lock_with_system", True):
            self.lock()

    def lock(self):
        if self.locked and self.saver.db is None:
            self._show_unlock()
            return
        self.vault.notes.save_notes()  # notes still being typed
        self.saver.flush(self._lock_now)  # save any pending edits first

    def _lock_now(self):
        self.locked = True
        self._taskbar_padlock(True)
        self.idle.arm(False)
        self.saver.detach()
        self.vault.clear()
        QTimer.singleShot(2000, lambda: self.locked and trim_memory())  # the database is gone: give memory back
        self.health.set_db(None)
        self._clear_clipboard()
        self.setWindowTitle("Vault")
        self.switchTo(self.vault)
        if self.isMinimized():
            # Locked while minimised (e.g. after being left alone): stay minimised, and ask for the
            # password when the window is next opened (see changeEvent), covered until then.
            self._unlock_when_restored = True
            self.privacy_cover.show_over()
            return
        self._show_unlock()

    def change_master_password(self):
        db = self.saver.db
        note = lambda title, text: InfoBar.warning(title, text, orient=Qt.Horizontal, isClosable=True,
                                                   position=InfoBarPosition.TOP_RIGHT, duration=5000, parent=self)
        if self.locked or db is None:
            note("Locked", "Unlock the database first.")
            return
        if not db.writable:
            note("Read-only", f"Vault can't change the password of a KDBX {db.version} database.")
            return
        dialog = ChangeMasterDialog(self, db)
        if not dialog.exec():
            return
        password, keyfile = dialog.password, dialog.keyfile
        dialog.password = None

        def done(error):
            if error:
                InfoBar.error("Password not changed", str(error), orient=Qt.Vertical, isClosable=True,
                              position=InfoBarPosition.TOP_RIGHT, duration=-1, parent=self)
                return
            if self.quick is not None:
                self.quick = quickunlock.Sealed(db.path, keyfile, password) if self._quick_unlock_on() else None
            if Path(setting("last_file", "")) == Path(db.path):
                settings.setValue("last_keyfile", keyfile)
            InfoBar.success("Master password changed", "Use the new password from now on, on every device. "
                            "KeePassXC and your phone will ask for it next time.", orient=Qt.Vertical,
                            isClosable=True, position=InfoBarPosition.TOP_RIGHT, duration=8000, parent=self)

        self.saver.change_credentials(password, keyfile, done)

    def _set_quick_unlock(self, on):
        if not on:
            self.quick = None

    def _quick_unlock_on(self):
        return setting("quick_unlock", True) and quickunlock.get_verifier() is not None

    def _show_unlock(self):
        dialog = UnlockDialog(self, quick=self.quick if self._quick_unlock_on() else None)
        # The dialog's dark overlay covers the whole window: keep the title bar above it, so Vault can
        # still be minimised (or maximised, or closed) while it waits for the password.
        QTimer.singleShot(0, self.titleBar.raise_)
        accepted = dialog.exec() and dialog.db
        if dialog.quick_failed:
            self.quick = None
        if accepted and self._quick_unlock_on() and dialog.password is not None:
            self.quick = quickunlock.Sealed(dialog.path, dialog.keyfile, dialog.password,
                                            dialog.db.kp.transformed_key)
        dialog.password = None
        # The dialog is the window's child, so it would otherwise outlive this unlock, still holding the
        # decrypted database: after each lock, one more copy of every password stayed in memory.
        db, dialog.db = dialog.db, None
        dialog.deleteLater()
        if accepted:
            self.vault.load(db)
            self.saver.attach(db)
            self.vault.move_local_pins()
            self.health.set_db(db)
            self.locked = False
            self._taskbar_padlock(False)
            self.idle.arm(True)
            QTimer.singleShot(0, self.vault.focus_search)  # ready to type what you're looking for
            # Once the first password health check (1.5 s in) has run too
            QTimer.singleShot(4000, lambda: not self.locked and release_after_work())
            name = Path(dialog.path).name
            self.setWindowTitle(f"Vault — {name}" if db.writable else f"Vault — {name} (read-only)")
            if not db.writable:
                InfoBar.warning(
                    "Read-only", f"This database uses the older KDBX {db.version} format, which Vault can "
                    "only view. To edit it here, upgrade it to KDBX 4 in KeePassXC's database settings.",
                    orient=Qt.Vertical, isClosable=True, position=InfoBarPosition.TOP_RIGHT,
                    duration=-1, parent=self)
        else:
            self._closing = True
            QApplication.quit()

    def closeEvent(self, event):
        # Save pending edits (and notes still being typed) before closing.
        if not self._closing and not self.locked:
            self.vault.notes.save_notes()
        if not self._closing and self.saver.pending:
            event.ignore()
            self.saver.flush(self._close_now)
            return
        self.save_geometry()
        super().closeEvent(event)

    def _close_now(self):
        self._closing = True
        self.close()


if __name__ == "__main__":
    if FROZEN:  # what an update left: replaced files, an old app, the download
        if sys.platform == "win32":
            updater.remove_leftovers()
        else:
            updater.remove_mac_leftovers()
        threading.Thread(target=updater.clean_downloads, daemon=True).start()
    if sys.platform == "win32":
        # Own taskbar identity, so Windows shows Vault's icon rather than Python's (when run from source).
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Vault.PasswordManager")
    app = QApplication(sys.argv)
    use_system_ui_font()
    # On macOS this is also the Dock icon, so use the version drawn on Apple's icon grid (with its
    # margin and shadow); the edge-to-edge version looks oversized next to other Mac apps.
    app.setWindowIcon(QIcon(str(RESOURCE_DIR / "icons" / ("vault.png" if sys.platform == "darwin" else "vault_app.png"))))
    apply_theme(theme_name())
    window = MainWindow()
    apply_theme(theme_name(), window)
    window.show()
    # Load pykeepass (crypto, Argon2, XML) in the background while the password is being typed.
    threading.Thread(target=lambda: __import__("pykeepass"), daemon=True).start()
    QTimer.singleShot(0, window.lock)
    sys.exit(app.exec())

"""Settings > Updates, with GitHub and the installer stubbed out: nothing is fetched until the button is
pressed; the answers are shown; Later downloads nothing; Update now downloads, installs and restarts."""
import os, sys
from pathlib import Path
import helpers  # repo path; temporary folder, settings and test databases
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

fails = []
def ok(label, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + label + ("" if cond else f"  [{extra}]"), flush=True)
    if not cond: fails.append(label)
def wait(cond, timeout=10):
    import time
    end = time.time() + timeout
    while not cond() and time.time() < end: QTest.qWait(50)
    return cond()

app = QApplication(sys.argv)
import updater
calls = []
updater.fetch_releases = lambda: calls.append("fetch") or "[]"  # (replaced per step below)
import vault
vault.settings = QSettings(str(helpers.WORK / "update_ui.ini"), QSettings.IniFormat)
vault.settings.clear()
w = vault.MainWindow(); w.setMicaEffectEnabled(False); w.resize(1100, 720); w.show(); QTest.qWaitForWindowExposed(w)
w._closing = True
QTest.qWait(500)
ok("opening Vault asks GitHub nothing", calls == [], calls)
ok("Settings has a Check for updates button", w.settings_view.check_updates.text() == "Check for updates")

seen = []
def answer_box(click_yes):
    """Reads the next message box, then presses its first button (yes) or Later."""
    def look():
        boxes = [b for b in w.findChildren(vault.MessageBox) if b.isVisible()]
        if not boxes:
            QTimer.singleShot(50, look); return
        box = boxes[-1]
        seen.append((box.titleLabel.text(), box.contentLabel.text(), box.yesButton.text(), box.cancelButton.isVisible()))
        (box.yesButton if click_yes else box.cancelButton).click()
    QTimer.singleShot(50, look)

def press_check(click_yes=True):
    seen.clear()
    answer_box(click_yes)
    w.settings_view.check_updates.click()
    wait(lambda: seen and not w._updating, 10)

# newest
updater.check = lambda version: None
press_check()
ok("newest: “You have the newest build (v…)”", seen and seen[0][0] == f"You have the newest build (v{vault.VERSION})", seen)
ok("…with one button", seen and not seen[0][3])

# GitHub's error
def rate_limited(version):
    return updater.pick('{"message": "API rate limit exceeded"}', version)
updater.check = rate_limited
press_check()
ok("GitHub's error object: “GitHub said: …”", seen and seen[0][0] == "Couldn't check for updates"
   and seen[0][1] == "GitHub said: API rate limit exceeded", seen)

# newer, then Later: nothing downloaded
newer = updater.Pick("v9.0.0", "https://example.invalid/Vault-v9.0.0-windows.zip", "a" * 64)
updater.check = lambda version: newer
downloads, installs = [], []
updater.download = lambda p: downloads.append(p) or Path("Vault-v9.0.0-windows.zip")
vault.FROZEN = True  # (as Vault.exe)
press_check(click_yes=False)
ok("newer: “v9.0.0 is available” with Update now", seen and seen[0][0] == "v9.0.0 is available"
   and seen[0][2] == "Update now", seen)
ok("Later: nothing downloaded", downloads == [], downloads)

# Update now: download, unpack, hand over to the new build (it installs itself once this Vault quits)
dest = helpers.WORK / "update_ui_install"
updater.unpack = lambda path, tag: Path("new-build")
updater.running_folder = lambda: dest
updater.hand_over = lambda new, d: installs.append((new, d))
quits = []
w.close = lambda: quits.append(1)
press_check(click_yes=True)
wait(lambda: installs, 10)
ok("Update now: downloaded once", downloads == [newer], downloads)
ok("…handed over to the new build, to install into Vault's own folder", installs == [(Path("new-build"), dest)], installs)
ok("…and this Vault closes", quits == [1], quits)

# a download that fails its check: an explanation, nothing installed
installs.clear(); quits.clear()
w._updating = False  # (a real update quits here)
def bad(p):
    raise updater.UpdateError("the download doesn't match GitHub's fingerprint for it")
updater.download = bad
seen.clear()
answer_box(True)
w.settings_view.check_updates.click()
wait(lambda: len(seen) == 1, 10)
answer_box(True)  # the explanation
wait(lambda: len(seen) >= 2 and not w._updating, 10)
ok("fingerprint mismatch: “Not updated”, nothing installed", len(seen) >= 2 and seen[1][0] == "Not updated"
   and "fingerprint" in seen[1][1] and installs == [] and quits == [], seen)
ok("the button works again afterwards", w.settings_view.check_updates.isEnabled() and not w._updating)

print(f"--- {'ALL PASSED' if not fails else str(len(fails)) + ' FAILED'}", flush=True)
sys.stdout.flush(); os._exit(1 if fails else 0)

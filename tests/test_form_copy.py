"""The entry form's copy buttons: a new entry's username and generated password can be copied before it's
saved (e.g. to paste into a site's sign-up form). Temporary settings; the test database isn't saved."""
import os, sys
import helpers  # repo path; temporary folder, settings and test databases
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

s = helpers.WORK
fails = []
def ok(label, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + label + ("" if cond else f"  [{extra}]"), flush=True)
    if not cond: fails.append(label)

app = QApplication(sys.argv)
import vault, store
vault.settings = QSettings(str(s / "form_copy.ini"), QSettings.IniFormat)
vault.settings.clear()
db = store.Database(s / "rt41.kdbx", helpers.PW, "")
w = vault.MainWindow()
w.setMicaEffectEnabled(False)
w.resize(1200, 750); w.show(); QTest.qWaitForWindowExposed(w)
w.vault.load(db); w.locked = False
w._closing = True
recent = lambda: w.vault._saved_uuids("recent_entries")

ed = vault.EntryEditor(w, db)  # a new entry
ed.show(); QTest.qWait(300)
ok("copy buttons next to Username and Password", ed.copy_username.isVisible() and ed.copy_password.isVisible())
ed.username.setText("new-user@example.com")
QTest.mouseClick(ed.copy_username, Qt.LeftButton); QTest.qWait(100)
ok("Copy username: what's typed, before saving", QApplication.clipboard().text() == "new-user@example.com",
   QApplication.clipboard().text())
generated = ed.password.text()
QTest.mouseClick(ed.copy_password, Qt.LeftButton); QTest.qWait(100)
ok("Copy password: the generated password", generated and QApplication.clipboard().text() == generated)
ok("…cleared later like any copy", w._copied == generated)
ok("…not counted as using the selected entry", recent() == [], recent())
ed.password.setText("")
QApplication.clipboard().setText("before")
QTest.mouseClick(ed.copy_password, Qt.LeftButton); QTest.qWait(100)
ok("empty password: nothing copied", QApplication.clipboard().text() == "before")
ed.close()

e = db.entries[0]
ed = vault.EntryEditor(w, db, entry=e)  # editing: the same buttons
ed.show(); QTest.qWait(200)
QTest.mouseClick(ed.copy_password, Qt.LeftButton); QTest.qWait(100)
ok("editing an entry: Copy password copies its password", QApplication.clipboard().text() == (e["raw"]["password"] or "before"))
ed.close()

print(f"--- {'ALL PASSED' if not fails else str(len(fails)) + ' FAILED'}", flush=True)
sys.stdout.flush(); os._exit(1 if fails else 0)

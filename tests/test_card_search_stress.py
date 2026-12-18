"""Typing searches in the card view, hundreds of times, the way a person does: a character at a time,
pauses long enough for the search to run and the cards to glide, Backspace, a card opened now and
then. Looks for the Mac crash of 18 Dec 2026 (Qt flushing a window part with no drawing surface,
while searching in the card view). Also reports any part of the window that has its own native window
(the kind that crash needs). A made-up database in the temporary folder."""
import os, random, sys, time
import helpers  # repo path; temporary folder, settings and test databases
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

fails = []
def ok(label, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + label + ("" if cond else f"  [{extra}]"), flush=True)
    if not cond: fails.append(label)

ROUNDS = int(os.environ.get("VAULT_STRESS_ROUNDS", "60"))
errors = []  # Python errors inside Qt's calls (drawing, events): printed, then counted
_hook = sys.excepthook
def _count(kind, value, tb):
    errors.append(f"{kind.__name__}: {value}"[:300])
    _hook(kind, value, tb)
sys.excepthook = _count

from pykeepass import create_database
path = helpers.WORK / "search-stress.kdbx"
kp = create_database(str(path), password=helpers.PW)
folders = [kp.add_group(kp.root_group, name) for name in ("Personal", "Work", "Home", "Shopping", "Travel")]
folders.append(kp.add_group(folders[2], "Bills"))
OTP = "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&period=30&digits=6"
words = ["Bank", "Mail", "Shop", "Cloud", "Doctor", "Energy", "Water", "Airline", "Router", "Pension",
         "Github", "Slack", "Netflix", "School", "Garage", "Insurance", "Phone", "Gym", "Library", "Hotel"]
for n in range(120):
    title = f"{words[n % len(words)]} {n}" + (" - Riverside Medical Centre patient portal" if n % 17 == 0 else "")
    e = kp.add_entry(folders[n % len(folders)], title, f"user{n}", f"Pw{n}!x#Orbit-tulip-{n}",
                     url=f"https://{words[n % len(words)].lower()}{n}.example")
    if n % 9 == 0:
        e.otp = OTP
kp.save()

app = QApplication(sys.argv)
import vault, store
vault.settings = QSettings(str(helpers.WORK / "search-stress.ini"), QSettings.IniFormat)
vault.settings.clear()
vault.settings.setValue("minimise_on_copy", False)
db = store.Database(path, helpers.PW, "")
w = vault.MainWindow(); w.setMicaEffectEnabled(False)
w.resize(1400, 860); w.show(); QTest.qWaitForWindowExposed(w)
v, cards = w.vault, w.vault.cards
v.load(db); w.saver.attach(db); w.locked = False
w._closing = True
v.cards_btn.click()
QTest.qWait(400)
ok("card view is on", v.showing_cards())


def native_parts():
    """Parts of a window (not windows themselves) that have their own native window."""
    found = []
    for top in QApplication.topLevelWidgets():
        for c in top.findChildren(QWidget):
            if c.windowHandle() is not None and not c.isWindow():
                found.append(f"{type(c).__name__}({c.objectName()}) in {type(top).__name__}")
    return found


# A search that leaves few entries, drawn at once: before the fix the folder stacks still held rows
# of the longer list and drawing read past its end (an error mid-drawing; on a Mac, then a crash)
v.search.setText("riverside"); v.refresh(); cards.viewport().repaint()
v.search.setText(""); v.refresh(); cards.viewport().repaint()
QTest.qWait(300)
ok("a narrowed search drawn at once: no error", not errors, errors[:3])
ok("no part of the window is a native window to start with", not native_parts(), native_parts())
rng = random.Random(18122026)
queries = [w.split()[0].lower() for w in words] + ["riverside", "user1", "zz", "e", "pension 9"]
start = time.time()
for r in range(ROUNDS):
    v.search.setFocus(Qt.OtherFocusReason)
    q = rng.choice(queries)
    for ch in q:
        QTest.keyClicks(v.search, ch)
        QTest.qWait(rng.choice((20, 40, 90, 140, 200)))  # (the search runs 120 ms after the last key)
    QTest.qWait(rng.choice((50, 200, 400)))
    if cards.slots and r % 4 == 0:  # open a card: the details move into it
        i = rng.randrange(len(cards.slots))
        rect = cards._rect_at(i)
        QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center().toPoint())
        QTest.qWait(rng.choice((30, 120, 300)))
    for _ in range(len(q)):
        QTest.keyClick(v.search, Qt.Key_Backspace)
        QTest.qWait(rng.choice((15, 60, 150)))
    QTest.qWait(rng.choice((30, 250)))
    if r % 10 == 9:
        print(f"…{r + 1} of {ROUNDS} rounds, {time.time() - start:.0f} s", flush=True)
        parts = native_parts()
        if parts:
            print("NATIVE PARTS:", parts, flush=True)

ok("no errors while searching and drawing", not errors, errors[:3])
ok(f"{ROUNDS} rounds of searching in the card view without a crash", True)
ok("…and no part of the window became a native window", not native_parts(), native_parts())

print(f"--- {'ALL PASSED' if not fails else str(len(fails)) + ' FAILED'}", flush=True)
sys.stdout.flush(); os._exit(1 if fails else 0)

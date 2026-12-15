"""The card view (a trial, behind the List / Cards switch): remembered per database; Recent and
Recent above the entries; folders as stacks that open in place; double-width cards for the entries used most; the hover buttons and
live 2FA code copy; the keyboard; searching. A made-up database in the temporary folder."""
import os, sys
import helpers  # repo path; temporary folder, settings and test databases
from PySide6.QtCore import QTimer, QRectF, QPoint, QSettings, Qt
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

from pykeepass import create_database
path = helpers.WORK / "cards.kdbx"
kp = create_database(str(path), password=helpers.PW)
group = kp.add_group(kp.root_group, "Personal")
home = kp.add_group(kp.root_group, "Home")
bills = kp.add_group(home, "Bills")  # (a folder inside a folder)
kp.add_group(kp.root_group, "cars")  # (added last, lower case: still sorted first)
kp.add_group(home, "Room 10"); kp.add_group(home, "Room 2")  # (numbers by value)
kp.add_entry(kp.root_group, "Wifi", "guest", "Wf8!k2#Lp-Orbit-tulip-pL2")  # (not in a folder)
OTP = "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&period=30&digits=6"
for title, user, password, otp in [
        ("Bank", "bank-user", "T7#kq9!vLm2@pZ-river-Lamp-81", True), ("GitHub", "gh-user", "x9$Lm!2qWv#7-Orbit-tulip-93", True),
        ("Email", "me@example.com", "N8&vq3!Lz-Orbit-tulip-zLq", False), ("Netflix", "family", "password1", False),
        ("Shop", "shopper", "password1", False), ("Airline", "flyer", "Q2!zx8#Lk-Orbit-tulip-kL8", False),
        ("Doctor", "patient", "Zm3#q8!Rt-Orbit-tulip-tR8", False), ("Slack", "work", "Lp4$z9!Qw-Orbit-tulip-wQ9", False),
        ("Router", "admin", "Kd8!m3#Vx-Orbit-tulip-xV3", False), ("Water", "acct", "Wr5#t7!Bn-Orbit-tulip-nB7", False),
        ("Energy", "acct2", "En2!q8#Lc-Orbit-tulip-cL8", False), ("Pension", "me", "Pn6$k1!Zq-Orbit-tulip-qZ1", False),
        ("Cloud", "me2", "Cd3#v7!Mx-Orbit-tulip-xM7", False)]:
    e = kp.add_entry(home if title == "Router" else bills if title in ("Water", "Energy") else group, title, user, password,
                     url=f"https://{title.lower()}.example")
    if otp:
        e.otp = OTP
kp.save()

app = QApplication(sys.argv)
import vault, store, totp
vault.settings = QSettings(str(helpers.WORK / "cards.ini"), QSettings.IniFormat)
vault.settings.clear()
vault.settings.setValue("minimise_on_copy", False)
db = store.Database(path, helpers.PW, "")
w = vault.MainWindow(); w.setMicaEffectEnabled(False)
w.resize(1500, 860); w.show(); QTest.qWaitForWindowExposed(w)
v, cards = w.vault, w.vault.cards
v.load(db); w.saver.attach(db); w.locked = False
w._closing = True
by = {e["title"]: e for e in db.entries}
row_of = lambda title: next(i for i, e in enumerate(v.model.entries) if e["title"] == title)
title_at = lambda i: v.model.entries[cards.slots[i][1]]["title"]
sections = lambda: [s for s, _r, _rc, _n in cards.slots]

ok("the list shows to start with", not v.showing_cards() and v.entry_views.currentWidget() is v.table)
for name, n in (("Slack", 3), ("Email", 4), ("Bank", 6), ("GitHub", 9)):
    for _ in range(n):
        v.mark_used(by[name])
ok("uses are counted (ids only)", v._use_counts()[by["GitHub"]["uuid"]] == 9, v._use_counts())
v.set_in_toolbar(by["Bank"]["uuid"], True)
wait(lambda: by["Bank"]["uuid"] in {e["uuid"] for e in getattr(v, "pinned_entries", [])}, 5)
w.health.set_db(w.saver.db); w.health.refresh()
wait(lambda: w.health.checked, 15)
v.cards_btn.click()
ok("the Cards button shows the cards", v.showing_cards())
QTest.qWait(400)
ok("…without the details panel beside them", v.splitter.count() == 1 and v.details.parent() is cards.viewport()
   and not v.details.isVisible() and not v.layout_btn.isVisible())

# ---- double-width cards for the entries used most (read when the database opens)
v.load(w.saver.db)  # (opening again: the counts are read then)
wait(lambda: cards.slots, 5); QTest.qWait(300)
ok("…and they're remembered for the database", v.showing_cards())
ok("the entry used most gets a double-width card", by["GitHub"]["uuid"] in cards.big, cards.big)
cols = round((cards.viewport().width() - 14 + 10) // (220 + 10))
gh = [n for s, r, _rc, n in cards.slots if v.model.entries[r]["title"] == "GitHub"]
ok(f"…spanning two columns (of {cols})", cols >= 3 and gh and all(n == 2 for n in gh), (cols, gh))

# ---- sections
order = list(dict.fromkeys(sections()))
ok("Recent, then all the entries (no Pinned: they're the pins above)", order == ["recent", "all"], order)
recent = [title_at(i) for i, s in enumerate(sections()) if s == "recent"]
ok("Recent: most recent first, not the pinned ones, one row", recent[:2] == ["GitHub", "Email"] and "Bank" not in recent, recent)
ok("headings name the sections", [h[0] for h in cards.headings] == ["Recent", "Folders", "Not in a folder"],
   [h[0] for h in cards.headings])

# ---- folders as stacks, opened in place
tree = [(it.data(0, Qt.UserRole), it.parent() is not None) for it in cards._tree_items()]
names_by_id = {f["id"]: f["name"] for f in w.saver.db.folders}
side = [names_by_id[i] for i, _child in tree if i in names_by_id]
ok("the sidebar's folders are A to Z (the Recycle Bin last)", side == ["cars", "Home", "Bills", "Room 2", "Room 10", "Personal"]
   + ([names_by_id[w.saver.db.bin_id]] if w.saver.db.bin_id in names_by_id else []), side)
folder_id = {f["name"]: f["id"] for f in w.saver.db.folders}
ok("the folders show as closed stacks", [f["name"] for f, _r in cards.stacks] == ["cars", "Home", "Personal"]
   and not any(s.startswith("folder:") for s in sections()), [f["name"] for f, _r in cards.stacks])
ok("…then the entries in no folder", [title_at(i) for i, s in enumerate(sections()) if s == "all"] == ["Wifi"])
ok("each stack knows its entries", len(cards._stack_rows[folder_id["Home"]]) == 3)
f, rect = cards.stacks[1]
pos = QPoint(int(rect.center().x()), int(rect.center().y() - cards.verticalScrollBar().value()))
ok("the mouse over a stack finds it", cards._stack_at(pos) == ("stack", 1), cards._stack_at(pos))
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, pos); QTest.qWait(30)
home_cards = sorted(title_at(i) for i, s in enumerate(sections()) if s == f"folder:{folder_id['Home']}")
ok("clicking a stack opens it in place: its own entries inside", home_cards == ["Router"], home_cards)
ok("…and the folders in it, as stacks", "Bills" in [f["name"] for f, _r in cards.stacks])
ok("…gliding the cards under it down", bool(cards._from) and cards._t < 1)
stack = rect  # (where Home's stack was)
panel = next((r for f, r in cards.panels if f["id"] == folder_id["Home"]), None)
ok("…the folder's own card grows to the full width", panel is not None and panel.width() > stack.width() * 2
   and folder_id["Home"] not in [f["id"] for f, _r in cards.stacks], panel)
ok("…where it was: the row after the folders before it", panel and abs(panel.top() - (stack.bottom() + cards.GAP)) < 1,
   (panel, stack))
names = [f["name"] for f, _r in cards.stacks]
ok("…the folders at the same level still in view", names[0] == "cars" and names[-1] == "Personal", names)
ok("…the folders in it A to Z, numbers by value", names[1:-1] == ["Bills", "Room 2", "Room 10"], names)
inside = [cards.slots[i][2] for i, s in enumerate(sections()) if s == f"folder:{folder_id['Home']}"]
ok("…its entries inside it", inside and all(panel.contains(r) for r in inside), inside)
loose = next(h[1].top() for h in cards.headings if h[0] == "Not in a folder")
ok("…before what comes after the folders", loose > panel.bottom())
head = cards._panel_head(panel.translated(0, -cards.verticalScrollBar().value()))
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(head.center().x()), int(head.center().y())))
QTest.qWait(30)
ok("clicking the top of an open folder closes it", not cards.panels and not any(s.startswith("folder:") for s in sections())
   and [f["name"] for f, _r in cards.stacks] == ["cars", "Home", "Personal"])
cards.toggle_stack(folder_id["Personal"]); QTest.qWait(300)
v.load(w.saver.db); wait(lambda: cards.slots, 5); QTest.qWait(300)
ok("open stacks are remembered for the database", f"folder:{folder_id['Personal']}" in sections())
marked = {title_at(i) for i in range(len(cards.slots)) if w.health.problems(v.model.entries[cards.slots[i][1]]["uuid"])}
ok("the reused passwords are marked on their cards (no Needs attention)", {"Netflix", "Shop"} <= marked, marked)

# ---- the hover buttons and the 2FA code
def slot(title, section=None):
    section = section or f"folder:{folder_id['Personal']}"
    return next(i for i in range(len(cards.slots)) if title_at(i) == title and cards.slots[i][0] == section)
def press(i, part):
    rect = cards.parts(i)[part]
    pos = QPoint(int(rect.center().x()), int(rect.center().y()))
    QTest.mouseMove(cards.viewport(), pos); QTest.qWait(80)
    cards.hover = (i, "card")  # (the real pointer, elsewhere on screen, can end the simulated hover)
    QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, pos); QTest.qWait(150)
i = slot("Airline")
cards.verticalScrollBar().setValue(int(cards.slots[i][2].top()) - 20); QTest.qWait(100)
press(i, "password")
ok("hover button: copies the password", QApplication.clipboard().text() == by["Airline"]["password"])
ok("…and selects that entry", v.current_entry()["title"] == "Airline")
press(i, "username")
ok("hover button: copies the username", QApplication.clipboard().text() == "flyer")
i = slot("Bank")
cards.verticalScrollBar().setValue(int(cards.slots[i][2].top()) - 20); QTest.qWait(100)
press(i, "totp")
code = QApplication.clipboard().text()
ok("the 2FA code: one click copies it", len(code) == 6 and code == totp.code(by["Bank"]["totp"])[0] or code in (
   totp.code(by["Bank"]["totp"], __import__("time").time() - 30)[0],), code)
ok("cards without 2FA have no code", "totp" not in cards.parts(slot("Airline")))
ok("the codes tick every second", cards.tick.isActive())

# ---- keyboard
cards.setFocus(); QTest.qWait(50)
i = slot("Doctor")
cards._select(i); QTest.qWait(50)
QTest.keyClick(cards, Qt.Key_Right); QTest.qWait(50)
ok("Right: the next card", v.current_entry()["title"] == title_at(i + 1), v.current_entry()["title"])
start = cards.slots[cards._current_slot()][2]
below = [j for j in range(len(cards.slots)) if cards.slots[j][2].top() > start.top()]
next_top = min(cards.slots[j][2].top() for j in below)
expect = min((j for j in below if cards.slots[j][2].top() == next_top),
             key=lambda j: abs(cards.slots[j][2].center().x() - start.center().x()))
QTest.keyClick(cards, Qt.Key_Down); QTest.qWait(50)
ok("Down: the nearest card in the row below", cards._current_slot() == expect, (cards._current_slot(), expect))
QApplication.clipboard().setText("")
QTest.keyClick(cards, Qt.Key_Return); QTest.qWait(100)
ok("Enter: copies the selected card's password", QApplication.clipboard().text() == v.current_entry()["password"])
QApplication.clipboard().setText("")
QTest.keyClick(cards, Qt.Key_B, Qt.ControlModifier)
wait(lambda: QApplication.clipboard().text(), 2)
ok("the list's shortcuts work on the cards (Ctrl+B)", QApplication.clipboard().text() == v.current_entry()["username"])

# ---- searching: one grid of results, gliding into place
v.search.setText("o")  # (some of them)
wait(lambda: len(v.model.entries) < len(by), 3); QTest.qWait(20)
ok("searching: the cards glide to their new places", bool(cards._from) and cards._t < 1, cards._t)
QTest.qWait(400)
ok("…then sit still", cards._t == 1)
ok("search results: no sections or headings", set(sections()) == {"all"} and not cards.headings, (sections(), cards.headings))
ok("…one card per result, no stacks", len(cards.slots) == len(v.model.entries) and not cards.stacks)
v.search.setText("")
wait(lambda: "recent" in sections(), 3)

# ---- folders inside folders: open inside their folder's card, as deep as they go
at = lambda rect: QPoint(int(rect.center().x()), int(rect.center().y() - cards.verticalScrollBar().value()))
cards.set_stack_open(folder_id["Home"], True); QTest.qWait(300)
f, rect = next((f, r) for f, r in cards.stacks if f["name"] == "Bills")
home_panel = next(r for f, r in cards.panels if f["id"] == folder_id["Home"])
ok("a folder in an open folder shows as a stack inside its card", home_panel.contains(rect))
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, at(rect)); QTest.qWait(300)
home_panel = next(r for f, r in cards.panels if f["id"] == folder_id["Home"])
bills_panel = next((r for f, r in cards.panels if f["id"] == folder_id["Bills"]), None)
bills = sorted(title_at(i) for i, s in enumerate(sections()) if s == f"folder:{folder_id['Bills']}")
ok("…and opens inside it, with its entries", bills_panel is not None and home_panel.contains(bills_panel)
   and bills == ["Energy", "Water"], (bills, bills_panel, home_panel))
ok("…drawn after (over) the card it's in", [f["name"] for f, _r in cards.panels].index("Bills")
   > [f["name"] for f, _r in cards.panels].index("Home"))
head = cards._panel_head(bills_panel.translated(0, -cards.verticalScrollBar().value()))
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(head.center().x()), int(head.center().y())))
QTest.qWait(300)
names = [f["name"] for f, _r in cards.panels]
ok("closing the inner one leaves the outer open", "Home" in names and "Bills" not in names, names)

# ---- two quick clicks on a folder: open, then closed again (no longer "go into it")
cards.set_stack_open(folder_id["Home"], False); QTest.qWait(300)
f, rect = next((f, r) for f, r in cards.stacks if f["name"] == "Home")
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, at(rect))
QTest.mouseDClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, at(rect)); QTest.qWait(300)
ok("a double-click on a folder doesn't leave All entries", v.folder is None, v.folder)

# ---- inside a folder (from the sidebar): a link back up
item = next(it for it in cards._tree_items() if it.data(0, Qt.UserRole) == folder_id["Bills"])
v.tree.setCurrentItem(item); QTest.qWait(300)
ok("inside a folder, a link at the top goes up a level", cards.back is not None and cards.back[2] == "Home", cards.back)
box = cards._back_at(at(cards.back[0]).__class__(int(cards.back[0].x() + 6), int(cards.back[0].center().y() - cards.verticalScrollBar().value())))
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, box[1].center().toPoint()); QTest.qWait(300)
ok("…to the folder it's in", v.folder == folder_id["Home"], v.folder)
ok("…whose link says All entries", cards.back is not None and cards.back[2] == "All entries")
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, cards._back_at(
    QPoint(int(cards.back[0].x() + 6), int(cards.back[0].center().y() - cards.verticalScrollBar().value())))[1].center().toPoint())
QTest.qWait(300)
ok("…and back at the top, no link", v.folder is None and cards.back is None)

# ---- a click on a card opens it: the whole width, the entry's details inside
cards.set_stack_open(folder_id["Personal"], False); QTest.qWait(300)
cards.verticalScrollBar().setValue(0); QTest.qWait(50)
i = next(i for i, s in enumerate(sections()) if s == "recent")
recent_uuid = v.model.entries[cards.slots[i][1]]["uuid"]
r = cards._rect_at(i); body = QPoint(int(r.x() + r.width() * 0.6), int(r.y() + 20))
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, body); QTest.qWait(400)
ok("a click on a card opens it", cards.opened == ("recent", recent_uuid), cards.opened)
j = cards._opened_slot()
rect = cards.slots[j][2]
ok("…across the whole width, taller", j is not None and rect.width() > cards.viewport().width() * 0.8
   and rect.height() > cards.card_height() * 2, rect)
geo = v.details.geometry()
ok("…with the details inside it", v.details.isVisible() and cards._rect_at(j).contains(QRectF(geo)), (geo, cards._rect_at(j)))
ok("…showing the entry's fields first", v.notes.tabs.currentRouteKey() == "details" and v.notes.entry["uuid"] == recent_uuid)
r = cards._rect_at(j)
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(r.x() + r.width() * 0.6), int(r.y() + 20)))
QTest.qWait(400)
ok("a click on its top closes it", cards.opened is None and not v.details.isVisible())
QTest.mouseClick(cards.viewport(), Qt.LeftButton, Qt.NoModifier, body); QTest.qWait(400)
QTest.keyClick(cards, Qt.Key_Escape); QTest.qWait(400)
ok("…as does Escape", cards.opened is None)
QTest.keyClick(cards, Qt.Key_Space); QTest.qWait(400)
ok("Space opens the selected card", cards.opened is not None)
QTest.keyClick(cards, Qt.Key_Right); QTest.qWait(400)
ok("choosing another entry closes it", cards.opened is None)
QTest.keyClick(cards, Qt.Key_Space); QTest.qWait(400)
seen = []
def close_popup():
    seen.append((v._popup is not None, v.editor is None))
    if v._popup is not None:
        v._popup.reject()
QTimer.singleShot(300, close_popup)
v.edit_entry(); QTest.qWait(200)
ok("Edit, in card view, opens the pop-up editor", seen == [(True, True)], seen)

# ---- a pinned card: found where it lives, the folders down to it opened
for fid in list(v._saved_uuids("open_stacks")):
    cards.set_stack_open(fid, False)
QTest.qWait(300); cards.verticalScrollBar().setValue(0); QTest.qWait(50)
v.chips.picked.emit(by["Bank"]["uuid"])  # (a click on its pin above the cards)
QTest.qWait(700)
ok("a click on a pin opens its entry's folder", folder_id["Personal"] in v._saved_uuids("open_stacks"))
ok("…and opens its card there", cards.opened == (f"folder:{folder_id['Personal']}", by["Bank"]["uuid"]), cards.opened)
j = cards._opened_slot()
top = cards.slots[j][2].top() - cards.verticalScrollBar().value()
ok("…gliding to it", 0 <= top < cards.viewport().height() / 2 and cards.verticalScrollBar().value() > 0, top)
v.set_in_toolbar(by["Water"]["uuid"], True)
wait(lambda: by["Water"]["uuid"] in {e["uuid"] for e in v.pinned_entries}, 5); QTest.qWait(300)
item = next(it for it in cards._tree_items() if it.data(0, Qt.UserRole) == folder_id["Personal"])
v.tree.setCurrentItem(item); QTest.qWait(300)
del item  # (a sidebar row held while the sidebar is rebuilt: PySide crashes)
ok("…from inside another folder too", cards.reveal(by["Water"]["uuid"]) and v.folder is None)
QTest.qWait(700)
ok("…opening every folder down to it", {folder_id["Home"], folder_id["Bills"]} <= set(v._saved_uuids("open_stacks"))
   and cards.opened == (f"folder:{folder_id['Bills']}", by["Water"]["uuid"]), cards.opened)
v.set_in_toolbar(by["Water"]["uuid"], False); QTest.qWait(200)

# ---- dragging cards between folders
from PySide6.QtGui import QDropEvent
from PySide6.QtCore import QPointF
for fid in list(v._saved_uuids("open_stacks")):
    cards.set_stack_open(fid, False)
QTest.qWait(300); cards.verticalScrollBar().setValue(0); QTest.qWait(50)
def drop_at(uuid, point):
    md = v.model.mimeData([v.model.index(next(r for r, e in enumerate(v.model.entries) if e["uuid"] == uuid), 0)])
    ev = QDropEvent(QPointF(point), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)
    cards.dropEvent(ev)
    return ev.isAccepted()
def folder_of(title):
    return next(e["folder_id"] for e in w.saver.db.entries if e["title"] == title)
f, rect = next((f, r) for f, r in cards.stacks if f["name"] == "Home")
at = QPoint(int(rect.center().x()), int(rect.center().y() - cards.verticalScrollBar().value()))
ok("a folder's stack takes dropped cards", cards._drop_target(at) and cards._drop_target(at)[0] == folder_id["Home"])
ok("…dropping a card there moves it", drop_at(by["Wifi"]["uuid"], at))
wait(lambda: folder_of("Wifi") == folder_id["Home"], 5)
ok("…into that folder", folder_of("Wifi") == folder_id["Home"], folder_of("Wifi"))
QTest.qWait(400)
cards.set_stack_open(folder_id["Home"], True); QTest.qWait(400)
inner = next(r for f, r in cards.stacks if f["name"] == "Bills")
top = cards.verticalScrollBar().value()
ok("an open folder takes them too (the innermost one: a stack inside it)",
   cards._drop_target(QPoint(int(inner.center().x()), int(inner.center().y() - top)))[0] == folder_id["Bills"])
cards.set_stack_open(folder_id["Bills"], True); QTest.qWait(400)
bills = next(r for f, r in cards.panels if f["id"] == folder_id["Bills"])
home = next(r for f, r in cards.panels if f["id"] == folder_id["Home"])
top = cards.verticalScrollBar().value()
ok("…an open folder inside one: that one", cards._drop_target(QPoint(int(bills.x() + 30), int(bills.y() + 20 - top)))[0] == folder_id["Bills"])
ok("…the space in the outer one: the outer one", cards._drop_target(QPoint(int(home.right() - 20), int(home.bottom() - 8 - top)))[0] == folder_id["Home"])
cards.verticalScrollBar().setValue(0); QTest.qWait(50)
recent = next(cards._rect_at(i) for i, s in enumerate(sections()) if s == "recent")
ok("Recent doesn't take them", cards._drop_target(recent.center().toPoint()) is None)
# back out of the folder: onto the entries not in one
cards.set_stack_open(folder_id["Bills"], False); cards.set_stack_open(folder_id["Home"], False); QTest.qWait(400)
ok("with every entry in a folder, no Not in a folder", "Not in a folder" not in [h[0] for h in cards.headings])
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent
import warnings; warnings.filterwarnings("ignore", category=DeprecationWarning)  # (the point-based drag events)
md = v.model.mimeData([v.model.index(row_of("Wifi"), 0)])
cards.dragEnterEvent(QDragEnterEvent(QPoint(5, 5), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)); QTest.qWait(50)
heading = next((r for _t, r, s in cards.headings if s == "all"), None)
ok("…until cards are dragged: then an empty place for them", heading is not None and cards._zone is not None,
   [h[0] for h in cards.headings])
zone = cards._zone.translated(0, -cards.verticalScrollBar().value())
ok("…which takes them", cards._drop_target(zone.center().toPoint()) == (None, cards._drop_target(zone.center().toPoint())[1]))
ok("…dropping one there takes it out of its folder", drop_at(by["Wifi"]["uuid"], zone.center().toPoint()))
wait(lambda: folder_of("Wifi") is None, 5)
ok("…to the top of the database", folder_of("Wifi") is None, folder_of("Wifi"))
QTest.qWait(400)
ok("…and the empty place goes once the drag ends", cards._zone is None and not cards._dragging)
cards.dragEnterEvent(QDragEnterEvent(QPoint(5, 5), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
cards.dragLeaveEvent(QDragLeaveEvent()); QTest.qWait(50)
ok("…or the drag leaves the cards", cards._zone is None and not cards._dragging)
v.search.setText("o"); QTest.qWait(300)
ok("nothing takes cards in search results", all(cards._drop_target(cards._rect_at(i).center().toPoint()) is None
                                                 for i in range(min(3, len(cards.slots)))))
v.search.setText(""); QTest.qWait(300)

# ---- a card grows as soon as it's used enough (not next time the database opens)
for _ in range(12):
    v.mark_used(by["Water"])
ok("using an entry often grows its card straight away", by["Water"]["uuid"] in cards.big, cards.big)
QTest.qWait(400)
water = [n for s, r, _rc, n in cards.slots if v.model.entries[r]["title"] == "Water"]
ok("…on screen too", water and all(n == 2 for n in water), water)

# ---- scrolling: a wheel's notch glides; a touchpad follows the fingers
import time
from PySide6.QtGui import QWheelEvent
def wheel(angle, pixel=0):
    p = QPointF(cards.viewport().width() / 2, 100)
    ev = QWheelEvent(p, QPointF(cards.viewport().mapToGlobal(p.toPoint())), QPoint(0, pixel), QPoint(0, angle),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(cards.viewport(), ev)
for fid in ("Personal", "Home"):
    cards.set_stack_open(folder_id[fid], True)
QTest.qWait(400)
bar = cards.verticalScrollBar()
bar.setValue(0); QTest.qWait(50)
wheel(-120); QTest.qWait(90)
mid = bar.value()
QTest.qWait(400)
ok("a wheel's notch glides down about a card", 0 < mid < bar.value() and 80 <= bar.value() <= 120, (mid, bar.value()))
wheel(-120); wheel(-120); QTest.qWait(450)
ok("…quick notches add up (to the end at most)", bar.value() == min(300, bar.maximum()), (bar.value(), bar.maximum()))
bar.setValue(50); QTest.qWait(20)
wheel(120); QTest.qWait(450)
ok("…from where the view is (moved some other way meanwhile)", bar.value() == 0, bar.value())
wheel(-30); QTest.qWait(10)
ok("a touchpad's small steps follow straight away", bar.value() == 30, bar.value())
start = time.perf_counter()
for _ in range(30):
    bar.setValue(bar.value() + 7); cards.viewport().repaint()
each = (time.perf_counter() - start) / 30 * 1000
limit = 40 if os.environ.get("CI") else 16  # (GitHub's shared test machines draw without a GPU, and vary)
ok(f"drawing a frame is quick ({each:.1f} ms)", each < limit, each)

# ---- a long name wraps (up to three lines), its row growing to fit
e = v.model.entries[row_of("Wifi")]
short = e["title"]
e["title"] = "Wifi at the Riverside Medical Centre in the waiting room on the second floor near the lifts"
cards.relayout(); QTest.qWait(50)
i = next(i for i, s in enumerate(sections()) if v.model.entries[cards.slots[i][1]] is e)
lines = cards.title_lines(e, cards.slots[i][2].width(), cards.slots[i][3] >= 2)
ok("a long name wraps", 2 <= len(lines) <= 3, lines)
ok("…ending in … if it's still too long", len(lines) < 3 or lines[-1].endswith("…") or " ".join(lines) == e["title"], lines)
ok("…its card taller", cards.slots[i][2].height() > cards.card_height(), cards.slots[i][2].height())
same_row = [r for _s, _r, r, _n in cards.slots if abs(r.top() - cards.slots[i][2].top()) < 1]
ok("…and every card in its row with it", all(r.height() == cards.slots[i][2].height() for r in same_row), len(same_row))
parts = cards.parts(i)
ok("…the username under the name, clear of the buttons", parts["user"].top() >= parts["title"].bottom() - 4
   and parts["user"].bottom() <= parts["meta"].top() + 2, (parts["title"], parts["user"], parts["meta"]))
bottoms = {round(cards.parts(j)["meta"].bottom()) for j, (_s, _r, r, _n) in enumerate(cards.slots)
           if abs(r.top() - cards.slots[i][2].top()) < 1}
ok("…the buttons at the bottom of every card in the row", len(bottoms) == 1, bottoms)
e["title"] = short
cards.relayout(); QTest.qWait(50)
ok("a name that fits stays on one line", cards.title_lines(e, 300, False) == [short])

# ---- use counts halve each month; the list again
uuid = by["Water"]["uuid"]
vault.settings.setValue(v._db_key("use_counts", w.saver.db), f"{uuid}:8")
vault.settings.setValue(v._db_key("use_counts_month", w.saver.db), "2000-01")
ok("a month later, use counts are halved", v._use_counts() == {uuid: 4}, v._use_counts())
ok("cards with 2FA codes: the countdown runs", cards.tick.isActive())
v.cards_btn.click()
ok("the List button shows the list again", not v.showing_cards())
ok("…and the 2FA countdown stops", not cards.tick.isActive())
ok("…with the details panel beside it", v.splitter.count() == 2 and v.details.isVisible() and v.layout_btn.isVisible())
v.load(w.saver.db)
ok("…remembered", not v.showing_cards())

print(f"--- {'ALL PASSED' if not fails else str(len(fails)) + ' FAILED'}", flush=True)
sys.stdout.flush(); os._exit(1 if fails else 0)

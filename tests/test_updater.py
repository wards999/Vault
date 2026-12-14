"""Updates on request: choosing the release from sample GitHub answers (no network), the SHA-256 check,
and replacing a Windows build's files in place (all or nothing, never Vault.ini or backups)."""
import json, os, shutil, sys, tempfile
from pathlib import Path
import helpers  # repo path; temporary folder, settings and test databases
import updater
from updater import Pick, UpdateError, pick

fails = []
def ok(label, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + label + ("" if cond else f"  [{extra}]"), flush=True)
    if not cond: fails.append(label)

H = {n: format(n, "x") * 64 for n in range(1, 10)}  # sample digests


def release(tag, draft=False, assets=None):
    if assets is None:
        assets = [(f"Vault-{tag}-windows.zip", H[1]), (f"Vault-{tag}-mac.dmg", H[2])]
    return {"tag_name": tag, "draft": draft, "assets": [
        {"name": name, "browser_download_url": f"https://github.com/wards999/Vault/releases/download/{tag}/{name}",
         **({"digest": f"sha256:{digest}"} if digest else {})} for name, digest in assets]}


answer = lambda *releases: json.dumps(list(releases))

# ---- versions: numbers, never strings
ok("v1.5.10 parses as (1, 5, 10)", updater.parse_version("v1.5.10") == (1, 5, 10))
ok("v1.5.10 is newer than v1.5.9 (as numbers, not text)", updater.parse_version("v1.5.10") > updater.parse_version("v1.5.9"))
ok("other tags aren't versions", all(updater.parse_version(t) is None for t in ("m5-test171", "v1.5", "v1.5.7-beta", "", None)))

# ---- picking
p = pick(answer(release("v1.6.0"), release("v1.5.8"), release("v1.5.7")), "1.5.7", "win32")
ok("newer releases: the newest is offered", p == Pick("v1.6.0", "https://github.com/wards999/Vault/releases/download/v1.6.0/Vault-v1.6.0-windows.zip", H[1]), p)
ok("…on a Mac, the dmg", pick(answer(release("v1.6.0")), "1.5.7", "darwin").url.endswith("Vault-v1.6.0-mac.dmg"))
ok("newest first or not: still the newest", pick(answer(release("v1.5.8"), release("v1.5.10"), release("v1.5.9")), "1.5.7", "win32").tag == "v1.5.10")
ok("only older or the same: nothing to offer", pick(answer(release("v1.5.7"), release("v1.5.6")), "1.5.7", "win32") is None)
ok("a draft is skipped", pick(answer(release("v1.6.0", draft=True), release("v1.5.8")), "1.5.7", "win32").tag == "v1.5.8")
ok("no file for this platform: skipped", pick(answer(release("v1.6.0", assets=[("Vault-v1.6.0-mac.dmg", H[2])]), release("v1.5.8")), "1.5.7", "win32").tag == "v1.5.8")
ok("file without a digest: skipped", pick(answer(release("v1.6.0", assets=[("Vault-v1.6.0-windows.zip", None)]), release("v1.5.8")), "1.5.7", "win32").tag == "v1.5.8")
ok("a bad digest: skipped", pick(answer(release("v1.6.0", assets=[("Vault-v1.6.0-windows.zip", "abc")])), "1.5.7", "win32") is None)
ok("tags in another format: skipped", pick(answer(release("nightly"), release("m5-test171")), "1.5.7", "win32") is None)
ok("a digest in capitals is read as lower case", pick(answer(release("v1.6.0", assets=[("Vault-v1.6.0-windows.zip", "AB" * 32)])), "1.5.7", "win32").sha256 == "ab" * 32)
ok("no releases at all: nothing to offer", pick("[]", "1.5.7", "win32") is None)
for text, expect, what in (('{"message": "API rate limit exceeded for 1.2.3.4."}', "GitHub said: API rate limit exceeded for 1.2.3.4.", "GitHub's error object"),
                           ("<html>oops</html>", "GitHub's answer wasn't readable", "not JSON")):
    try:
        pick(text, "1.5.7", "win32"); got = None
    except UpdateError as exc:
        got = str(exc)
    ok(f"{what}: shown as “{expect}”", got == expect, got)

# ---- the download check (no network: a file already "downloaded")
work = Path(tempfile.mkdtemp(prefix="vault-update-test-"))
os.environ["LOCALAPPDATA"] = str(work / "appdata")
sample = work / "sample.bin"; sample.write_bytes(b"Vault build")
import hashlib
ok("sha256_file", updater.sha256_file(sample) == hashlib.sha256(b"Vault build").hexdigest())
ok("downloads go to Vault's own data folder", updater.updates_dir() == work / "appdata" / "Vault" / "updates"
   if sys.platform == "win32" else True, updater.updates_dir())
if sys.platform == "win32":
    url = sample.as_uri()  # curl.exe reads file:// like https://
    try:
        updater.download(Pick("v9.9.9", url, "0" * 64)); got = None
    except UpdateError as exc:
        got = str(exc)
    target = updater.updates_dir() / "Vault-v9.9.9-windows.zip"
    ok("wrong fingerprint: refused, file deleted", got and "doesn't match" in got and not target.exists(), got)
    path = updater.download(Pick("v9.9.9", url, hashlib.sha256(b"Vault build").hexdigest()))
    ok("right fingerprint: kept", path == target and path.read_bytes() == b"Vault build")


# ---- replacing a Windows build in place
def build(folder, version, extra=()):
    (folder / "_internal" / "PySide6").mkdir(parents=True, exist_ok=True)
    (folder / "Vault.exe").write_text(f"exe {version}")
    (folder / "README.txt").write_text(f"readme {version}")
    (folder / "_internal" / "base_library.zip").write_text(f"lib {version}")
    (folder / "_internal" / "PySide6" / "Qt6Core.dll").write_text(f"qt {version}")
    for name in extra:
        (folder / "_internal" / name).write_text(f"{name} {version}")
    return folder

dest = build(work / "installed", "1.5.7", extra=["gone.pyd"])
(dest / "Vault.ini").write_text("[General]\ntheme=Ocean")
(dest / "backups").mkdir(); (dest / "backups" / "db.kdbx").write_text("backup")
(dest / "Passwords.kdbx").write_text("my database")
new = build(work / "new" / "Vault", "1.6.0", extra=["added.pyd"])
updater.install_files(new, dest)
ok("new build in place", (dest / "Vault.exe").read_text() == "exe 1.6.0"
   and (dest / "_internal" / "PySide6" / "Qt6Core.dll").read_text() == "qt 1.6.0"
   and (dest / "_internal" / "added.pyd").exists())
ok("old files renamed *.old (as in-use ones must be)", (dest / "Vault.exe.old").read_text() == "exe 1.5.7"
   and (dest / "_internal" / "gone.pyd.old").exists() and not (dest / "_internal" / "gone.pyd").exists())
ok("Vault.ini, backups and the database untouched", (dest / "Vault.ini").read_text() == "[General]\ntheme=Ocean"
   and (dest / "backups" / "db.kdbx").read_text() == "backup" and (dest / "Passwords.kdbx").read_text() == "my database"
   and not (dest / "Vault.ini.old").exists())
updater.remove_leftovers(dest)
ok("next start: the *.old files are removed", not list(dest.rglob("*.old")) and (dest / "Vault.exe").exists()
   and (dest / "Vault.ini").exists(), list(dest.rglob("*.old")))

# A file that can't be moved (held open without sharing): nothing changes
newer = build(work / "newer" / "Vault", "1.7.0")
if sys.platform == "win32":
    import msvcrt, ctypes
    from ctypes import wintypes
    CreateFileW = ctypes.windll.kernel32.CreateFileW
    CreateFileW.restype = wintypes.HANDLE
    handle = CreateFileW(str(dest / "_internal" / "base_library.zip"), 0x80000000, 1, None, 3, 0, None)  # read, share read only
    try:
        updater.install_files(newer, dest); got = None
    except UpdateError as exc:
        got = str(exc)
    ctypes.windll.kernel32.CloseHandle(handle)
    ok("a file that can't be moved: refused", got and "nothing was changed" in got, got)
    ok("…and everything put back", (dest / "Vault.exe").read_text() == "exe 1.6.0"
       and (dest / "_internal" / "PySide6" / "Qt6Core.dll").read_text() == "qt 1.6.0"
       and not list(dest.rglob("*.old")), list(dest.rglob("*.old")))
ok("a writable folder is seen as writable", updater.folder_writable(dest))

# ---- tidying up after an update
downloads = updater.updates_dir()
build(downloads / "Vault-v1.7.0" / "Vault", "1.7.0")
(downloads / "Vault-v1.7.0.zip").write_text("zip")
if sys.platform == "win32":  # the installer step still closing: a file held for 2 s more
    import threading, time
    handle = CreateFileW(str(downloads / "Vault-v1.7.0" / "Vault" / "Vault.exe"), 0x80000000, 1, None, 3, 0, None)
    threading.Timer(2, lambda: ctypes.windll.kernel32.CloseHandle(handle)).start()
    start = time.monotonic()
    updater.clean_downloads(seconds=20)
    ok("downloads: a file still in use is waited for, then everything deleted",
       not downloads.exists() and not downloads.parent.exists() and 1.5 < time.monotonic() - start < 10,
       (downloads.exists(), round(time.monotonic() - start, 1)))
else:
    updater.clean_downloads(seconds=5)
    ok("downloads: everything deleted", not downloads.exists() and not downloads.parent.exists())
downloads.mkdir(parents=True); (downloads.parent / "keep.txt").write_text("x")
updater.clean_downloads(seconds=5)
ok("…but Vault's data folder stays if anything else is in it", not downloads.exists() and (downloads.parent / "keep.txt").exists())

mac = work / "Applications"
for name in ("Vault.app", ".Vault-old.app", ".Vault-v1.7.0.app", "Other.app"):
    (mac / name / "Contents").mkdir(parents=True)
real_running_app = updater.running_app
updater.running_app = lambda: mac / "Vault.app"
updater.remove_mac_leftovers()
updater.running_app = real_running_app
ok("Mac: an old or half-copied Vault beside the app is removed, nothing else",
   sorted(f.name for f in mac.iterdir()) == ["Other.app", "Vault.app"], sorted(f.name for f in mac.iterdir()))

shutil.rmtree(work, ignore_errors=True)
print(f"--- {'ALL PASSED' if not fails else str(len(fails)) + ' FAILED'}", flush=True)
sys.stdout.flush(); os._exit(1 if fails else 0)

"""Updates on request, never by themselves (docs/decisions/0001-updates-on-request.md).

Nothing here runs on its own: only the user's "Check for updates" (Settings, or Vault > Check for
Updates… on a Mac), the `Vault update` command, and then "Update now" call it.

- pick(): chooses the release to offer from GitHub's releases list. Pure (no network), unit-tested.
- check(): one request to GitHub, then pick().
- download(): fetches the chosen file and refuses it unless its SHA-256 matches GitHub's digest.
- Windows: unpack(), hand_over(); then, in the new build, finish_install().  Mac: install_mac(), relaunch_mac().

Vault on Windows is portable: its settings (Vault.ini) and backups live beside Vault.exe, so an update
replaces the build in that folder rather than running the new build from the download folder. The
running Vault can't do it (Python keeps some of its files open, so they can't even be renamed): it
hands over to the new build, which waits for it to quit, copies itself into place and starts it.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

OWNER_REPO = "wards999/Vault"
RELEASES_URL = f"https://api.github.com/repos/{OWNER_REPO}/releases?per_page=20"
USER_AGENT = "Vault-updater"
OLD = ".old"  # suffix of replaced files still in use; deleted at the next start
BUILD_FILES = ("Vault.exe", "README.txt", "_internal")  # what a Windows build holds (never Vault.ini, backups…)


class UpdateError(Exception):
    """Something to show the user as is."""


@dataclass(frozen=True)
class Pick:
    tag: str       # e.g. "v1.5.8"
    url: str       # the asset's browser_download_url
    sha256: str    # 64 lowercase hex digits, from the asset's "digest"


# ---------------------------------------------------------------- choosing (no network)

def parse_version(tag):
    """"v1.5.8" (or "1.5.8") -> (1, 5, 8), compared as numbers; None for anything else."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (tag or "").strip())
    return tuple(int(n) for n in match.groups()) if match else None


def asset_name(tag, platform=sys.platform):
    """This platform's file in a release, as build.yml names it."""
    return f"Vault-{tag}-mac.dmg" if platform == "darwin" else f"Vault-{tag}-windows.zip"


def pick(json_text, current_version, platform=sys.platform):
    """The newest release to offer, or None when the running build is the newest.

    A release counts if it isn't a draft, its tag is a version (vX.Y.Z) newer than `current_version`,
    and it has this platform's file with a SHA-256 digest. Raises UpdateError for an answer that isn't
    a releases list (GitHub's error object: "GitHub said: <message>")."""
    try:
        data = json.loads(json_text)
    except ValueError:
        raise UpdateError("GitHub's answer wasn't readable") from None
    if isinstance(data, dict):
        raise UpdateError(f"GitHub said: {data.get('message') or 'an error, with no message'}")
    if not isinstance(data, list):
        raise UpdateError("GitHub's answer wasn't a list of releases")
    current = parse_version(current_version)
    if current is None:
        raise UpdateError(f"this build's version ({current_version}) isn't in the vX.Y.Z format")
    best = None
    for release in data:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = release.get("tag_name") or ""
        version = parse_version(tag)
        if version is None or version <= current or (best and version <= best[0]):
            continue
        for asset in release.get("assets") or []:
            if not isinstance(asset, dict) or asset.get("name") != asset_name(tag, platform):
                continue
            match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", asset.get("digest") or "")
            url = asset.get("browser_download_url") or ""
            if match and url.startswith("https://"):
                best = (version, Pick(tag, url, match.group(1).lower()))
            break
    return best[1] if best else None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---------------------------------------------------------------- network

def _system_tool(name):
    """Windows' own tools (System32), not whatever comes first on the PATH."""
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def _run(args, timeout):
    """Runs a tool without a console window flashing up; (exit code, stdout, stderr)."""
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    done = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=flags)
    return done.returncode, done.stdout, done.stderr.decode("utf-8", "replace").strip()


def _ssl_context():
    import ssl
    try:  # a bundled Python on macOS can't see the system's certificates
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def fetch_releases():
    """GitHub's releases list, newest first: one request (Windows: curl.exe; Mac: urllib)."""
    if sys.platform == "win32":
        code, out, err = _run([_system_tool("curl.exe"), "-sSL", "--max-time", "20", "-A", USER_AGENT,
                               "-H", "Accept: application/vnd.github+json", RELEASES_URL], timeout=40)
        if code != 0:
            raise UpdateError(f"couldn't reach GitHub ({err or f'curl exit {code}'})")
        return out.decode("utf-8", "replace")  # (an error object comes back too: pick() reports it)
    import urllib.error
    import urllib.request
    request = urllib.request.Request(RELEASES_URL, headers={"User-Agent": USER_AGENT,
                                                            "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
            return response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:  # GitHub's error object (e.g. rate limit) is in the body
        return exc.read().decode("utf-8", "replace")
    except OSError as exc:
        raise UpdateError(f"couldn't reach GitHub ({exc})") from None


def check(current_version):
    """Pick or None (the running build is the newest). Raises UpdateError."""
    return pick(fetch_releases(), current_version)


def updates_dir():
    """Vault's own data folder for downloads: %LOCALAPPDATA%\\Vault\\updates, or on a Mac
    ~/Library/Application Support/Vault/updates."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Vault"
    else:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Vault"
    return base / "updates"


def download(p):
    """Downloads `p`'s file into updates_dir() and checks it; its path. A file whose SHA-256 isn't the
    one GitHub publishes is deleted and nothing is installed (UpdateError)."""
    folder = updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / asset_name(p.tag)
    target.unlink(missing_ok=True)
    try:
        if sys.platform == "win32":
            code, _out, err = _run([_system_tool("curl.exe"), "-fsSL", "--max-time", "900", "-A", USER_AGENT,
                                    "-o", str(target), p.url], timeout=960)
            if code != 0:
                raise UpdateError(f"the download failed ({err or f'curl exit {code}'})")
        else:
            import urllib.request
            request = urllib.request.Request(p.url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=60, context=_ssl_context()) as response, \
                    open(target, "wb") as f:
                shutil.copyfileobj(response, f, 1 << 20)
        got = sha256_file(target)
    except (OSError, subprocess.SubprocessError) as exc:
        target.unlink(missing_ok=True)
        raise UpdateError(f"the download failed ({exc})") from None
    except UpdateError:
        target.unlink(missing_ok=True)
        raise
    if got != p.sha256:
        target.unlink(missing_ok=True)
        raise UpdateError(f"the download doesn't match GitHub's fingerprint for it (got {got[:12]}…, "
                          f"expected {p.sha256[:12]}…), so it was deleted and nothing was installed")
    return target


# ---------------------------------------------------------------- Windows

def running_folder():
    """The folder this Vault.exe runs from (its build, Vault.ini and backups)."""
    return Path(sys.executable).resolve().parent


def unpack(zip_path, tag):
    """Unpacks a downloaded Windows zip (Windows' own tar.exe); the folder holding the new Vault.exe."""
    out = zip_path.parent / f"Vault-{tag}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    code, _out, err = _run([_system_tool("tar.exe"), "-xf", str(zip_path), "-C", str(out)], timeout=300)
    zip_path.unlink(missing_ok=True)
    build = out / "Vault"
    if code != 0 or not (build / "Vault.exe").is_file() or not (build / "_internal").is_dir():
        raise UpdateError(f"the download didn't unpack as a Vault build ({err or 'no Vault.exe'})")
    return build


def _build_files(folder):
    """A build's files, relative to its folder: Vault.exe, README.txt and everything in _internal."""
    files = []
    for name in BUILD_FILES:
        path = folder / name
        if path.is_file():
            files.append(Path(name))
        elif path.is_dir():
            files += [f.relative_to(folder) for f in path.rglob("*") if f.is_file() and not f.name.endswith(OLD)]
    return files


def install_files(new, dest):
    """Puts the build in `new` into `dest` (the running Vault's folder), all or nothing.

    Files of the old build are renamed to *.old first (Windows lets running programs and loaded
    libraries be renamed, not overwritten); old files the new build doesn't have go the same way. If
    any step fails, everything is put back as it was. Only build files are touched: never Vault.ini,
    backups or anything else in the folder."""
    new, dest = Path(new), Path(dest)
    incoming = _build_files(new)
    outgoing = set(_build_files(dest)) | {f for f in incoming if (dest / f).exists()}
    moved, copied = [], []
    try:
        for rel in sorted(outgoing):
            src = dest / rel
            old = src.with_name(src.name + OLD)
            if old.exists():
                old.unlink()  # a leftover from an earlier update that's no longer in use
            src.rename(old)
            moved.append((src, old))
        for rel in incoming:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(new / rel, target)
            copied.append(target)
    except OSError as exc:
        for target in copied:
            target.unlink(missing_ok=True)
        for src, old in reversed(moved):
            try:
                old.rename(src)
            except OSError:
                pass
        raise UpdateError(f"couldn't replace Vault's files in {dest} ({exc}); nothing was changed") from None


def remove_leftovers(folder=None):
    """At start-up: deletes the *.old files an earlier update left (in use then, free now)."""
    folder = Path(folder) if folder else running_folder()
    for name in BUILD_FILES:
        path = folder / name
        old = path.with_name(name + OLD)
        candidates = [old] + (list(path.rglob("*" + OLD)) if path.is_dir() else [])
        for f in candidates:
            try:
                if f.is_file():
                    f.unlink()
            except OSError:
                pass  # still in use (another Vault running from here): next time


def folder_writable(folder):
    try:
        probe = Path(folder) / f".vault-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def hand_over(new, dest):
    """Starts the new build's Vault.exe to install itself into `dest` once this Vault has quit (its
    files are in use until then: Python keeps some open, so they can't even be renamed). For a folder
    only an administrator can change (e.g. in Program Files) Windows asks for permission first.
    The caller quits next. Raises UpdateError if it couldn't be started (e.g. permission refused)."""
    args = ["--install-update", str(new), str(dest), str(os.getpid())]
    exe = str(Path(new) / "Vault.exe")
    if folder_writable(dest):
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([exe, *args], creationflags=flags, close_fds=True, cwd=str(new))
        return
    import ctypes
    # ShellExecuteW returns a value above 32 once the user has agreed and it has started
    if ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, subprocess.list2cmdline(args), str(new), 0) <= 32:
        raise UpdateError("Windows didn't allow the update (administrator permission was refused)")


def finish_install(new, dest, pid):
    """`Vault.exe --install-update <new> <dest> <pid>`, the new build, started by hand_over(): waits for
    the old Vault to quit, copies itself into `dest` (all or nothing), then starts Vault from there:
    the new one, or the old one, untouched, if the copy failed (saying why). Exit code."""
    wait_for_exit(pid)
    try:
        install_files(new, dest)
        remove_leftovers(dest)  # nothing is in use now
        code = 0
    except UpdateError as exc:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f"{exc}\n\nVault will open as it was.", "Vault wasn't updated", 0x30)
        code = 1
    exe = str(Path(dest) / "Vault.exe")
    import ctypes
    if ctypes.windll.shell32.IsUserAnAdmin():  # (asked for administrator rights): start Vault as the user
        subprocess.Popen([_system_tool("..\\explorer.exe"), exe], close_fds=True)
    else:
        subprocess.Popen([exe], creationflags=0x00000008 | 0x00000200, close_fds=True, cwd=str(dest))
    return code


def clean_downloads(seconds=60):
    """At start-up (on a worker thread): deletes what earlier updates downloaded. Right after an
    update the new build's installer step, which runs from there, may still be closing: so it tries
    again every second for a while, then leaves the rest to the next start."""
    import time
    folder = updates_dir()
    if folder in running_folder().parents:
        return  # (a Vault run from the download folder itself)
    end = time.monotonic() + seconds
    while folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists() or time.monotonic() > end:
            break
        time.sleep(1)
    try:
        folder.parent.rmdir()  # Vault's data folder too, if nothing else is in it
    except OSError:
        pass


def wait_for_exit(pid, seconds=60):
    """In the new build: waits for the old Vault to quit (it saves its settings as it closes)."""
    if sys.platform != "win32":
        return
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if handle:
        kernel32.WaitForSingleObject(handle, int(seconds * 1000))
        kernel32.CloseHandle(handle)


# ---------------------------------------------------------------- Mac

def running_app():
    """The Vault.app this runs from, or None (e.g. run from source)."""
    for parent in Path(sys.executable).resolve().parents:
        if parent.suffix == ".app":
            return parent
    return None


def _mac(args, what):
    code, _out, err = _run(args, timeout=600)
    if code != 0:
        raise UpdateError(f"{what} failed ({err or f'exit {code}'})")


def install_mac(dmg, tag):
    """Mounts the dmg read-only, copies Vault.app beside the running one, checks its signature, then
    swaps it in. Returns the app to relaunch. Raises UpdateError (the running app is left as it was)."""
    app = running_app()
    if app is None:
        raise UpdateError("this Vault isn't running from Vault.app; open the dmg from GitHub and install it by hand")
    parent = app.parent
    if not os.access(parent, os.W_OK):
        raise UpdateError(f"macOS doesn't let Vault replace itself in {parent}; open the dmg from GitHub "
                          "and drag Vault there instead")
    mount = Path(dmg).parent / f"mount-{tag}"
    shutil.rmtree(mount, ignore_errors=True)
    mount.mkdir(parents=True)
    _mac(["/usr/bin/hdiutil", "attach", str(dmg), "-nobrowse", "-readonly", "-mountpoint", str(mount)],
         "opening the disk image")
    staged = parent / f".Vault-{tag}.app"
    try:
        new_app = mount / "Vault.app"
        if not new_app.is_dir():
            raise UpdateError("the disk image has no Vault.app")
        shutil.rmtree(staged, ignore_errors=True)
        _mac(["/usr/bin/ditto", str(new_app), str(staged)], "copying the new Vault")
        _mac(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(staged)], "checking the new Vault's signature")
    except UpdateError:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    finally:
        _run(["/usr/bin/hdiutil", "detach", str(mount), "-force"], timeout=120)
        shutil.rmtree(mount, ignore_errors=True)
        Path(dmg).unlink(missing_ok=True)
    old = parent / ".Vault-old.app"
    shutil.rmtree(old, ignore_errors=True)
    try:
        app.rename(old)
        try:
            staged.rename(app)
        except OSError:
            old.rename(app)
            raise
    except OSError as exc:
        shutil.rmtree(staged, ignore_errors=True)
        raise UpdateError(f"couldn't swap in the new Vault ({exc}); this one was kept") from None
    return app  # (the old one, still running, is deleted by relaunch_mac once it has quit)


def relaunch_mac(app):
    """Once this process has quit (a small shell waits for it), deletes the old app it ran from and
    opens the new one."""
    old = Path(app).parent / ".Vault-old.app"
    subprocess.Popen(["/bin/sh", "-c", 'while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; '
                      '/bin/rm -rf "$2"; /usr/bin/open "$0"', str(app), str(os.getpid()), str(old)],
                     start_new_session=True, close_fds=True)


def remove_mac_leftovers():
    """At start-up: an old or half-copied app an interrupted update left beside Vault.app."""
    app = running_app()
    if app is None:
        return
    for leftover in app.parent.glob(".Vault-*.app"):
        shutil.rmtree(leftover, ignore_errors=True)


# ---------------------------------------------------------------- `Vault update`

def cli(current_version):
    """`Vault update`: checks and reports, never installs. Exit 0: up to date; 10: newer available; 1: error."""
    if sys.platform == "win32" and sys.stdout is None:
        import ctypes  # Vault.exe has no console of its own: write to the one it was started from
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8")
            sys.stderr = sys.stdout
    try:
        p = check(current_version)
    except UpdateError as exc:
        print(f"Couldn't check for updates: {exc}")
        return 1
    if p is None:
        print(f"You have the newest build (v{current_version}).")
        return 0
    print(f"{p.tag} is available (this is v{current_version}). To install it, open Vault and use "
          f"{'Vault > Check for Updates…' if sys.platform == 'darwin' else 'Settings > Updates'}.")
    return 10

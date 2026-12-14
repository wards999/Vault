# 0001: Updates on request, never by themselves

Status: accepted (Vault 1.6.0). Modelled on Glass's ADR 0044 of the same name.

## Decision

Vault updates itself only when the user asks, in two steps, and only with a file whose SHA-256 matches
the one GitHub publishes for it.

- **Nothing happens on its own.** No checks at start-up or on a timer, no downloads or installs in the
  background. Only a button press starts anything.
- **Check** (Settings → Updates → *Check for updates*; on a Mac also *Vault → Check for Updates…*; on
  Windows also `Vault.exe update`, which only checks and reports, never installs) makes one request:
  `GET https://api.github.com/repos/wards999/Vault/releases?per_page=20`.
  `updater.pick()` chooses the newest release that is not a draft, has a tag `vX.Y.Z` compared as
  numbers (so v1.5.10 > v1.5.9) newer than the running `VERSION`, and has this platform's file,
  `Vault-<tag>-windows.zip` or `Vault-<tag>-mac.dmg`, with a `digest` (`sha256:<64 hex>`). Files
  without a digest are skipped. An error object from GitHub (e.g. the rate limit) is shown as
  "GitHub said: <message>". The result is "You have the newest build (v…)" or "<tag> is available"
  with *Update now* / *Later*. The choosing has no network access and is unit-tested with sample
  answers (`tests/test_updater.py`).
- **Update now** downloads into Vault's own data folder (`%LOCALAPPDATA%\Vault\updates`;
  `~/Library/Application Support/Vault/updates`), computes the SHA-256 and compares it with the
  digest. On a mismatch the file is deleted, nothing is installed, and the user is told. Unsaved
  edits are saved before Vault quits.
  - **Windows** (Windows' own `curl.exe` and `tar.exe`): the zip is unpacked, then the running Vault
    hands over to the *new* build (`Vault.exe --install-update <new> <folder> <pid>`) and quits. The
    new build waits for the old process to end, copies its files (`Vault.exe`, `README.txt`,
    `_internal\`) into the folder Vault runs from, all or nothing, and starts Vault from there.
    Vault is portable (no service, no installer), so "installed" means that folder: it holds the
    user's `Vault.ini` and backups, which are never touched. Replaced files are renamed `*.old` first
    and deleted once the copy is done. If the folder needs administrator rights
    (e.g. Program Files), Windows asks before the new build runs. If the copy fails, everything is put
    back, the user is told why, and the old Vault opens.
  - **Mac** (Python's urllib in place of URLSession): `hdiutil attach -nobrowse -readonly`, `ditto`
    the `.app` beside the running one, `codesign --verify --deep --strict` the copy, swap it in place
    of the running app, unmount, and relaunch through a small shell that waits for the old process to
    quit, then `open`s the new one. If the app's folder isn't writable, the user is told to open the
    dmg from GitHub and drag Vault there by hand. The old app is deleted by that shell once the old
    process has quit (deleting it while it runs could crash it before the restart).
- **Tidying up:** nothing is left behind. The download is deleted once unpacked or mounted; the new
  Vault deletes the updates folder as it starts (retrying for a minute, as the installer step runs
  from there and may still be closing) and any old or half-copied app an interrupted update left.
- **Run from source** (`python vault.py`), it only checks and says to `git pull`.

## Why

- A password manager must not change under the user without being asked, nor phone home unasked.
- The two steps keep the check cheap and harmless; only the second step changes anything.
- No code signing (no Authenticode, no Developer ID; the Mac build is ad-hoc signed). The trust model
  is: the file comes from this repository's releases over HTTPS, its SHA-256 matches the digest
  GitHub computed when the file was uploaded, and the user pressed the button. Vault needs no macOS
  permissions (Screen Recording, Accessibility…), so the ad-hoc signature changing between builds
  costs nothing.
- Why the new build installs itself on Windows: the running Vault (Python) keeps some of its own
  files open without sharing, so they can't be replaced or even renamed while it runs.

## Release side

- Every release is tagged `v<VERSION>` and publishes `Vault-v<VERSION>-windows.zip` and
  `Vault-v<VERSION>-mac.dmg` (`.github/workflows/build.yml`). GitHub adds each asset's digest.
- `VERSION` in `vault.py` is the tag without the `v` (CI refuses a tag that doesn't match), so
  "newer than the running build" works.

## Testing

- Unit: `tests/test_updater.py` (choosing: newer/older/draft/missing file/missing digest/error
  answer; the hash check; in-place replacement keeping `Vault.ini` and backups; putting everything
  back when a file can't be moved) and `tests/test_update_ui.py` (nothing asked of GitHub until the
  button; each answer shown; *Later* downloads nothing; *Update now* hands over and quits).
- The first real end-to-end test is updating from the first release with this feature to the next
  one: a Windows Vault can only install a build that itself knows `--install-update`, so 1.5.7 and
  earlier can't be updated this way (download them by hand once).
- Done by hand on Windows before release: a local 1.5.6 build, running with a `Vault.ini` and a
  backup, handed over to a local 1.5.9 build; the folder then ran 1.5.9 with both kept. The Mac path
  can only be tried on a Mac.

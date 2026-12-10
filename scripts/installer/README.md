# TanCat for Windows: build, publish, verify

The installer is `TanCat-Setup.exe`, built by `build.ps1` from `tancat.iss` around
`bootstrap.ps1` and `TanCat.cmd`. It installs per user, adds a Start-menu shortcut and a user
PATH entry, and runs the same `uv tool install` a person would.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\installer\build.ps1
```

It finds Inno Setup 6 in this order - the per-user install, Program Files (x86), Program Files,
then PATH - and prints which one it used. It writes `dist\TanCat-Setup.exe` and
`dist\TanCat-Setup.sha256`, and prints the path, the byte count, the version and the SHA-256.

`dist/` is gitignored: the artefact is never committed.

## Deterministic bytes

Two things had to be pinned, and both were measured (t-1669):

1. **Line endings.** The payloads (`bootstrap.ps1`, `TanCat.cmd`) are pinned to CRLF in
   `.gitattributes`. Before that, a CRLF checkout built 2,104,011 bytes and an LF checkout
   2,103,990 (d-0212).
2. **Timestamps.** `build.ps1` copies the payloads and the `.iss` into a fixed staging directory
   and sets their timestamps to a constant, because Inno Setup embeds each source file's time.
   Without it, three checkouts of one commit built three different installers, each stable within
   its own directory.

With both, two clean checkouts of the same commit build byte-identical installers. Re-prove it
whenever the payloads or the build script change: build in two checkouts and compare the SHA-256.

**Concurrent builds.** Each run stages into `%TEMP%\tancat-installer-build-<pid>`, compiles into
that run's own output folder, then copies the finished file into `dist\` - so two builds at once
both succeed and both produce the same bytes, and the staging folder is removed when the run ends,
success or failure (d-0214).

## Where the artefact lives

A **GitHub Release asset**, never the repository and never a pull-request attachment:

| | |
|---|---|
| release | the version's tag, `v<version>` (for this build, `v0.1.2`) |
| asset | `TanCat-Setup-<version>.exe` (for this build, `TanCat-Setup-0.1.2.exe`) |
| download URL | `https://github.com/tancat-ai/tancat/releases/download/v<version>/TanCat-Setup-<version>.exe` |

The `v0.1.2` release already exists (2026-11-29, with the wheel and the sdist), so the installer is
**amended into it**, not a new release created for it. Publishing is the owner's step and needs his
approval; nothing in this repository uploads anything.

## The hash on the page

**The fingerprint is written from the built file, never typed.** After a build, run:

```powershell
uv run python scripts\installer\write_fingerprint.py           # writes the value into both pages
uv run python scripts\installer\write_fingerprint.py --check   # verifies, changes nothing
```

It rewrites the marked block in `landing/install.html` and the PDF source from the SHA-256 of
`dist\TanCat-Setup.exe`. With no built file the block says the build is not published yet, so a page
that offers a download never promises a number it does not print. Regenerate the PDF after it
(`python scripts/maintenance/make_landing_assets.py`). A hash for a file nobody can download yet is not
checkable, and a typed one goes stale silently, so the page says the hash is published beside the
download until the release exists.

## What an uninstall does

- stops the app (by the pid `bootstrap.ps1` wrote), removes `{app}`, the Start-menu and desktop
  shortcuts, the Add/Remove Programs entry, and the one PATH segment it added;
- asks about `%USERPROFILE%\.ai-test-gen` by name, listing what is in it (licence key, settings,
  local config key, last-run record, doctor log). **Default is keep.**
- never deletes a workspace: it offers to open the folder instead.

## Signing

Nothing is signed. An EV certificate does not bypass SmartScreen; reputation does. Until then the
page carries the SHA-256 and the "More info, then Run anyway" path.

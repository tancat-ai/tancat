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

The payloads (`bootstrap.ps1`, `TanCat.cmd`) are pinned to CRLF in `.gitattributes`, so the same
commit produces the same installer on any checkout. Before that pin, a CRLF checkout built
2,104,011 bytes and an LF checkout 2,103,990 (d-0212). If you change the payloads, rebuild twice
from two clean checkouts of the same commit and confirm the hashes match before publishing.

## Where the artefact lives

A **GitHub Release asset**, never the repository and never a pull-request attachment:

| | |
|---|---|
| release | the version's tag, `v<version>` (for this build, `v0.1.2`) |
| asset | `TanCat-Setup-<version>.exe` (for this build, `TanCat-Setup-0.1.2.exe`) |
| download URL | `https://github.com/tancat-ai/tancat/releases/download/v<version>/TanCat-Setup-<version>.exe` |

Publishing is the owner's step and needs his approval. Nothing in this repository uploads it.

## The hash on the page

The page does not carry a typed hash. `build.ps1` prints the SHA-256 and writes it to
`dist\TanCat-Setup.sha256`; the release step copies that value beside the download and into
`landing/install.html` and its PDF source. A hash for a file nobody can download yet is not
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

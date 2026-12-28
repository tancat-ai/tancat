# TanCat for Windows: build, publish, verify

The installer is `TanCat-Setup.exe`, built by `build.ps1` from `tancat.iss` around
`bootstrap.ps1` and `TanCat.cmd`. It installs per user, adds a Start-menu shortcut and a user
PATH entry, and runs the same `uv tool install --python 3.14 "tancat[pdf,ocr]"` a person would, so PDF upload and scanned-page OCR work without extra commands.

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
| release | the version's tag, `v<version>` |
| asset | **`TanCat-Setup.exe`** - no version in the name, and that is load-bearing |
| download URL | **`https://github.com/tancat-ai/tancat/releases/latest/download/TanCat-Setup.exe`** |

The recorded build/upload state is in `scripts/installer/artifact.json`. No installer build or
upload is recorded for 1.0.0 yet (`build` not-built, `release` not-uploaded), so the pages say
version 1.0.0 is not published yet. A built installer is **amended into that version's release
asset**; the wheel and the sdist are untouched. Publishing is the owner's step and needs his
approval; nothing in this repository uploads anything.

**The asset name must stay `TanCat-Setup.exe`.** The page links the `latest` release, not a versioned
address, so the name is what makes that link keep resolving across releases. The version belongs in
`artifact.json` and on the page, not in the file name.

**After an upload, rerun the writer with `--from-release`** (see below): it hashes the file the
download address serves, so the page's number belongs to the file a buyer gets.

## The hash on the page

**The fingerprint is written from the built file, never typed.** After a build, run:

```powershell
uv run python scripts\installer\write_fingerprint.py --from-release   # after an upload: hash the served file
uv run python scripts\installer\write_fingerprint.py                  # local only: hash dist\TanCat-Setup.exe
uv run python scripts\installer\write_fingerprint.py --check          # offline verification, changes nothing
```

`--from-release` is the one that must follow an upload: it downloads `TanCat-Setup.exe` from the
download address the page links, hashes **that** file, and writes the block plus the `release` record.
The plain mode hashes the local build and writes the `build` record; with no built file the block says
the build is not published yet, so a page that offers a download never promises a number it does not
print. Regenerate the PDF after it (`python scripts/maintenance/make_landing_assets.py`). `--check`
fails when the build on the machine is newer than the recorded upload - the case where a rebuild
changed the artefact and nobody reran `--from-release` - and it compares the pages against
`artifact.json`. A hash for a file nobody can download yet is not checkable, and a typed one goes stale
silently, so the page says the hash is published beside the
download until the release exists.

## What an uninstall does

- stops the app (by the pid `bootstrap.ps1` wrote), removes `{app}`, the Start-menu and desktop
  shortcuts, the Add/Remove Programs entry, and the one PATH segment it added;
- asks two boxes: first `Remove TanCat from this account?`; then whether to also delete the
  licence and saved settings in `%LOCALAPPDATA%\TanCat`, naming the folder without listing
  its contents. **Default is No / keep**, and a silent uninstall keeps them too. Choosing Yes
  deletes the **whole** `%LOCALAPPDATA%\TanCat` folder, not only licence/settings: it also
  removes state data (`evidence/run_results.sqlite`, `rag_store.db`, `.usage_ledger.json`,
  `flow_memory.json`, caches) and any older runs or `generated_tests` stored there.
- never deletes your workspace: new generated tests, runs, evidence and reports live in
  `Documents\TanCat` (or `TANCAT_ARTEFACTS_ROOT`) and are left untouched.

## Signing

Nothing is signed. An EV certificate does not bypass SmartScreen; reputation does. Until then the
page carries the SHA-256 and the "More info, then Run anyway" path.

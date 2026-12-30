---
description: TanCat administrator setup - where files are kept, how to move them, PDF OCR, the browser folder and the licence file on shared or offline machines.
---

# Administrator setup

This page is for IT or whoever sets up TanCat on a shared or offline machine.
Normal use needs none of these settings.

## Where TanCat keeps your files

By default TanCat keeps app data in the Windows app-data folder and saved tests
and run reports in the Documents folder. The app-data folder is not in
Documents, so settings, learned locators and run history do not mix with your
own files.

| What | Default location (Windows) |
|---|---|
| App data: settings, learned locators and run history | `%LOCALAPPDATA%\TanCat\` - run history is `evidence\run_results.sqlite` and learned locators are `evidence\rag_store.db` |
| Licence file | `%LOCALAPPDATA%\TanCat\licence.json`, unless `TANCAT_LICENCE_FILE` is set |
| Saved test packages | `Documents\TanCat\runs\<run-id>\package\` |
| Run reports and evidence | `Documents\TanCat\runs\<run-id>\` |

A named project adds `<project>\` under the app-data and saved-files folders. For example the saved test packages
for project `shop` are in `Documents\TanCat\shop\runs\<run-id>\package\`.

These folder overrides are set with environment variables before TanCat starts; they are not edited in Settings:

- `TANCAT_ARTEFACTS_ROOT` moves only saved tests and run reports (the Documents
  side).
- `TANCAT_STORAGE_ROOT` (or the older `AITEST_STORAGE_ROOT`) keeps all app data
  and saved work under one folder.
- `TANCAT_WORKSPACE` selects the project name under those folders.

## PDF reading and OCR

TanCat reads text already inside a PDF first and uses OCR only for scanned pages.
The choice in Settings > Browser & OCR is saved for normal use.

`OCR_BACKEND` is the fallback used when no choice is saved in Settings:

- `auto` - read text already in the PDF, then OCR for scanned pages.
- `cpu` - run OCR on this computer's processor.
- `power` - run OCR on a compatible graphics card (CUDA or ROCm). If the machine
  has no compatible graphics card, the Power option is hidden.

## Browser folder

`PLAYWRIGHT_BROWSERS_PATH` points TanCat at a browser folder kept somewhere else,
such as a shared or preinstalled Chromium folder. Leave it unset to use the
normal Playwright browser location.

## Licence file

`TANCAT_LICENCE_FILE` sets where TanCat looks for your licence file. Use it on a
shared machine or a local headless run when the licence file is kept outside the default
app-data folder. See [Licensing and tiers](licensing.md).

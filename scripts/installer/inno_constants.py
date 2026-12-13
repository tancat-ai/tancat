#!/usr/bin/env python3
"""Refuse an installer constant that Inno Setup does not define (j-0406, d-0260).

**Why a static guard and not the compiler.** Inno Setup's compiler accepts `{...}` in a
message or an `ExpandConstant` call without knowing whether the constant exists: the
check happens when the installer runs, and an unknown one becomes
`Runtime error: internal error: Unknown constant "userprofile"` - which is what a buyer
saw twice on 2026-12-12, from the uninstaller's "delete the licence folder too?" prompt.
The uninstaller died before showing the question, so every uninstall on every machine
stopped there. `ISCC` exits 0 on that source, so the build cannot be the check either:
this file is.

**How it decides.** Every `{...}` token in the installer sources (`.iss`, `.isl`) is
matched against :data:`KNOWN_CONSTANTS`, the set of constants Inno Setup 6 documents, and
against the forms that are never a fixed name:

- `{%NAME}` - an environment variable;
- `{#NAME}` / `{#emit ...}` - the preprocessor;
- `{code:...}`, `{param:...}`, `{reg:...}`, `{cm:...}`, `{drive:...}` - a call with an
  argument, allowed by prefix.

A name that is missing is reported with its file and line, so the build fails naming the
place to fix - not with "an error somewhere in the installer".

**Keeping the list honest.** The list is deliberately generous: the cost of a false
alarm is one line added here, with the Inno help page in the commit message. The cost of a
missing entry is a buyer's uninstaller dying, which is what this file exists to prevent.

Run it directly (`python scripts/installer/inno_constants.py`) or let `build.ps1` run it
before it compiles. Exit 0 when clean, 1 when something is missing, naming each one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

__all__ = [
    "CONSTANT_MEANINGS",
    "KNOWN_CONSTANTS",
    "CALL_PREFIXES",
    "scan_text",
    "scan_paths",
    "main",
]

INSTALLER_DIR = Path(__file__).resolve().parent
SOURCES = ("*.iss", "*.isl")

#: Inno Setup 6's constants that name a folder, a file, a command or a language value.
#: Grouped the way Inno's own help groups them, so a reader can check one line at a time.
KNOWN_CONSTANTS: frozenset[str] = frozenset(
    {
        # This application and this installation
        "app",
        "appdata",
        "appfavorites",
        "appuser",
        "installmode",
        "language",
        "src",
        "srcexe",
        "group",
        "olddata",
        "exe",
        "uninstallexe",
        "log",
        "cmd",
        # Folders per user
        "userpf",
        "userappdata",
        "localappdata",
        "usertemp",
        "tmp",
        "userprograms",
        "userstartmenu",
        "userstartup",
        "userdesktop",
        "userdocs",
        "usercf",
        "usertemplates",
        "userfonts",
        "userfavorites",
        # Folders for all users
        "commonappdata",
        "commonpf",
        "commonpf32",
        "commonpf64",
        "commoncf",
        "commoncf32",
        "commoncf64",
        "commondocs",
        "commonprograms",
        "commonstartmenu",
        "commonstartup",
        "commondesktop",
        "commontemplates",
        "commonfonts",
        "commonfavorites",
        # Automatic scope (per-user or per-machine, whichever this install is)
        "autopf",
        "autocf",
        "autoappdata",
        "autoprograms",
        "autostartmenu",
        "autostartup",
        "autodesktop",
        "autodocs",
        "autotemplates",
        "autofonts",
        "autofavorites",
        # The machine
        "win",
        "sys",
        "sysnative",
        "syswow64",
        "systemdrive",
        "sd",
        "commonfonts32",
        # Registry shorthand
        "reg",
        "hkcu",
        "hklm",
        "hkcr",
        "hkcc",
        "hku",
        "users",
        # Miscellaneous Inno values that look like constants in a message
        "cm",
        "code",
        "param",
        "drive",
        "change",
        "changeuser",
        "wizard",
        "compiler",
    }
)

#: What the constants most likely to be confused for "the user's home" actually mean, in Inno
#: Setup 6. This list exists because two of them look interchangeable and are not: `{userpf}` is
#: User Program Files, not the profile, and a prompt built on it named
#: `C:\Users\<name>\AppData\Local\Programs\.ai-test-gen` while the product kept its licence in
#: `C:\Users\<name>\.ai-test-gen` (d-0269). Read this before reaching for one.
CONSTANT_MEANINGS: dict[str, str] = {
    "userpf": "{localappdata}\\Programs - User Program Files. NOT the user's profile folder.",
    "userappdata": "%APPDATA% (Roaming) - where an app keeps settings, not the profile root.",
    "localappdata": "%LOCALAPPDATA% (Local) - machine-local app data, where TanCat keeps its own folder.",
    "userdocs": "The user's Documents folder - a document location, not the profile root.",
    "pf": "Program Files for the machine. Not per-user, and never the data folder.",
    "app": "Where this installer installs. It is not where the product keeps its licence.",
    "userprofile": "NOT an Inno constant: the profile is `{%USERPROFILE}` (the environment form).",
}

#: Forms that carry an argument after a colon and are defined by prefix, not by name.
CALL_PREFIXES: tuple[str, ...] = ("code:", "param:", "reg:", "cm:", "drive:")

_TOKEN = re.compile(r"\{([^{}]*)\}")
#: A quoted string in an Inno script. Two forms, and both hold constants: a single-quoted
#: Pascal string (`ExpandConstant('{userpf}')`, a message) and a double-quoted section
#: parameter (`Name: "{group}\..."`). A constant only ever appears inside a string, while a
#: comment (`; ...`, `// ...`, or Pascal `{ ... }` in [Code]) is outside them - so scanning
#: strings, and nothing else, cannot mistake a comment for a constant. A scan of the
#: single-quoted form alone was the first version of this guard, and it passed a
#: double-quoted `"{userprofile}"` without a word.
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")


def _bare_name(token: str) -> str:
    """The constant name inside one `{...}` token, lower-cased, or "" for an allowed form."""
    inner = token.strip()
    if not inner:
        return ""
    if inner[0] in "#%" and ":" not in inner[:2]:
        # {#Preprocessor} and {%ENVVAR} are never a fixed name.
        return ""
    if inner.split(":", 1)[0].lower() + ":" in CALL_PREFIXES:
        return ""
    return inner.split(":", 1)[0].split(",", 1)[0].strip().lower()


def scan_text(text: str, *, name: str = "<text>") -> list[tuple[str, int, str]]:
    """``(file, line, constant)`` for every token whose name Inno does not define."""
    found: list[tuple[str, int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for quoted in _QUOTED.finditer(line):
            # A doubled brace is an escaped literal brace in an Inno message, not a constant.
            text_only = quoted.group(0).replace("{{", " ").replace("}}", " ")
            for match in _TOKEN.finditer(text_only):
                bare = _bare_name(match.group(1))
                # A constant name is one word; a comment phrased as a brace group is not.
                if bare and " " not in bare and bare not in KNOWN_CONSTANTS:
                    found.append((name, lineno, bare))
    return found


def scan_paths(paths: list[Path]) -> list[tuple[str, int, str]]:
    """Scan installer sources. Only ``.iss`` and ``.isl`` are installer source."""
    found: list[tuple[str, int, str]] = []
    for path in paths:
        if path.suffix.lower() not in (".iss", ".isl"):
            continue
        found.extend(scan_text(path.read_text(encoding="utf-8", errors="replace"), name=str(path)))
    return found


def sources(installer_dir: Path = INSTALLER_DIR) -> list[Path]:
    """Every installer source beside this file."""
    return sorted(path for pattern in SOURCES for path in installer_dir.glob(pattern))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    paths = [Path(a) for a in args] if args else sources()
    bad = scan_paths(paths)
    if bad:
        print("Installer sources use a constant Inno Setup does not define:")
        for name, line, constant in bad:
            print(f"  {name}:{line}: {{{constant}}}")
        print(
            "An unknown constant compiles and then fails at run time with "
            '"internal error: Unknown constant", which is how the uninstaller died before '
            "asking its own question (d-0260)."
        )
        print(
            "Fix: use the Inno name - {userpf} is the user profile folder, {%USERPROFILE} is the "
            "environment variable - or, if Inno Setup 6 really defines it, add it to "
            "KNOWN_CONSTANTS in scripts/installer/inno_constants.py with the help page that says so."
        )
        return 1
    checked = ", ".join(p.name for p in paths) or "(none)"
    print(f"Installer constants are defined: {checked}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

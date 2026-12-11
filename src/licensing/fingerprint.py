"""Which machine this is, in a form that may leave the machine (t-1745).

A licence is sold for one machine. Before this, the stored licence was plain JSON with nothing
tying it to hardware: a copy ran as Pro anywhere (t-1737). This module supplies the tie.

Design, settled with the owner:

* **A set, not a value.** Three stable identifiers are read - the Windows ``MachineGuid``, the
  board's UUID and the CPU identifier - and each is hashed on its own. One changed component (a
  replaced disk, a new dock) then costs one component, not the machine.
* **A shipped salt, not a random per-install one.** The salt is a constant in this file, so a
  reinstall of TanCat on the same machine computes the same values. A random salt would make every
  reinstall look like a new machine, which is the opposite of the promise.
* **No MAC address.** It changes with adapters, docking stations and randomised Wi-Fi addresses.
* **Only salted digests leave.** The raw identifiers are read here, hashed here, and never stored
  in the licence or sent to the relay.

The digest of the set is what the relay sends to the store as the instance name, so a second
machine's activation is refused by the store's own limit and the store's list names the machine.
"""

from __future__ import annotations

import hashlib
import importlib
import subprocess  # noqa: S404 - one local command, no shell, fixed argument list
from typing import Any

#: Shipped constant. Changing it invalidates every licence in force, so it must not change.
SALT = "tancat-machine-identity-v1"

#: The components that decide "same machine". Order is irrelevant; the digest sorts them.
COMPONENTS = ("machine_guid", "board_uuid", "cpu_id")

#: How many components may differ and still count as the same machine. One spare, because a new
#: disk or a new dock should be a repair; two means the board or the installation changed.
ALLOWED_MISMATCHES = 1


def _hash(value: str) -> str:
    return hashlib.sha256(f"{SALT}:{value.strip().lower()}".encode()).hexdigest()[:32]


def _windows_machine_guid() -> str:
    """The installation's MachineGuid, from the registry."""
    try:
        # Imported through importlib so a type checker on Linux (no winreg) sees Any rather than a
        # stub with no attributes. The call is Windows-only and caught below.
        winreg = importlib.import_module("winreg")

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
        return str(value)
    except ImportError, OSError:
        return ""


def _windows_board_uuid() -> str:
    """The board's UUID, through CIM (wmic is deprecated and absent on current Windows)."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-CimInstance Win32_ComputerSystemProduct).UUID",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return (result.stdout or "").strip()
    except OSError, subprocess.SubprocessError:
        return ""


def _windows_cpu_id() -> str:
    """The processor's identifier string, from the registry."""
    try:
        winreg = importlib.import_module("winreg")

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
        return str(value)
    except ImportError, OSError:
        return ""


_READERS = {
    "machine_guid": _windows_machine_guid,
    "board_uuid": _windows_board_uuid,
    "cpu_id": _windows_cpu_id,
}


def components() -> dict[str, str]:
    """The salted digests of every identifier this machine offers, in a fixed order.

    A component whose source is missing is omitted rather than sent empty, so a machine without
    a readable UUID is compared on the components it has.
    """
    found: dict[str, str] = {}
    for name in COMPONENTS:
        try:
            raw = _READERS[name]()
        except Exception:  # noqa: BLE001 - a broken reader must not stop activation
            raw = ""
        if raw:
            found[name] = _hash(raw)
    return found


def digest(values: dict[str, str]) -> str:
    """A stable digest of the set, used as the instance name the store records."""
    joined = "|".join(f"{name}={values[name]}" for name in sorted(values))
    return hashlib.sha256(f"{SALT}:{joined}".encode()).hexdigest()[:32]


def matches(stored: dict[str, Any], live: dict[str, str]) -> bool:
    """True when the live machine is the one the licence was issued to.

    A match on the components most of them share is enough, so replacing one part is a repair. A
    stored set with nothing in common with the live one is another machine.
    """
    if not stored or not live:
        return False
    compared = [name for name in stored if name in live]
    if not compared:
        return False
    differing = [name for name in compared if stored[name] != live[name]]
    # The tolerance is for a *set*: with only one component compared, one difference is the whole
    # set, so it must match exactly. Without this, a machine where only the CPU id reads would
    # accept any other machine whose CPU id reads (t-1753).
    allowed = ALLOWED_MISMATCHES if len(compared) > 1 else 0
    return len(differing) <= allowed


def differing(stored: dict[str, Any], live: dict[str, str]) -> list[str]:
    """The names of the components that do not match, for a message that says why."""
    return [name for name in stored if name in live and stored[name] != live[name]]

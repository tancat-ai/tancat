---
purpose: >
  Which machine this is, in a form that may leave the machine: three stable hardware
  identifiers, each hashed with a shipped salt, so a licence can be tied to one computer
  without the raw identifiers ever being stored or sent.
lines: ~150
created: "2026-12-11"
updated: "2026-12-11"
---

# `src/licensing/fingerprint.py`

## High-Level Purpose

A licence is sold for one machine. Before t-1745 the stored licence was plain JSON with nothing
tying it to hardware, so a copy ran as Pro anywhere (t-1737). This module supplies the tie.

It reads three identifiers, hashes each one on its own, and hands the set to the activation path.
The set - not a single value - is what lets a replaced disk be a repair rather than a new machine.

## What it reads

| Component | Source |
|---|---|
| `machine_guid` | `HKLM\SOFTWARE\Microsoft\Cryptography\MachineGuid` |
| `board_uuid` | `Win32_ComputerSystemProduct.UUID`, through PowerShell CIM (`wmic` is gone from current Windows) |
| `cpu_id` | `ProcessorNameString` under `HARDWARE\DESCRIPTION\System\CentralProcessor\0` |

A component whose source cannot be read is omitted, so a machine with a locked registry is compared
on the parts it has. No MAC address is used: it changes with adapters, docking stations and
randomised Wi-Fi addresses.

## The salt, and why it is a constant

`SALT` is a shipped constant, not a random per-install value. A random salt would make every
reinstall look like a new machine, which is the opposite of the promise. Changing the constant
invalidates every licence in force, so it does not change.

## Functions

| Name | Meaning |
|---|---|
| `components()` | the salted digests this machine offers, in a fixed order |
| `digest(values)` | one stable digest of the set; the relay makes this the store's instance name |
| `matches(stored, live)` | True when at most `ALLOWED_MISMATCHES` (1) components differ |
| `differing(stored, live)` | the names that differ, for a message that says why |

## Privacy

The raw identifiers are read here and hashed here. Only the digests reach the licence file, the
relay, the store's instance name, or a log. `landing/terms.html` says so in one sentence, in the
licensing section.

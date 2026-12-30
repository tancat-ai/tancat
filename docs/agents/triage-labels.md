# Triage Labels

Mapping from canonical triage roles to `State` values used in the active table
in `BACKLOG.md`:

| Role | State | Meaning |
|------|-------|---------|
| `needs-triage` | `open` | Maintainer has accepted it as an active bug/improvement |
| `needs-info` | `needs-info` | Waiting on research or more detail before build |
| `ready-for-agent` | `open` | Fully specified and ready to pick up |
| `ready-for-human` | `decision` | Needs a human/owner choice before work |
| `wontfix` | (removed) | Not actioned; delete the row or keep it in the private archive |

These are table values, not emoji tags and not GitHub labels.

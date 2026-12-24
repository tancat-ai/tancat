# Security Policy

## Supported Versions

The following versions currently receive security updates:

| Version | Supported |
|---------|-----------|
| `main` branch (latest) | Yes |
| Older tagged releases | No - please upgrade to latest |

---

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub Issues.**

If you discover a security vulnerability, report it privately so it can be assessed
and patched before public disclosure. This protects users who may be running the tool.

### How to report

**Option 1 - GitHub Private Vulnerability Reporting (preferred)**

Use GitHub's built-in private reporting:
[Report a vulnerability](https://github.com/tancat-ai/tancat/security/advisories/new)

**Option 2 - Email**

Send details to Cat Tan Operations Ltd, the company that owns TanCat, at
[hello@tancat.dev](mailto:hello@tancat.dev). Do not post them publicly.

### What to include in your report

- A description of the vulnerability and where it exists in the codebase
- Steps to reproduce or a proof-of-concept (if safe to share)
- The potential impact - what could an attacker do?
- Your name / handle if you would like to be credited in the fix

---

## What to Expect

- **Acknowledgement:** Within 48 hours of receipt
- **Initial assessment:** Within 5 business days
- **Fix timeline:** Dependent on severity - critical issues are prioritised immediately
- **Disclosure:** We will notify you before publishing a fix and credit you in the release
  notes unless you prefer to remain anonymous

---

## Scope

Vulnerabilities that are in scope for this policy:

- **Prompt injection** - LLM prompt manipulation that causes unintended code execution
- **Path traversal** - File read/write outside intended directories (e.g. `generated_tests/`, `screenshots/`)
- **Secret exposure** - Leaking API keys, `.env` contents, or credentials through logs or UI
- **Subprocess injection** - Malicious input reaching the Playwright subprocess or `pytest` runner
- **Dependency vulnerabilities** - Critical CVEs in pinned dependencies in `pyproject.toml`

Out of scope:

- Vulnerabilities in third-party services (Ollama, OpenAI, Anthropic, Streamlit hosting)
- Issues only reproducible with full access to the host machine
- Social engineering attacks

---

Maintainers: see [Dependency Management in CONTRIBUTING.md](CONTRIBUTING.md#dependency-management).

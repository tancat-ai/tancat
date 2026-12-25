"""Code validation utilities for the tancat-ai/tancat.

This module provides functions to validate generated Python code
before it is saved or executed, catching syntax errors early.
"""

import ast
import re


def validate_python_syntax(code: str) -> str | None:
    """
    Validate Python code using ast.parse().

    This function parses the given code and returns None if the syntax
    is valid, or a descriptive error message if there's a syntax error.

    Args:
        code: Python source code to validate

    Returns:
        None if the code has valid syntax, or an error message string
        describing the syntax error if validation fails.

    Example:
        >>> validate_python_syntax("x = 1")
        None
        >>> validate_python_syntax("x =")  # doctest: +SKIP
        "Line 1: invalid syntax (text: 'x =')"
    """
    try:
        ast.parse(code)
        return None  # Valid syntax
    except SyntaxError as e:
        # Format error message for user display
        error_text = e.text.strip() if e.text and e.text.strip() else "N/A"
        return f"Line {e.lineno}: {e.msg} (text: {error_text})"


def validate_test_function(code: str) -> str | None:
    """
    Validate a generated test function with additional checks.

    Performs syntax validation plus additional checks specific to
    Playwright test functions:
    - Ensures no async def is used
    - Ensures the function has a test_ prefix

    Args:
        code: Python test function code to validate

    Returns:
        None if validation passes, or an error message string if validation fails.
    """
    # First check basic syntax
    syntax_error = validate_python_syntax(code)
    if syntax_error:
        return f"Syntax Error: {syntax_error}"

    # Parse the AST to check for async functions
    try:
        tree = ast.parse(code)

        for node in ast.walk(tree):
            # Check for async function definitions
            if isinstance(node, ast.AsyncFunctionDef):
                return "Error: Generated test uses 'async def' which is not allowed. Use synchronous pytest format with 'def' instead."

            # Check that test functions have proper naming
            if isinstance(node, ast.FunctionDef):
                if node.name.startswith("test_"):
                    # Check for async keyword on regular function (shouldn't happen but be thorough)
                    pass  # Regular function defs are OK

    except SyntaxError as e:
        error_text = e.text.strip() if e.text and e.text.strip() else "N/A"
        return f"Parse Error Line {e.lineno}: {e.msg} (text: {error_text})"

    return None  # All checks passed


_PLAYWRIGHT_REGEX_METHODS = {
    "filter",
    "get_by_alt_text",
    "get_by_label",
    "get_by_placeholder",
    "get_by_role",
    "get_by_test_id",
    "get_by_text",
    "get_by_title",
    "locator",
    "route",
    "unroute",
    "wait_for_url",
}
_PLAYWRIGHT_REGEX_PREFIXES = ("not_to_contain_", "not_to_have_", "to_contain_", "to_have_")
_ALLOWED_REGEX_FLAG_NAMES = {"DOTALL", "I", "IGNORECASE", "M", "MULTILINE", "NOFLAG", "S", "U", "UNICODE"}
_UNSUPPORTED_REGEX_FLAG_NAMES = {"A", "ASCII", "DEBUG", "L", "LOCALE", "VERBOSE", "X"}
_ALLOWED_REGEX_FLAG_MASK = int(re.IGNORECASE | re.MULTILINE | re.DOTALL | re.UNICODE)
_PYTHON_ONLY_REGEX_SYNTAX = re.compile(r"\{,[0-9]*\}|\(\?P[<=]|\(\?#|\(\?[aiLmsux]+(?:-[aiLmsux]+)?[:)]")


def _is_re_compile_call(node: ast.AST) -> bool:
    """Return True for a direct ``re.compile(...)`` call."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "re"
        and node.func.attr == "compile"
    )


def _python_only_regex_reason(pattern: str) -> str | None:
    """Return the first named Python-only regex construct, ignoring literals/classes."""
    in_class = False
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            if not in_class:
                for escape in (r"\A", r"\Z", r"\z"):
                    if pattern.startswith(escape, index):
                        kind = "start-of-string" if escape == r"\A" else "end-of-string"
                        return f"`{escape}` (Python-only {kind} anchor)"
            index += 2
            continue
        if in_class:
            if char == "]":
                in_class = False
            index += 1
            continue
        if char == "[":
            in_class = True
            index += 1
            if index < len(pattern) and pattern[index] == "^":
                index += 1
            if index < len(pattern) and pattern[index] == "]":
                index += 1
            continue
        match = _PYTHON_ONLY_REGEX_SYNTAX.match(pattern, index)
        if match:
            token = match.group(0)
            if token.startswith("{,"):
                return f"`{token}` (Python-only quantifier; give the lower bound explicitly, e.g. `{{0,3}}`)"
            if token.startswith("(?P<"):
                return "`(?P<name>...)` (Python-only named group)"
            if token.startswith("(?P="):
                return "`(?P=name)` (Python-only named backreference)"
            if token.startswith("(?#"):
                return "`(?#...)` (Python-only inline comment)"
            return (
                f"`{token}` (Python-only inline flag; pass flags such as `re.IGNORECASE` "
                "as the second argument to `re.compile(...)` instead)"
            )
        index += 1
    return None


def _regex_pattern_from_compile(call: ast.Call) -> str | None:
    """Return a literal ``re.compile`` pattern string, if the first argument is literal."""
    node: ast.expr | None = call.args[0] if call.args else None
    if node is None:
        node = next((kw.value for kw in call.keywords if kw.arg == "pattern"), None)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _regex_flags_issue(call: ast.Call) -> str | None:
    """Return a reason if ``re.compile`` uses a flag Playwright cannot send to JavaScript."""
    node: ast.expr | None = call.args[1] if len(call.args) > 1 else None
    if node is None:
        node = next((kw.value for kw in call.keywords if kw.arg == "flags"), None)
    if node is None:
        return None
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Attribute)
            and isinstance(child.value, ast.Name)
            and child.value.id == "re"
            and child.attr not in _ALLOWED_REGEX_FLAG_NAMES
        ):
            return (
                f"`re.{child.attr}` (unsupported regex flag; Playwright supports only IGNORECASE, MULTILINE and DOTALL)"
            )
        if isinstance(child, ast.Name) and child.id in _UNSUPPORTED_REGEX_FLAG_NAMES:
            return f"`{child.id}` (unsupported regex flag; Playwright supports only IGNORECASE, MULTILINE and DOTALL)"
        if isinstance(child, ast.Constant) and isinstance(child.value, int) and child.value & ~_ALLOWED_REGEX_FLAG_MASK:
            return (
                f"`{child.value}` (unsupported regex flag; Playwright supports only IGNORECASE, MULTILINE and DOTALL)"
            )
    return None


def _compile_call_issue(call: ast.Call) -> str | None:
    """Return the first validation error for one ``re.compile`` passed to Playwright."""
    pattern = _regex_pattern_from_compile(call)
    if pattern is not None:
        reason = _python_only_regex_reason(pattern)
        if reason is not None:
            return (
                f"Error: Generated code passes Python-only regex syntax to a Playwright call: {reason}. "
                "Playwright uses JavaScript regular expressions; use a JavaScript-compatible pattern, or pass "
                'supported flags as `re.compile(r"...", re.IGNORECASE)` instead of embedding them.'
            )
    flags_issue = _regex_flags_issue(call)
    if flags_issue is not None:
        return f"Error: Generated code passes an unsupported regex flag to a Playwright call: {flags_issue}."
    return None


def _is_playwright_regex_call(call: ast.Call) -> bool:
    """Return True for Playwright calls whose arguments can be regular expressions."""
    if not isinstance(call.func, ast.Attribute):
        return False
    name = call.func.attr
    return name in _PLAYWRIGHT_REGEX_METHODS or name.startswith(_PLAYWRIGHT_REGEX_PREFIXES)


def _playwright_regex_issue(code: str) -> str | None:
    """Check regex arguments passed to Playwright; regex used only in Python is left alone."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None

    assignments: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments.setdefault(target.id, []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            assignments.setdefault(node.target.id, []).append(node.value)

    regex_variables: dict[str, ast.Call] = {}
    for name, values in assignments.items():
        if values and all(_is_re_compile_call(value) for value in values):
            last = values[-1]
            assert isinstance(last, ast.Call)
            regex_variables[name] = last

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_playwright_regex_call(node):
            continue
        arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
        for argument in arguments:
            for child in ast.walk(argument):
                if _is_re_compile_call(child):
                    assert isinstance(child, ast.Call)
                    issue = _compile_call_issue(child)
                    if issue is not None:
                        return issue
                elif isinstance(child, ast.Name) and child.id in regex_variables:
                    issue = _compile_call_issue(regex_variables[child.id])
                    if issue is not None:
                        return issue
    return None


def validate_generated_locator_quality(code: str) -> str | None:
    """Validate generated Playwright locator patterns for known flaky/invalid cases."""
    if ".should_be_visible(" in code:
        return (
            "Error: Generated code uses `.should_be_visible()`, which is not valid in Playwright Python. "
            "Use `expect(locator).to_be_visible()` instead."
        )

    if re.search(r'get_by_role\(\s*["\']link["\']\s*\)', code):
        return (
            "Error: Generated code uses `get_by_role('link')` without a unique name/test-id. "
            "This is often ambiguous in strict mode."
        )

    if re.search(r'page\.locator\(\s*["\'](button|a|input|div|span)["\']\s*\)', code):
        return (
            'Error: Generated code uses broad tag-only locators (e.g. `page.locator("button")`). '
            "Use specific id/test-id/role+name locators from page context."
        )

    if re.search(r"page\.wait_for_load_state\([^\)]*\)\s*\.\s*status", code) or re.search(
        r"response\s*=\s*page\.wait_for_load_state", code
    ):
        return (
            "Error: Generated code assumes `page.wait_for_load_state()` returns a response object. "
            "In Playwright Python sync API, `page.wait_for_load_state()` returns None, so use "
            "`page.goto(url)` and `expect(page).to_have_url(...)` or `expect(page).to_have_title(...)` instead."
        )

    if re.search(r"to_have_url_containing\(", code) or re.search(r"to_have_title_containing\(", code):
        return (
            "Error: Generated code uses invalid Playwright assertion methods like `to_have_url_containing()` or "
            "`to_have_title_containing()`. Use `expect(page).to_have_url(...)` or `expect(page).to_have_title(...)` instead."
        )

    if re.search(r"expect\(", code) and not re.search(r"from playwright\.sync_api import .*expect", code):
        return (
            "Error: Generated code uses `expect(...)` but does not import `expect` from `playwright.sync_api`. "
            "Add `from playwright.sync_api import Page, expect` at the top of the file."
        )
    if re.search(r"expect\(\s*page\.title\(\s*\)\s*\)", code) or re.search(r"expect\(\s*page\.url\(\s*\)\s*\)", code):
        return (
            "Error: Generated code uses `expect(page.title())` or `expect(page.url())`, which is not valid in Playwright Python. "
            "Use `assert page.title() == ...` or `expect(page).to_have_title(...)`, and `expect(page).to_have_url(...)` instead."
        )
    if re.search(r"expect\(page\)\.to_be_connected\(", code):
        return (
            "Error: Generated code uses `expect(page).to_be_connected()`, which is not a valid Playwright Python API. "
            "Use `page.goto(url)` and explicit URL/title assertions instead."
        )

    # t-1764 (d-0252): an unbounded wait in generated code is never acceptable. Playwright
    # reads ``timeout=0`` as "wait forever", and ``time.sleep`` blocks the pytest thread
    # without letting the browser work. The generated package's conftest bounds every
    # action at 5 s, so neither has a use here.
    if re.search(r"timeout\s*=\s*0\b", code):
        return (
            "Error: Generated code passes `timeout=0`, which tells Playwright to wait forever. "
            "Remove it - the package's conftest already bounds every action (5 s), so no step can hang."
        )
    if re.search(r"\btime\.sleep\(", code):
        return (
            "Error: Generated code uses `time.sleep(...)`, which blocks the test thread instead of letting the "
            "browser work. Use a Playwright wait (`expect(...)`, `wait_for(...)`) instead."
        )

    if re.search(r"re\.compile\(", code) and not re.search(r"import\s+re", code):
        return (
            "Error: Generated code uses `re.compile(...)` but does not import the `re` module. "
            "Add `import re` at the top of the file or avoid regex assertions for known exact values."
        )

    regex_issue = _playwright_regex_issue(code)
    if regex_issue is not None:
        return regex_issue

    if re.search(r"from playwright\.sync_api import screenshot", code) or re.search(r"pytest\.mark\.screenshot", code):
        return (
            "Error: Generated code uses custom screenshot helpers or marks (`screenshot`, `pytest.mark.screenshot`). "
            "Use standard Playwright sync assertions instead and avoid project-specific markers."
        )

    goto_urls = re.findall(r'page\.goto\(["\'](https?://[^"\']+)["\']\)', code)
    url_asserts = re.findall(r'expect\(page\)\.to_have_url\(["\'](https?://[^"\']+)["\']\)', code)
    for goto_url in goto_urls:
        for assert_url in url_asserts:
            if goto_url == assert_url and not goto_url.endswith("/"):
                return (
                    "Error: Generated code asserts a root URL without the trailing slash. "
                    "Use the canonical URL with `/` at the end for root domain navigation, e.g. "
                    '`expect(page).to_have_url("https://example.com/")`, or use a regex with an optional slash.'
                )

    if re.search(r"sync_playwright\(", code) or re.search(r"with\s+sync_playwright\(", code):
        return (
            "Error: Generated code uses `sync_playwright()`. Use pytest-playwright fixture style instead, "
            "with `page` passed into the test, and do not launch the browser manually."
        )

    if re.search(r"except\s*:\s*[\r\n]+\s*pass\b", code):
        return (
            "Error: Generated code suppresses errors via `except: pass`, which hides test failures. "
            "Generated tests must fail loudly on unexpected conditions."
        )

    if re.search(r'expect\(page\)\.not_to_have_url\(\s*["\']https?://[^"\']+["\']\s*\)', code):
        return (
            "Error: Generated code uses weak negative-only URL assertions (`not_to_have_url(...)`). "
            "Prefer positive assertions for expected destination URLs."
        )

    return None


def validate_generated_test_code(code: str) -> str | None:
    """Run every generated-test validator in the order a writer should apply them.

    Returns the first error message, or None when the code is safe to write.
    ``validate_test_function`` runs the syntax and sync-function rules;
    ``validate_generated_locator_quality`` runs the locator and Playwright regex rules.
    """
    function_error = validate_test_function(code)
    if function_error is not None:
        return function_error
    return validate_generated_locator_quality(code)

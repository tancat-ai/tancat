"""Shared AppTest timeout for the Streamlit suite (d-0056).

Under the default ``pytest -n 4`` a cold Streamlit AppTest run compiles and imports the
whole app while three other workers are busy; 15-20 s timed out as
``AppTest script run timed out after 20(s)`` on PR #310. One generous ceiling, plus the
suite-wide serialization hook in ``tests/conftest.py``, makes these tests deterministic.
"""

from __future__ import annotations

APPTEST_TIMEOUT = 120

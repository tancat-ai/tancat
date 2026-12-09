"""Thin root shim for the Streamlit app.

The app lives in :mod:`src.ui.streamlit_app`, so an installed wheel contains it.
This file stays at the repository root because the docs and the install PDF use
``uv run streamlit run streamlit_app.py``.
"""

from __future__ import annotations

from src.ui.streamlit_app import main

main()

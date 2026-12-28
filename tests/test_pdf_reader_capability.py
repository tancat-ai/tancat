"""The PDF-reader capability the UI shows when document mode cannot read a PDF.

The shipped image must have the ``[pdf]`` extra (pypdfium2 + pdfplumber).  These
tests pin the honest capability check and the plain message that says how to
restore PDF support without showing a buyer developer setup commands. They never
import the reader itself, so they run on a build that does not have it.
"""

from __future__ import annotations

import importlib.util

from src.pdf_ingest import (
    PDF_READER_INSTALL_HINT,
    PDF_READER_PACKAGES,
    pdf_reader_available,
    pdf_reader_missing_message,
)


def test_pdf_reader_available_tracks_the_packages() -> None:
    expected = all(importlib.util.find_spec(pkg) is not None for pkg in PDF_READER_PACKAGES)
    assert pdf_reader_available() == expected


def test_reader_packages_are_licence_clean() -> None:
    assert "pypdfium2" in PDF_READER_PACKAGES
    assert "pdfplumber" in PDF_READER_PACKAGES
    # The AGPL reader must never come back.
    assert "fitz" not in PDF_READER_PACKAGES


def test_missing_message_is_plain_and_points_to_setup() -> None:
    message = pdf_reader_missing_message()
    assert PDF_READER_INSTALL_HINT in message
    assert "cannot read PDFs" in message
    assert "Setup" in message
    for developer_phrase in ("uv sync", "pip install", "--extra", "pypdfium2", "pdfplumber", "PyMuPDF"):
        assert developer_phrase not in message, f"buyer warning shows developer detail: {developer_phrase!r}"


def test_restore_hint_is_plain_and_has_no_developer_commands() -> None:
    assert "Reinstall TanCat" in PDF_READER_INSTALL_HINT
    for developer_phrase in ("uv sync", "pip install", "--extra", "pypdfium2", "pdfplumber"):
        assert developer_phrase not in PDF_READER_INSTALL_HINT

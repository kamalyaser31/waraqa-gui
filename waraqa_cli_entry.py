"""Frozen CLI entry point for the bundled Waraqa OCR engine."""

from __future__ import annotations

import multiprocessing

from waraqa.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())

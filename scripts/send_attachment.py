#!/usr/bin/env python3
"""Compatibility wrapper for the mailato sender."""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailato.send_attachment import main_entry  # noqa: E402


if __name__ == "__main__":
    main_entry()

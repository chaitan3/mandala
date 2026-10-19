#!/usr/bin/env python3
"""Compatibility shim for the old entry point.

The app lives in :mod:`mandala`; this keeps ``python app.py`` and
``from app import app`` working for existing scripts.
"""

from mandala import app, main, settings, library, auth, api_bp, logger

if __name__ == '__main__':
    main()

#!/usr/bin/env python
"""Точка входа Django для управления проектом Каталог мемов."""
import os
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    app_dir = str(root / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()

"""Allow executing the package with `python3 -m smart_file_manager`."""

from __future__ import annotations

import sys

from smart_file_manager.cli import main

if __name__ == "__main__":
    sys.exit(main())

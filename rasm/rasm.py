#!/usr/bin/env python3
"""rasm: register-allocating NASM front end. Usage: rasm.py build|explain|lint ..."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rasmc.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())

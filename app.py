"""Entry point for Hugging Face Spaces. On your computer, use the README's steps."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from chord_barlines.app import launch  # noqa: E402

if __name__ == "__main__":
    launch()

"""Allow running via `python -m agent_video_reader`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())

"""`python -m skyfall_brain.evals`: run SkyFall's task test set (see runner.py)."""

from __future__ import annotations

import sys

from skyfall_brain.evals.runner import main

sys.exit(main())

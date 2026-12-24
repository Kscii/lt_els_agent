import os
from pathlib import Path

PROFILE = os.getenv("ELS_PROFILE", "full")
DEMO = Path(__file__).resolve().parents[1]

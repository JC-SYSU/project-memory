"""Console policy for non-interactive runtime children only."""

import os
import subprocess

BACKGROUND_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

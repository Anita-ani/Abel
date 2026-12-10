import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tests must never pick up a developer's real .env keys.
for key in list(os.environ):
    if key.startswith(("PRIMARY_", "BACKUP_")):
        del os.environ[key]
os.environ.setdefault("AGENT_SKIP_DOTENV", "1")

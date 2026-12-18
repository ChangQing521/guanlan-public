from __future__ import annotations

from pathlib import Path
import subprocess
import sys

def upgrade_database() -> None:
    """Apply checked-in schema revisions before the API serves requests."""
    root = Path(__file__).resolve().parents[1]
    # Run Alembic from the project root so the legacy empty `backend/alembic`
    # namespace cannot shadow the installed Alembic package on old workspaces.
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(root / "alembic.ini"), "upgrade", "head"], cwd=root.parent, check=True)

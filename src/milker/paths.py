import os
from pathlib import Path


def home() -> Path:
    """State dir (socket, logs). Never /tmp. Override with MILKER_HOME."""
    p = Path(os.environ.get("MILKER_HOME") or "~/.local/share/milker").expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


def sock_path() -> Path:
    return home() / "d.sock"

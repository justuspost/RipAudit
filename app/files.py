import json
import os
import tempfile
from pathlib import Path


def write_text(destination, content, prefix=".tmp-"):
    """Replace a small file atomically, readable only by its owner."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(destination, data, prefix=".tmp-"):
    write_text(destination, json.dumps(data, indent=2) + "\n", prefix)

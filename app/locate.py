"""Links that open a file's folder in the Unraid file manager.

RipAudit only knows the path inside its container. The folder on the server comes from
Settings, or from the mount itself when the media is an Unraid user share.
"""

import os
import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import paths
import preferences

MOUNTS = Path("/proc/self/mountinfo")


def on_unraid():
    # Unraid sets this on every container it starts.
    return os.environ.get("HOST_OS") == "Unraid"


def detected_folder():
    """Where the media folder is on the server, or '' when the mount does not say."""
    if not on_unraid():
        return ""
    try:
        lines = MOUNTS.read_text().splitlines()
    except OSError:
        return ""
    found = ""
    for line in lines:
        fields, _dash, tail = line.partition(" - ")
        fields, tail = fields.split(), tail.split()
        if len(fields) < 5 or not tail:
            continue
        root, point = (
            re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), item) for item in fields[3:5]
        )
        if point == str(paths.media_root()):
            # The last mount on a path is the one in use.
            found = "/mnt/user" + root.rstrip("/") if tail[0] == "fuse.shfs" else ""
    return found


def server(hostname):
    """The server's address and media folder. Either may be ''."""
    saved = preferences.load()["server"]
    address = saved["url"].rstrip("/")
    if not address and hostname and (on_unraid() or saved["folder"]):
        address = f"http://[{hostname}]" if ":" in hostname else f"http://{hostname}"
    return address, saved["folder"].rstrip("/") or detected_folder()


def folder_link(filename, address, folder):
    """The address of the folder that holds a file, or ''."""
    if not address or not folder:
        return ""
    try:
        inside = PurePosixPath(filename).relative_to(paths.media_root())
    except ValueError:
        return ""
    if ".." in inside.parts:
        return ""
    return f"{address}/Shares/Browse?dir={quote(str(PurePosixPath(folder) / inside.parent))}"

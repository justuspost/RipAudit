import logging
import os
import sys
import tempfile

import paths
import uvicorn


def unwritable():
    problems = []
    for folder in (paths.config_file().parent, paths.state_file().parent):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=folder):
                pass
        except OSError as error:
            problems.append(f"{folder}: {error.strerror}")
    return problems


def main():
    # Settings, tokens and the database are readable only by this user.
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    problems = unwritable()
    for problem in problems:
        logging.error("RipAudit cannot write to %s", problem)
    if problems:
        logging.error(
            "Running as %s:%s. Check the folder mappings, PUID and PGID.",
            os.getuid(),
            os.getgid(),
        )
        sys.exit(1)
    uvicorn.run(
        "main:app",
        host=os.environ.get("RIPAUDIT_HOST", "0.0.0.0"),
        port=int(os.environ.get("RIPAUDIT_PORT", "8787")),
        workers=1,
        access_log=os.environ.get("RIPAUDIT_ACCESS_LOG") == "1",
        server_header=False,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()

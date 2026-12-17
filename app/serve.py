import os

import uvicorn


def main():
    host = os.environ.get("RIPAUDIT_HOST", "0.0.0.0")
    port = int(os.environ.get("RIPAUDIT_PORT", "8787"))
    uvicorn.run("main:app", host=host, port=port, workers=1)


if __name__ == "__main__":
    main()

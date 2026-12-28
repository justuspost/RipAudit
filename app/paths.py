import os
from pathlib import Path


def env_path(name, default):
    return Path(os.environ.get(name, default))


def config_file():
    return env_path("RIPAUDIT_CONFIG", "/config/config.json")


def auth_file():
    return env_path("RIPAUDIT_AUTH", "/config/web-auth.json")


def setup_token_file():
    return env_path("RIPAUDIT_SETUP_TOKEN", "/config/setup-token")


def state_file():
    return env_path("RIPAUDIT_STATE", "/state/ripaudit.sqlite3")


def reports_dir():
    return env_path("RIPAUDIT_REPORTS", "/reports")


def media_root():
    return env_path("RIPAUDIT_MEDIA", "/data")


def schedule_file():
    return env_path(
        "RIPAUDIT_SCHEDULE",
        str(config_file().parent / "scan-schedule.json"),
    )


def preferences_file():
    return env_path(
        "RIPAUDIT_PREFERENCES",
        str(config_file().parent / "preferences.json"),
    )

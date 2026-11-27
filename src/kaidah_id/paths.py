# Purpose: XDG-compliant and environment-overridable filesystem path resolution for kaidah-id.
# Data & Logic Flow: Reads KAIDAH_ID_DATA_DIR, KAIDAH_ID_CONFIG_DIR, and XDG env vars lazily at call time and returns pathlib.Path instances.
# Key Components: get_data_dir, get_db_path, get_sync_reports_dir, get_config_dir

from __future__ import annotations

import os
from pathlib import Path

APP_DIR_NAME = "kaidah-id"
DB_FILENAME = "kaidah.db"
SYNC_REPORTS_DIRNAME = "sync-reports"


def get_data_dir() -> Path:
    """Resolve the writable data directory for SQLite storage and sync reports."""
    override = os.environ.get("KAIDAH_ID_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data_home:
        return Path(xdg_data_home).expanduser() / APP_DIR_NAME

    return Path.home() / ".local" / "share" / APP_DIR_NAME


def get_db_path() -> Path:
    """Return the path to the primary SQLite database file."""
    return get_data_dir() / DB_FILENAME


def get_sync_reports_dir() -> Path:
    """Return the directory where EYD V sync diff reports are stored."""
    return get_data_dir() / SYNC_REPORTS_DIRNAME


def get_config_dir() -> Path:
    """Resolve the user configuration directory for kaidah-id."""
    override = os.environ.get("KAIDAH_ID_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    xdg_config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_config_home:
        return Path(xdg_config_home).expanduser() / APP_DIR_NAME

    return Path.home() / ".config" / APP_DIR_NAME

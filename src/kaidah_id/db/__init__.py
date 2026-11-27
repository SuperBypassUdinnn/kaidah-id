# Purpose: SQLite persistence subpackage exporting schema helpers and repository class.
# Data & Logic Flow: Re-exports KaidahRepository and SCHEMA_VERSION for downstream service layers.
# Key Components: KaidahRepository, SCHEMA_VERSION

from __future__ import annotations

from kaidah_id.db.repository import KaidahRepository
from kaidah_id.db.schema import SCHEMA_VERSION

__all__ = ["SCHEMA_VERSION", "KaidahRepository"]

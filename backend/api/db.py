"""Shared MongoDB connection and collection/index helpers for SafeBite."""

from __future__ import annotations

import os

from fastapi import HTTPException, status
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

DEFAULT_MONGODB_URI = "mongodb://127.0.0.1:27017"
DEFAULT_DATABASE_NAME = "safebite"

_client: MongoClient | None = None
_indexes_ready_db: str | None = None


def get_database() -> Database:
    """Return the configured MongoDB database and ensure required indexes exist."""
    global _client, _indexes_ready_db
    db_name = os.getenv("MONGODB_DB_NAME", DEFAULT_DATABASE_NAME)
    try:
        if _client is None:
            _client = MongoClient(
                os.getenv("MONGODB_URI", DEFAULT_MONGODB_URI),
                serverSelectionTimeoutMS=3000,
                connectTimeoutMS=3000,
            )
        db = _client[db_name]
        if _indexes_ready_db != db_name:
            _ensure_indexes(db)
            _indexes_ready_db = db_name
        return db
    except PyMongoError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service is unavailable. Start local MongoDB and try again.",
        ) from error


def _ensure_indexes(db: Database) -> None:
    db["users"].create_index([("email", ASCENDING)], unique=True, name="unique_email")
    db["health_profiles"].create_index([("user_id", ASCENDING)], unique=True, name="unique_profile_user")
    db["user_preferences"].create_index([("user_id", ASCENDING)], unique=True, name="unique_prefs_user")
    db["analyses"].create_index(
        [("user_id", ASCENDING), ("id", ASCENDING)],
        unique=True,
        name="unique_user_analysis",
    )
    db["analyses"].create_index(
        [("user_id", ASCENDING), ("analysisDate", DESCENDING)],
        name="user_analyses_recent",
    )

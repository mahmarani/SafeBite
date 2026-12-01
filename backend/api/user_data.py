"""Per-user health profile, preferences, and analysis history persistence in MongoDB."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from bson import ObjectId
from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from backend.api.contracts import ProductAnalysis
from backend.api.db import get_database
from backend.api.image_store import create_signed_media_url, get_image_store

ActivityLevel = Literal["Sedentary", "Lightly Active", "Moderately Active", "Very Active"]


class PersonalInfoModel(BaseModel):
    fullName: str = ""
    age: str = ""
    gender: str = ""
    heightCm: str = ""
    weightKg: str = ""
    activityLevel: ActivityLevel = "Moderately Active"


class HealthProfileModel(BaseModel):
    personal: PersonalInfoModel = Field(default_factory=PersonalInfoModel)
    medicalConditions: list[str] = Field(default_factory=list)
    customMedicalConditions: list[str] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    customAllergies: list[str] = Field(default_factory=list)
    dietaryPreferences: list[str] = Field(default_factory=list)
    healthGoals: list[str] = Field(default_factory=list)
    updatedAt: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class NotificationPreferencesModel(BaseModel):
    allergenAlerts: bool = True
    weeklySummary: bool = True
    productUpdates: bool = False
    comparisonTips: bool = True


class PrivacyPreferencesModel(BaseModel):
    applyProfileByDefault: bool = True
    saveScanImagesLocally: bool = True
    anonymizedTelemetryOptIn: bool = False


class UserPreferencesModel(BaseModel):
    notifications: NotificationPreferencesModel = Field(default_factory=NotificationPreferencesModel)
    privacy: PrivacyPreferencesModel = Field(default_factory=PrivacyPreferencesModel)


class CompareSelectionRequest(BaseModel):
    compareIds: tuple[str, str] = ("", "")


class BookmarkRequest(BaseModel):
    saved: bool


class BookmarkResponse(BaseModel):
    id: str
    saved: bool


class BulkAnalysesRequest(BaseModel):
    analyses: list[ProductAnalysis] = Field(default_factory=list)
    savedIds: list[str] = Field(default_factory=list)


class UserWorkspaceResponse(BaseModel):
    healthProfile: HealthProfileModel
    preferences: UserPreferencesModel
    analyses: list[ProductAnalysis]
    savedIds: list[str]
    compareIds: tuple[str, str]


def _default_health_profile(full_name: str = "") -> HealthProfileModel:
    return HealthProfileModel(
        personal=PersonalInfoModel(fullName=full_name),
        updatedAt=datetime.now(timezone.utc).isoformat(),
    )


def _default_preferences() -> UserPreferencesModel:
    return UserPreferencesModel()


def _sanitize_analysis_for_storage(analysis: ProductAnalysis) -> dict:
    doc = analysis.model_dump()
    image_url = doc.get("imageUrl")
    # Avoid persisting multi-MB inline base64 data URLs or expiring signed media URLs in MongoDB.
    if isinstance(image_url, str) and (
        (image_url.startswith("data:") and len(image_url) > 8192)
        or image_url.startswith("/media/scans/")
    ):
        doc["imageUrl"] = None
    doc["thumbnailUrl"] = None
    return doc


def _hydrate_media_urls(doc: dict, user_id: str) -> dict:
    cleaned = dict(doc)
    image_storage = cleaned.pop("image_storage", None)
    cleaned.pop("_id", None)
    cleaned.pop("user_id", None)
    cleaned.pop("is_saved", None)

    if isinstance(image_storage, dict):
        scan_id = image_storage.get("scanId") or cleaned.get("scanId")
        if scan_id:
            if image_storage.get("fullKey"):
                cleaned["imageUrl"] = create_signed_media_url(user_id, scan_id, "full")
            if image_storage.get("thumbKey"):
                cleaned["thumbnailUrl"] = create_signed_media_url(user_id, scan_id, "thumb")
    return cleaned


def initialize_user_workspace(user_id: str | ObjectId, full_name: str) -> None:
    """Create initial blank profile and default preferences for a newly registered user."""
    uid = str(user_id)
    db = get_database()
    now = datetime.now(timezone.utc).isoformat()
    profile_doc = _default_health_profile(full_name).model_dump()
    profile_doc["user_id"] = uid
    prefs_doc = _default_preferences().model_dump()
    prefs_doc.update({"user_id": uid, "compareIds": ["", ""], "updatedAt": now})
    try:
        db["health_profiles"].update_one({"user_id": uid}, {"$setOnInsert": profile_doc}, upsert=True)
        db["user_preferences"].update_one({"user_id": uid}, {"$setOnInsert": prefs_doc}, upsert=True)
    except PyMongoError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to initialize user workspace.",
        ) from error


def get_user_health_profile(current_user: dict) -> HealthProfileModel:
    uid = str(current_user["_id"])
    db = get_database()
    doc = db["health_profiles"].find_one({"user_id": uid})
    if not doc:
        profile = _default_health_profile(current_user.get("full_name", ""))
        db["health_profiles"].update_one(
            {"user_id": uid},
            {"$setOnInsert": {**profile.model_dump(), "user_id": uid}},
            upsert=True,
        )
        return profile
    return HealthProfileModel(**_hydrate_media_urls(doc, uid))


def update_user_health_profile(current_user: dict, payload: HealthProfileModel) -> HealthProfileModel:
    uid = str(current_user["_id"])
    db = get_database()
    stamped = payload.model_copy(update={"updatedAt": datetime.now(timezone.utc).isoformat()})
    doc = {**stamped.model_dump(), "user_id": uid}
    try:
        db["health_profiles"].update_one({"user_id": uid}, {"$set": doc}, upsert=True)
    except PyMongoError as error:
        raise HTTPException(status_code=503, detail="Failed to save health profile.") from error
    return stamped


def reset_user_health_profile(current_user: dict) -> HealthProfileModel:
    fresh = _default_health_profile(current_user.get("full_name", ""))
    return update_user_health_profile(current_user, fresh)


def _get_preferences_doc(current_user: dict) -> dict:
    uid = str(current_user["_id"])
    db = get_database()
    doc = db["user_preferences"].find_one({"user_id": uid})
    if not doc:
        defaults = {
            **_default_preferences().model_dump(),
            "user_id": uid,
            "compareIds": ["", ""],
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        db["user_preferences"].update_one({"user_id": uid}, {"$setOnInsert": defaults}, upsert=True)
        return defaults
    return doc


def get_user_preferences(current_user: dict) -> UserPreferencesModel:
    doc = _get_preferences_doc(current_user)
    return UserPreferencesModel(
        notifications=doc.get("notifications", {}),
        privacy=doc.get("privacy", {}),
    )


def update_user_preferences(current_user: dict, payload: UserPreferencesModel) -> UserPreferencesModel:
    uid = str(current_user["_id"])
    db = get_database()
    try:
        db["user_preferences"].update_one(
            {"user_id": uid},
            {
                "$set": {
                    **payload.model_dump(),
                    "updatedAt": datetime.now(timezone.utc).isoformat(),
                },
                "$setOnInsert": {"user_id": uid, "compareIds": ["", ""]},
            },
            upsert=True,
        )
    except PyMongoError as error:
        raise HTTPException(status_code=503, detail="Failed to save user preferences.") from error
    return payload


def update_compare_selection(current_user: dict, compare_ids: tuple[str, str]) -> tuple[str, str]:
    uid = str(current_user["_id"])
    db = get_database()
    pair = [compare_ids[0] or "", compare_ids[1] or ""]
    try:
        db["user_preferences"].update_one(
            {"user_id": uid},
            {
                "$set": {"compareIds": pair, "updatedAt": datetime.now(timezone.utc).isoformat()},
                "$setOnInsert": {**_default_preferences().model_dump(), "user_id": uid},
            },
            upsert=True,
        )
    except PyMongoError as error:
        raise HTTPException(status_code=503, detail="Failed to save comparison selection.") from error
    return (pair[0], pair[1])


def list_user_analyses(current_user: dict) -> tuple[list[ProductAnalysis], list[str]]:
    uid = str(current_user["_id"])
    db = get_database()
    docs = list(db["analyses"].find({"user_id": uid}).sort("analysisDate", -1))
    analyses: list[ProductAnalysis] = []
    saved_ids: list[str] = []
    for doc in docs:
        if doc.get("is_saved"):
            saved_ids.append(doc["id"])
        analyses.append(ProductAnalysis(**_hydrate_media_urls(doc, uid)))
    return analyses, saved_ids


def save_user_analysis(
    user_id: str,
    analysis: ProductAnalysis,
    *,
    is_saved: bool = False,
    image_storage: dict | None = None,
) -> ProductAnalysis:
    db = get_database()
    stored_doc = _sanitize_analysis_for_storage(analysis)
    if image_storage is not None:
        stored_doc["image_storage"] = image_storage
    try:
        db["analyses"].update_one(
            {"user_id": user_id, "id": analysis.id},
            {
                "$set": {**stored_doc, "user_id": user_id},
                "$setOnInsert": {"is_saved": is_saved},
            },
            upsert=True,
        )
    except PyMongoError as error:
        raise HTTPException(status_code=503, detail="Failed to save product analysis.") from error
    return ProductAnalysis(**_hydrate_media_urls(stored_doc, user_id))


def bulk_save_user_analyses(current_user: dict, payload: BulkAnalysesRequest) -> tuple[list[ProductAnalysis], list[str]]:
    uid = str(current_user["_id"])
    saved_set = set(payload.savedIds)
    for item in payload.analyses:
        save_user_analysis(uid, item, is_saved=(item.id in saved_set))
    return list_user_analyses(current_user)


def _delete_doc_images(doc: dict | None) -> None:
    if not doc:
        return
    storage = doc.get("image_storage")
    if not isinstance(storage, dict):
        return
    store = get_image_store()
    for field in ("fullKey", "thumbKey"):
        key = storage.get(field)
        if isinstance(key, str) and key:
            store.delete(key)


def delete_user_analysis(current_user: dict, analysis_id: str) -> None:
    uid = str(current_user["_id"])
    db = get_database()
    existing = db["analyses"].find_one({"user_id": uid, "id": analysis_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Analysis record not found.")
    _delete_doc_images(existing)
    db["analyses"].delete_one({"user_id": uid, "id": analysis_id})


def clear_user_analyses(current_user: dict) -> None:
    uid = str(current_user["_id"])
    db = get_database()
    get_image_store().delete_prefix(f"users/{uid}/scans/")
    db["analyses"].delete_many({"user_id": uid})
    db["user_preferences"].update_one(
        {"user_id": uid},
        {"$set": {"compareIds": ["", ""], "updatedAt": datetime.now(timezone.utc).isoformat()}},
    )


def set_analysis_bookmark(current_user: dict, analysis_id: str, saved: bool) -> BookmarkResponse:
    uid = str(current_user["_id"])
    db = get_database()
    result = db["analyses"].update_one(
        {"user_id": uid, "id": analysis_id},
        {"$set": {"is_saved": saved}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Analysis record not found.")
    return BookmarkResponse(id=analysis_id, saved=saved)


def get_user_workspace(current_user: dict) -> UserWorkspaceResponse:
    profile = get_user_health_profile(current_user)
    prefs_doc = _get_preferences_doc(current_user)
    preferences = UserPreferencesModel(
        notifications=prefs_doc.get("notifications", {}),
        privacy=prefs_doc.get("privacy", {}),
    )
    raw_compare = prefs_doc.get("compareIds") or ["", ""]
    compare_ids: tuple[str, str] = (
        str(raw_compare[0]) if len(raw_compare) > 0 and raw_compare[0] else "",
        str(raw_compare[1]) if len(raw_compare) > 1 and raw_compare[1] else "",
    )
    analyses, saved_ids = list_user_analyses(current_user)
    return UserWorkspaceResponse(
        healthProfile=profile,
        preferences=preferences,
        analyses=analyses,
        savedIds=saved_ids,
        compareIds=compare_ids,
    )


def delete_all_user_data(user_id: str | ObjectId) -> None:
    """Remove all MongoDB records and stored scan images for a deleted user account."""
    uid = str(user_id)
    get_image_store().delete_prefix(f"users/{uid}/")
    db = get_database()
    db["health_profiles"].delete_many({"user_id": uid})
    db["user_preferences"].delete_many({"user_id": uid})
    db["analyses"].delete_many({"user_id": uid})

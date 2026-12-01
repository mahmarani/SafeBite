"""End-to-end API tests verifying per-user MongoDB isolation and personalization."""

from __future__ import annotations

from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

from bson import ObjectId
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from pymongo.errors import DuplicateKeyError

from backend.api import auth, main, user_data
from backend.api.contracts import ProductAnalysis


class _FakeCursor:
    def __init__(self, docs: list[dict]) -> None:
        self._docs = docs

    def sort(self, field: str, direction: int) -> "_FakeCursor":
        self._docs.sort(key=lambda d: d.get(field, ""), reverse=(direction < 0))
        return self

    def __iter__(self):
        return iter(self._docs)


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict] = []
        self.unique_indexes: list[tuple[str, ...]] = []

    def create_index(self, keys, unique: bool = False, name: str | None = None):
        if unique:
            self.unique_indexes.append(tuple(k for k, _ in keys))

    def _matches(self, doc: dict, query: dict) -> bool:
        return all(doc.get(k) == v for k, v in query.items())

    def _check_unique(self, candidate: dict, ignore_id=None) -> None:
        for fields in self.unique_indexes:
            for existing in self.docs:
                if ignore_id is not None and existing.get("_id") == ignore_id:
                    continue
                if all(existing.get(f) == candidate.get(f) for f in fields):
                    raise DuplicateKeyError("duplicate key")

    def insert_one(self, doc: dict):
        new_doc = deepcopy(doc)
        new_doc.setdefault("_id", ObjectId())
        self._check_unique(new_doc)
        self.docs.append(new_doc)
        return SimpleNamespace(inserted_id=new_doc["_id"])

    def find_one(self, query: dict) -> dict | None:
        for doc in self.docs:
            if self._matches(doc, query):
                return deepcopy(doc)
        return None

    def find(self, query: dict) -> _FakeCursor:
        return _FakeCursor([deepcopy(d) for d in self.docs if self._matches(d, query)])

    def update_one(self, query: dict, update: dict, upsert: bool = False):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                updated = deepcopy(doc)
                if "$set" in update:
                    updated.update(deepcopy(update["$set"]))
                self._check_unique(updated, ignore_id=doc.get("_id"))
                self.docs[idx] = updated
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            new_doc = deepcopy(query)
            new_doc.setdefault("_id", ObjectId())
            if "$setOnInsert" in update:
                new_doc.update(deepcopy(update["$setOnInsert"]))
            if "$set" in update:
                new_doc.update(deepcopy(update["$set"]))
            self._check_unique(new_doc)
            self.docs.append(new_doc)
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=new_doc["_id"])
        return SimpleNamespace(matched_count=0, modified_count=0)

    def delete_one(self, query: dict):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                self.docs.pop(idx)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    def delete_many(self, query: dict):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not self._matches(d, query)]
        return SimpleNamespace(deleted_count=before - len(self.docs))


class _FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, _FakeCollection] = {
            "users": _FakeCollection(),
            "health_profiles": _FakeCollection(),
            "user_preferences": _FakeCollection(),
            "analyses": _FakeCollection(),
        }
        self.collections["users"].create_index([("email", 1)], unique=True)
        self.collections["health_profiles"].create_index([("user_id", 1)], unique=True)
        self.collections["user_preferences"].create_index([("user_id", 1)], unique=True)
        self.collections["analyses"].create_index([("user_id", 1), ("id", 1)], unique=True)

    def __getitem__(self, name: str) -> _FakeCollection:
        return self.collections.setdefault(name, _FakeCollection())


class _NoopImageStore:
    provider_name = "memory"

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        pass

    def get(self, key: str):
        return None

    def delete(self, key: str) -> None:
        pass

    def delete_prefix(self, prefix: str) -> int:
        return 0


@pytest.fixture()
def fake_db(monkeypatch):
    db = _FakeDatabase()
    store = _NoopImageStore()
    monkeypatch.setattr(auth, "get_database", lambda: db)
    monkeypatch.setattr(user_data, "get_database", lambda: db)
    monkeypatch.setattr(user_data, "get_image_store", lambda: store)
    monkeypatch.setattr(main, "get_image_store", lambda: store)
    return db


@pytest.fixture()
def client(fake_db):
    return TestClient(main.app)


def _register_user(client: TestClient, full_name: str, email: str, password: str = "Password123!") -> dict:
    res = client.post(
        "/auth/register",
        json={"full_name": full_name, "email": email, "password": password},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _sample_analysis(analysis_id: str, name: str, *, image_url: str | None = None) -> dict:
    return ProductAnalysis(
        id=analysis_id,
        productName=name,
        brand="Test Brand",
        category="Snacks & Bars",
        imageUrl=image_url,
        visualType="uploaded",
        analysisDate="2026-12-01T10:00:00+00:00",
        healthScore=84.0,
        healthGrade="B",
        healthStatus="Healthy",
        summary="Clean label test summary.",
        processingLevel="Minimally Processed",
        processingTier=1,
        ingredients=[],
        nutrition={"servingSize": "30g", "calories": 140},
        allergens=[],
        recommendations=["Informational summary."],
        personalizedProfileApplied=True,
    ).model_dump()


def test_new_users_get_clean_personalized_workspaces(client: TestClient):
    alice = _register_user(client, "Alice Smith", "alice@example.com")
    bob = _register_user(client, "Bob Jones", "bob@example.com")

    alice_ws = client.get(
        "/me/workspace",
        headers={"Authorization": f"Bearer {alice['access_token']}"},
    )
    bob_ws = client.get(
        "/me/workspace",
        headers={"Authorization": f"Bearer {bob['access_token']}"},
    )

    assert alice_ws.status_code == 200
    assert bob_ws.status_code == 200

    alice_data = alice_ws.json()
    bob_data = bob_ws.json()

    assert alice_data["healthProfile"]["personal"]["fullName"] == "Alice Smith"
    assert alice_data["healthProfile"]["allergies"] == []
    assert alice_data["healthProfile"]["medicalConditions"] == []
    assert alice_data["analyses"] == []

    assert bob_data["healthProfile"]["personal"]["fullName"] == "Bob Jones"
    assert bob_data["analyses"] == []


def test_profile_preferences_and_history_are_isolated_per_user(client: TestClient):
    alice = _register_user(client, "Alice Smith", "alice@example.com")
    bob = _register_user(client, "Bob Jones", "bob@example.com")
    alice_headers = {"Authorization": f"Bearer {alice['access_token']}"}
    bob_headers = {"Authorization": f"Bearer {bob['access_token']}"}

    # Alice updates her profile and preferences
    profile_payload = {
        "personal": {
            "fullName": "Alice Smith",
            "age": "29",
            "gender": "Female",
            "heightCm": "165",
            "weightKg": "60",
            "activityLevel": "Very Active",
        },
        "medicalConditions": ["Diabetes"],
        "customMedicalConditions": [],
        "allergies": ["Peanuts"],
        "customAllergies": ["Sesame"],
        "dietaryPreferences": ["Vegan"],
        "healthGoals": ["Sugar reduction"],
        "updatedAt": "2026-12-01T10:00:00Z",
    }
    res = client.put("/me/profile", json=profile_payload, headers=alice_headers)
    assert res.status_code == 200
    assert res.json()["allergies"] == ["Peanuts"]

    prefs_payload = {
        "notifications": {
            "allergenAlerts": False,
            "weeklySummary": True,
            "productUpdates": True,
            "comparisonTips": False,
        },
        "privacy": {
            "applyProfileByDefault": False,
            "saveScanImagesLocally": False,
            "anonymizedTelemetryOptIn": True,
        },
    }
    assert client.put("/me/preferences", json=prefs_payload, headers=alice_headers).status_code == 200

    # Alice creates an analysis with an oversized inline base64 data URL (must be stripped)
    oversized_data_url = "data:image/png;base64," + ("A" * 12000)
    res_a = client.post(
        "/me/analyses",
        json=_sample_analysis("scan-alice-1", "Alice Granola", image_url=oversized_data_url),
        headers=alice_headers,
    )
    assert res_a.status_code == 201
    assert res_a.json()["imageUrl"] is None

    # Bob creates his own analysis
    res_b = client.post(
        "/me/analyses",
        json=_sample_analysis("scan-bob-1", "Bob Oats"),
        headers=bob_headers,
    )
    assert res_b.status_code == 201

    # Bob cannot see, bookmark, or delete Alice's profile, prefs, or analyses
    bob_ws = client.get("/me/workspace", headers=bob_headers).json()
    assert bob_ws["healthProfile"]["allergies"] == []
    assert bob_ws["preferences"]["privacy"]["applyProfileByDefault"] is True
    assert [a["id"] for a in bob_ws["analyses"]] == ["scan-bob-1"]

    assert client.put(
        "/me/analyses/scan-alice-1/bookmark",
        json={"saved": True},
        headers=bob_headers,
    ).status_code == 404
    assert client.delete("/me/analyses/scan-alice-1", headers=bob_headers).status_code == 404

    # Alice bookmarks her analysis, then clears her history; Bob's remains untouched
    bm = client.put("/me/analyses/scan-alice-1/bookmark", json={"saved": True}, headers=alice_headers)
    assert bm.status_code == 200 and bm.json()["saved"] is True

    alice_ws = client.get("/me/workspace", headers=alice_headers).json()
    assert alice_ws["savedIds"] == ["scan-alice-1"]

    assert client.delete("/me/analyses", headers=alice_headers).status_code == 204
    assert client.get("/me/analyses", headers=alice_headers).json() == []
    assert [a["id"] for a in client.get("/me/analyses", headers=bob_headers).json()] == ["scan-bob-1"]


def test_authenticated_analyze_persists_to_user_history(client: TestClient, monkeypatch):
    alice = _register_user(client, "Alice Smith", "alice@example.com")
    bob = _register_user(client, "Bob Jones", "bob@example.com")

    monkeypatch.setattr(
        main,
        "run_ocr_pipeline",
        lambda _bytes: SimpleNamespace(ocr_blocks=[], sections={"ingredients": "oats"}, mean_confidence=0.95),
    )
    monkeypatch.setattr(
        main,
        "run_correction_and_tokenization",
        lambda sections: SimpleNamespace(corrected_sections=sections, corrections=[], tokenized_sections={}),
    )
    monkeypatch.setattr(main, "run_ner_after_correction", lambda _nlp: [])
    monkeypatch.setattr(
        main,
        "evaluate_risk_rules",
        lambda _sec, _ent: SimpleNamespace(
            normalizations=[],
            parsed_nutrients={},
            nutrient_levels={"total_fat_g": "low", "saturated_fat_g": "low", "sugars_g": "low", "sodium_mg": "low"},
            detected_allergens=[],
            detected_additives=[],
            risk_warnings=[],
        ),
    )
    monkeypatch.setattr(
        main,
        "build_product_analysis",
        lambda **kwargs: ProductAnalysis(**_sample_analysis(f"scan-{kwargs['scan_id']}", "Scanned Granola")),
    )

    img = Image.new("RGB", (120, 120), color="white")
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)

    res = client.post(
        "/analyze",
        headers={"Authorization": f"Bearer {alice['access_token']}"},
        files={"image": ("label.png", buf, "image/png")},
        data={"target_stage": "risk", "include_health_profile": "true"},
    )
    assert res.status_code == 200, res.text

    alice_history = client.get(
        "/me/analyses",
        headers={"Authorization": f"Bearer {alice['access_token']}"},
    ).json()
    bob_history = client.get(
        "/me/analyses",
        headers={"Authorization": f"Bearer {bob['access_token']}"},
    ).json()

    assert len(alice_history) == 1
    assert alice_history[0]["productName"] == "Scanned Granola"
    assert bob_history == []


def test_delete_account_cascades_all_user_data(client: TestClient, fake_db: _FakeDatabase):
    alice = _register_user(client, "Alice Smith", "alice@example.com")
    bob = _register_user(client, "Bob Jones", "bob@example.com")
    alice_headers = {"Authorization": f"Bearer {alice['access_token']}"}
    bob_headers = {"Authorization": f"Bearer {bob['access_token']}"}

    client.post("/me/analyses", json=_sample_analysis("scan-a", "Alice Item"), headers=alice_headers)
    client.post("/me/analyses", json=_sample_analysis("scan-b", "Bob Item"), headers=bob_headers)

    del_res = client.delete("/auth/me", headers=alice_headers)
    assert del_res.status_code == 204

    assert fake_db["users"].find_one({"email": "alice@example.com"}) is None
    assert fake_db["health_profiles"].find_one({"user_id": alice["user"]["id"]}) is None
    assert fake_db["user_preferences"].find_one({"user_id": alice["user"]["id"]}) is None
    assert list(fake_db["analyses"].find({"user_id": alice["user"]["id"]})) == []

    # Bob remains intact
    assert fake_db["users"].find_one({"email": "bob@example.com"}) is not None
    assert len(list(fake_db["analyses"].find({"user_id": bob["user"]["id"]}))) == 1

"""Tests for EXIF-stripped WebP image storage, signed media delivery, and cascade deletion."""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
import time

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from backend.api import auth, image_store, main, user_data
from backend.api.contracts import ProductAnalysis
from backend.api.image_input import prepare_storage_variants
from backend.api.test_user_personalization import _FakeDatabase


class _InMemoryImageStore:
    provider_name = "memory"

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str, dict[str, str]]] = {}

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        self.objects[key] = (data, content_type, metadata)

    def get(self, key: str) -> tuple[bytes, str] | None:
        item = self.objects.get(key)
        if item is None:
            return None
        return item[0], item[1]

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        keys = [k for k in self.objects if k.startswith(prefix)]
        for k in keys:
            del self.objects[k]
        return len(keys)


@pytest.fixture()
def env(monkeypatch):
    db = _FakeDatabase()
    store = _InMemoryImageStore()
    monkeypatch.setattr(auth, "get_database", lambda: db)
    monkeypatch.setattr(user_data, "get_database", lambda: db)
    monkeypatch.setattr(main, "get_database", lambda: db)
    monkeypatch.setattr(user_data, "get_image_store", lambda: store)
    monkeypatch.setattr(main, "get_image_store", lambda: store)

    # Stub ML pipeline stages so tests exercise image storage & media serving fast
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
        lambda **kwargs: ProductAnalysis(
            id=f"scan-{kwargs['scan_id']}",
            scanId=kwargs["scan_id"],
            productName="Test Oats",
            brand="Brand",
            category="Breakfast & Cereal",
            visualType="uploaded",
            analysisDate="2026-12-01T10:00:00+00:00",
            healthScore=90.0,
            healthGrade="A",
            healthStatus="Healthy",
            summary="Clean.",
            processingLevel="Minimally Processed",
            processingTier=1,
            ingredients=[],
            nutrition={"servingSize": "40g", "calories": 150},
            allergens=[],
            recommendations=[],
            personalizedProfileApplied=True,
        ),
    )
    return db, store, TestClient(main.app)


def _register(client: TestClient, name: str, email: str) -> dict:
    res = client.post(
        "/auth/register",
        json={"full_name": name, "email": email, "password": "Password123!"},
    )
    assert res.status_code == 201
    return res.json()


def _jpeg_with_exif(width: int = 2000, height: int = 1000) -> bytes:
    img = Image.new("RGB", (width, height), color=(30, 120, 70))
    exif = Image.Exif()
    exif[0x010F] = "SecretPhoneBrand"
    exif[0x0110] = "SecretModelX"
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes(), quality=90)
    return buf.getvalue()


def test_prepare_storage_variants_strips_exif_and_resizes():
    raw = _jpeg_with_exif(2400, 1200)
    variants = prepare_storage_variants(raw)
    assert variants.mime_type == "image/webp"
    assert variants.width == 1600
    assert variants.height == 800

    with Image.open(BytesIO(variants.full_bytes)) as full_img:
        assert full_img.format == "WEBP"
        assert not full_img.getexif()

    with Image.open(BytesIO(variants.thumb_bytes)) as thumb_img:
        assert thumb_img.format == "WEBP"
        assert max(thumb_img.size) == 320


def test_authenticated_scan_stores_variants_and_serves_signed_media(env):
    _, store, client = env
    alice = _register(client, "Alice", "alice@example.com")
    bob = _register(client, "Bob", "bob@example.com")
    alice_headers = {"Authorization": f"Bearer {alice['access_token']}"}
    bob_headers = {"Authorization": f"Bearer {bob['access_token']}"}

    raw = _jpeg_with_exif(1000, 800)
    res = client.post(
        "/analyze",
        headers=alice_headers,
        files={"image": ("label.jpg", BytesIO(raw), "image/jpeg")},
        data={"target_stage": "risk"},
    )
    assert res.status_code == 200, res.text
    analysis = res.json()["product_analysis"]
    assert analysis["imageUrl"].startswith("/media/scans/")
    assert analysis["thumbnailUrl"].startswith("/media/scans/")
    assert len(store.objects) == 2

    # Signed URLs serve WebP with private cache headers
    full_res = client.get(analysis["imageUrl"])
    thumb_res = client.get(analysis["thumbnailUrl"])
    assert full_res.status_code == 200
    assert full_res.headers["content-type"] == "image/webp"
    assert full_res.headers["x-content-type-options"] == "nosniff"
    assert thumb_res.status_code == 200
    assert len(thumb_res.content) < len(full_res.content)

    # Tampered signature or wrong user uid is rejected with 403
    tampered_sig = analysis["imageUrl"] + "00"
    assert client.get(tampered_sig).status_code == 403

    wrong_uid = analysis["imageUrl"].replace(f"uid={alice['user']['id']}", f"uid={bob['user']['id']}")
    assert client.get(wrong_uid).status_code == 403

    # Expired URL is rejected with 403
    expired_url = image_store.create_signed_media_url(
        alice["user"]["id"], analysis["scanId"], "full", ttl_seconds=-10
    )
    assert client.get(expired_url).status_code == 403

    # Deleting the analysis removes both stored objects and invalidates media endpoint
    del_res = client.delete(f"/me/analyses/{analysis['id']}", headers=alice_headers)
    assert del_res.status_code == 204
    assert len(store.objects) == 0
    assert client.get(analysis["imageUrl"]).status_code == 404

    # Bob still has no access to Alice's workspace
    assert client.get("/me/analyses", headers=bob_headers).json() == []


def test_privacy_opt_out_skips_image_storage(env):
    _, store, client = env
    alice = _register(client, "Alice", "alice@example.com")
    alice_headers = {"Authorization": f"Bearer {alice['access_token']}"}

    prefs = {
        "notifications": {
            "allergenAlerts": True,
            "weeklySummary": True,
            "productUpdates": False,
            "comparisonTips": True,
        },
        "privacy": {
            "applyProfileByDefault": True,
            "saveScanImagesLocally": False,
            "anonymizedTelemetryOptIn": False,
        },
    }
    assert client.put("/me/preferences", json=prefs, headers=alice_headers).status_code == 200

    res = client.post(
        "/analyze",
        headers=alice_headers,
        files={"image": ("label.jpg", BytesIO(_jpeg_with_exif(600, 600)), "image/jpeg")},
        data={"target_stage": "risk"},
    )
    assert res.status_code == 200
    analysis = res.json()["product_analysis"]
    assert analysis["imageUrl"] is None
    assert analysis["thumbnailUrl"] is None
    assert len(store.objects) == 0


def test_delete_account_cleans_up_user_images(env):
    _, store, client = env
    alice = _register(client, "Alice", "alice@example.com")
    bob = _register(client, "Bob", "bob@example.com")
    alice_headers = {"Authorization": f"Bearer {alice['access_token']}"}
    bob_headers = {"Authorization": f"Bearer {bob['access_token']}"}

    raw = _jpeg_with_exif(600, 600)
    res_a = client.post("/analyze", headers=alice_headers, files={"image": ("a.jpg", BytesIO(raw), "image/jpeg")})
    res_b = client.post("/analyze", headers=bob_headers, files={"image": ("b.jpg", BytesIO(raw), "image/jpeg")})
    assert res_a.status_code == 200 and res_b.status_code == 200
    assert len(store.objects) == 4

    assert client.delete("/auth/me", headers=alice_headers).status_code == 204
    assert len(store.objects) == 2
    assert all(k.startswith(f"users/{bob['user']['id']}/") for k in store.objects)

"""
SafeBite API - FastAPI Backend
Provides food-label analysis endpoints for the SafeBite pipeline and React frontend.
"""

from datetime import datetime, timezone
import time
import uuid
from typing import Annotated, Literal, Optional
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from backend.api.contracts import (
    AnalysisError,
    IngredientItem,
    NutritionalInfo,
    PipelineResult,
    PreparedImageInfo,
    ProductAnalysis,
)
from backend.api.db import get_database
from backend.api.image_input import (
    ImageInputError,
    MAX_IMAGE_BYTES,
    prepare_storage_variants,
    prepare_uploaded_image,
)
from backend.api.image_store import (
    build_scan_image_key,
    get_image_store,
    verify_signed_media_url,
)
from backend.api.observability import log_stage
from backend.api.orchestrator import build_product_analysis
from backend.api.auth import (
    AccountUpdateRequest,
    AuthResponse,
    LoginRequest,
    PasswordChangeRequest,
    RegisterRequest,
    UserResponse,
    change_current_password,
    delete_current_user,
    get_current_user,
    get_optional_current_user,
    login_account,
    register_account,
    update_current_user,
)
from backend.api.user_data import (
    BookmarkRequest,
    BookmarkResponse,
    BulkAnalysesRequest,
    CompareSelectionRequest,
    HealthProfileModel,
    UserPreferencesModel,
    UserWorkspaceResponse,
    bulk_save_user_analyses,
    clear_user_analyses,
    delete_user_analysis,
    get_user_health_profile,
    get_user_preferences,
    get_user_workspace,
    list_user_analyses,
    reset_user_health_profile,
    save_user_analysis,
    set_analysis_bookmark,
    update_compare_selection,
    update_user_health_profile,
    update_user_preferences,
)
from backend.services.food.risk_engine import evaluate_risk_rules, normalize_extracted_entities
from backend.services.language.service import run_correction_and_tokenization, run_ner_after_correction
from backend.services.ocr.service import OcrProviderUnavailableError, UnreadableLabelError, run_ocr_pipeline

app = FastAPI(
    title="SafeBite API",
    description="Food-label analysis pipeline backend connecting OCR, NLP, and knowledge base to frontend.",
    version="0.1.0",
)

# 3. Add CORS middleware for frontend (localhost:3000)
origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Pydantic Schema mirroring frontend/src/types/index.ts ---

UPLOAD_CHUNK_BYTES = 1024 * 1024


async def _read_upload_limited(upload: UploadFile) -> bytes:
    """Read form-data incrementally so over-limit uploads are rejected early."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_IMAGE_BYTES:
            raise ImageInputError(
                f"Uploaded image exceeds the {MAX_IMAGE_BYTES // 1024 // 1024} MB limit."
            )
        chunks.append(chunk)
    return b"".join(chunks)


@app.get("/")
def root():
    return {
        "service": "SafeBite API",
        "status": "online",
        "docs": "/docs",
    }


@app.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED, tags=["authentication"])
def register(payload: RegisterRequest):
    """Create a local MongoDB account and return a seven-day bearer token."""
    return register_account(payload)


@app.post("/auth/login", response_model=AuthResponse, tags=["authentication"])
def login(payload: LoginRequest):
    """Authenticate an existing account."""
    return login_account(payload)


@app.get("/auth/me", response_model=UserResponse, tags=["authentication"])
def get_me(current_user: dict = Depends(get_current_user)):
    return UserResponse(id=str(current_user["_id"]), full_name=current_user["full_name"], email=current_user["email"], created_at=current_user["created_at"])


@app.put("/auth/me", response_model=UserResponse, tags=["authentication"])
def update_me(payload: AccountUpdateRequest, current_user: dict = Depends(get_current_user)):
    return update_current_user(current_user, payload)


@app.put("/auth/me/password", status_code=status.HTTP_204_NO_CONTENT, tags=["authentication"])
def change_password(payload: PasswordChangeRequest, current_user: dict = Depends(get_current_user)):
    change_current_password(current_user, payload)


@app.delete("/auth/me", status_code=status.HTTP_204_NO_CONTENT, tags=["authentication"])
def delete_me(current_user: dict = Depends(get_current_user)):
    delete_current_user(current_user)


@app.get("/me/workspace", response_model=UserWorkspaceResponse, tags=["personalization"])
def get_workspace(current_user: dict = Depends(get_current_user)):
    """Return the authenticated user's profile, preferences, analyses, bookmarks, and compare IDs."""
    return get_user_workspace(current_user)


@app.get("/me/profile", response_model=HealthProfileModel, tags=["personalization"])
def get_profile(current_user: dict = Depends(get_current_user)):
    return get_user_health_profile(current_user)


@app.put("/me/profile", response_model=HealthProfileModel, tags=["personalization"])
def put_profile(payload: HealthProfileModel, current_user: dict = Depends(get_current_user)):
    return update_user_health_profile(current_user, payload)


@app.post("/me/profile/reset", response_model=HealthProfileModel, tags=["personalization"])
def post_profile_reset(current_user: dict = Depends(get_current_user)):
    return reset_user_health_profile(current_user)


@app.get("/me/preferences", response_model=UserPreferencesModel, tags=["personalization"])
def get_preferences(current_user: dict = Depends(get_current_user)):
    return get_user_preferences(current_user)


@app.put("/me/preferences", response_model=UserPreferencesModel, tags=["personalization"])
def put_preferences(payload: UserPreferencesModel, current_user: dict = Depends(get_current_user)):
    return update_user_preferences(current_user, payload)


@app.put("/me/compare", response_model=CompareSelectionRequest, tags=["personalization"])
def put_compare(payload: CompareSelectionRequest, current_user: dict = Depends(get_current_user)):
    pair = update_compare_selection(current_user, payload.compareIds)
    return CompareSelectionRequest(compareIds=pair)


@app.get("/me/analyses", response_model=list[ProductAnalysis], tags=["personalization"])
def get_analyses(current_user: dict = Depends(get_current_user)):
    analyses, _ = list_user_analyses(current_user)
    return analyses


@app.post("/me/analyses", response_model=ProductAnalysis, status_code=status.HTTP_201_CREATED, tags=["personalization"])
def create_analysis(payload: ProductAnalysis, current_user: dict = Depends(get_current_user)):
    return save_user_analysis(str(current_user["_id"]), payload)


@app.post("/me/analyses/bulk", response_model=UserWorkspaceResponse, tags=["personalization"])
def bulk_create_analyses(payload: BulkAnalysesRequest, current_user: dict = Depends(get_current_user)):
    bulk_save_user_analyses(current_user, payload)
    return get_user_workspace(current_user)


@app.put("/me/analyses/{analysis_id}/bookmark", response_model=BookmarkResponse, tags=["personalization"])
def update_bookmark(analysis_id: str, payload: BookmarkRequest, current_user: dict = Depends(get_current_user)):
    return set_analysis_bookmark(current_user, analysis_id, payload.saved)


@app.delete("/me/analyses/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["personalization"])
def remove_analysis(analysis_id: str, current_user: dict = Depends(get_current_user)):
    delete_user_analysis(current_user, analysis_id)


@app.delete("/me/analyses", status_code=status.HTTP_204_NO_CONTENT, tags=["personalization"])
def remove_all_analyses(current_user: dict = Depends(get_current_user)):
    clear_user_analyses(current_user)


@app.get("/media/scans/{scan_id}/{variant}", tags=["media"])
def get_scan_media(
    scan_id: str,
    variant: Literal["full", "thumb"],
    uid: str = Query(..., min_length=1),
    exp: int = Query(...),
    sig: str = Query(..., min_length=1),
):
    """Serve a user's stored scan image via short-lived HMAC-signed URLs."""
    if not verify_signed_media_url(uid, scan_id, variant, exp, sig):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired media signature.")

    doc = get_database()["analyses"].find_one({"user_id": uid, "scanId": scan_id})
    storage = doc.get("image_storage") if isinstance(doc, dict) else None
    key_field = "fullKey" if variant == "full" else "thumbKey"
    key = storage.get(key_field) if isinstance(storage, dict) else None
    if not isinstance(key, str) or not key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan image not found.")

    stored = get_image_store().get(key)
    if stored is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan image not found.")

    data, mime_type = stored
    return Response(
        content=data,
        media_type=mime_type,
        headers={
            "Cache-Control": "private, max-age=600",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'",
        },
    )


@app.post(
    "/analyze",
    response_model=PipelineResult,
    responses={
        400: {"model": AnalysisError, "description": "Invalid or unsupported image input."},
        422: {"model": AnalysisError, "description": "The label cannot be read."},
        503: {"model": AnalysisError, "description": "An optional OCR provider is unavailable."},
    },
)
async def analyze_food_label(
    image: Optional[UploadFile] = File(None),
    file: Optional[UploadFile] = File(None),
    target_stage: Literal["upload", "ocr", "correction", "ner", "normalization", "risk"] = "risk",
    product_name: Annotated[Optional[str], Form()] = None,
    brand: Annotated[Optional[str], Form()] = None,
    category: Annotated[Optional[str], Form()] = None,
    include_health_profile: Annotated[bool, Form()] = False,
    current_user: dict | None = Depends(get_optional_current_user),
):
    """
    Validates, normalizes, extracts OCR text & sections, runs MLM correction,
    BERT tokenization, NER/KIE, ingredient normalization, and explainable risk rules.
    """
    scan_id = uuid.uuid4().hex
    started_at = time.perf_counter()
    upload = image or file
    if upload is None:
        log_stage(scan_id, "upload", started_at, error_category="invalid_image")
        return JSONResponse(
            status_code=400,
            content=AnalysisError(
                error="invalid_image",
                message="An image file is required in 'image' or 'file' form-data.",
                scan_id=scan_id,
            ).model_dump(),
        )

    try:
        contents = await _read_upload_limited(upload)
        prepared = prepare_uploaded_image(upload.filename, contents)
    except ImageInputError as error:
        err_category = error.category
        log_stage(scan_id, "upload", started_at, error_category=err_category)
        return JSONResponse(
            status_code=400,
            content=AnalysisError(error=err_category, message=str(error), scan_id=scan_id).model_dump(),
        )
    finally:
        await upload.close()

    log_stage(scan_id, "preprocess", started_at)

    if target_stage == "upload":
        return PipelineResult(
            scan_id=scan_id,
            status="partial",
            stage="upload",
            prepared_image=PreparedImageInfo(
                mime_type=prepared.mime_type,
                width=prepared.width,
                height=prepared.height,
            ),
            warnings=["Image preprocessing is complete. OCR has not run yet."],
        )

    # Read text and split it into label sections.
    ocr_started = time.perf_counter()
    try:
        ocr_res = run_ocr_pipeline(prepared.image_bytes)
    except UnreadableLabelError as error:
        log_stage(scan_id, "ocr", ocr_started, error_category="unreadable_label")
        return JSONResponse(
            status_code=422,
            content=AnalysisError(
                error="unreadable_label",
                message=str(error),
                scan_id=scan_id,
            ).model_dump(),
        )
    except OcrProviderUnavailableError as error:
        log_stage(scan_id, "ocr", ocr_started, error_category="ocr_provider_unavailable")
        return JSONResponse(
            status_code=503,
            content=AnalysisError(
                error="ocr_provider_unavailable",
                message=str(error),
                scan_id=scan_id,
            ).model_dump(),
        )

    log_stage(scan_id, "ocr", ocr_started)

    if target_stage == "ocr":
        return PipelineResult(
            scan_id=scan_id,
            status="partial",
            stage="ocr",
            prepared_image=PreparedImageInfo(
                mime_type=prepared.mime_type,
                width=prepared.width,
                height=prepared.height,
            ),
            ocr_blocks=ocr_res.ocr_blocks,
            extracted_sections=ocr_res.sections,
            warnings=["OCR text extraction and section splitting are complete. NLP correction has not run yet."],
        )

    # Correct OCR artifacts and prepare model tokens.
    corr_started = time.perf_counter()
    nlp_res = run_correction_and_tokenization(ocr_res.sections)
    log_stage(scan_id, "correction", corr_started)

    if target_stage == "correction":
        return PipelineResult(
            scan_id=scan_id,
            status="partial",
            stage="correction",
            prepared_image=PreparedImageInfo(
                mime_type=prepared.mime_type,
                width=prepared.width,
                height=prepared.height,
            ),
            ocr_blocks=ocr_res.ocr_blocks,
            extracted_sections=ocr_res.sections,
            corrected_sections=nlp_res.corrected_sections,
            corrections=nlp_res.corrections,
            tokenized_sections=nlp_res.tokenized_sections,
            warnings=["MLM correction and BERT tokenization are complete. NER/risk rules have not run yet."],
        )

    # Extract ingredients, allergens, and nutrient entities.
    ner_started = time.perf_counter()
    entities = run_ner_after_correction(nlp_res)
    log_stage(scan_id, "ner", ner_started)

    if target_stage == "ner":
        return PipelineResult(
            scan_id=scan_id,
            status="partial",
            stage="ner",
            prepared_image=PreparedImageInfo(
                mime_type=prepared.mime_type,
                width=prepared.width,
                height=prepared.height,
            ),
            ocr_blocks=ocr_res.ocr_blocks,
            extracted_sections=ocr_res.sections,
            corrected_sections=nlp_res.corrected_sections,
            corrections=nlp_res.corrections,
            tokenized_sections=nlp_res.tokenized_sections,
            entities=entities,
            warnings=["NER entity extraction is complete. Normalization and risk rules have not run yet."],
        )

    # Normalize extracted ingredient, additive, and allergen names.
    norm_started = time.perf_counter()
    normalizations = normalize_extracted_entities(entities)
    log_stage(scan_id, "normalization", norm_started)

    if target_stage == "normalization":
        return PipelineResult(
            scan_id=scan_id,
            status="partial",
            stage="normalization",
            prepared_image=PreparedImageInfo(
                mime_type=prepared.mime_type,
                width=prepared.width,
                height=prepared.height,
            ),
            ocr_blocks=ocr_res.ocr_blocks,
            extracted_sections=ocr_res.sections,
            corrected_sections=nlp_res.corrected_sections,
            corrections=nlp_res.corrections,
            tokenized_sections=nlp_res.tokenized_sections,
            entities=entities,
            normalizations=normalizations,
            warnings=["Ingredient normalization is complete. Regulatory risk rules have not run yet."],
        )

    # Evaluate food rules and assemble the product analysis response.
    risk_started = time.perf_counter()
    risk_res = evaluate_risk_rules(nlp_res.corrected_sections, entities)
    product_analysis = build_product_analysis(
        scan_id=scan_id,
        filename=prepared.filename,
        product_name=product_name,
        brand=brand,
        category=category,
        include_health_profile=include_health_profile,
        extraction_confidence=ocr_res.mean_confidence,
        ocr_blocks=ocr_res.ocr_blocks,
        corrected_sections=nlp_res.corrected_sections,
        corrections=nlp_res.corrections,
        entities=entities,
        risk_result=risk_res,
    )
    log_stage(scan_id, "risk", risk_started)

    if current_user is not None:
        uid = str(current_user["_id"])
        prefs = get_user_preferences(current_user)
        effective_scan_id = product_analysis.scanId or scan_id
        if product_analysis.scanId is None:
            product_analysis = product_analysis.model_copy(update={"scanId": effective_scan_id})

        image_storage_meta: dict | None = None
        uploaded_keys: list[str] = []
        if prefs.privacy.saveScanImagesLocally:
            variants = prepare_storage_variants(contents)
            store = get_image_store()
            full_key = build_scan_image_key(uid, effective_scan_id, "full")
            thumb_key = build_scan_image_key(uid, effective_scan_id, "thumb")
            base_meta = {"user_id": uid, "scan_id": effective_scan_id, "sha256": variants.sha256}
            store.put(full_key, variants.full_bytes, variants.mime_type, {**base_meta, "variant": "full"})
            uploaded_keys.append(full_key)
            store.put(thumb_key, variants.thumb_bytes, variants.mime_type, {**base_meta, "variant": "thumb"})
            uploaded_keys.append(thumb_key)
            image_storage_meta = {
                "provider": store.provider_name,
                "scanId": effective_scan_id,
                "fullKey": full_key,
                "thumbKey": thumb_key,
                "mimeType": variants.mime_type,
                "width": variants.width,
                "height": variants.height,
                "sizeBytes": len(variants.full_bytes),
                "sha256": variants.sha256,
            }

        try:
            product_analysis = save_user_analysis(
                uid,
                product_analysis,
                image_storage=image_storage_meta,
            )
        except Exception:
            if uploaded_keys:
                store = get_image_store()
                for key in uploaded_keys:
                    store.delete(key)
            raise

    return PipelineResult(
        scan_id=scan_id,
        status="complete",
        stage="risk",
        extraction_confidence=ocr_res.mean_confidence,
        prepared_image=PreparedImageInfo(
            mime_type=prepared.mime_type,
            width=prepared.width,
            height=prepared.height,
        ),
        ocr_blocks=ocr_res.ocr_blocks,
        extracted_sections=ocr_res.sections,
        corrected_sections=nlp_res.corrected_sections,
        corrections=nlp_res.corrections,
        tokenized_sections=nlp_res.tokenized_sections,
        entities=entities,
        normalizations=risk_res.normalizations,
        parsed_nutrients=risk_res.parsed_nutrients,
        nutrient_levels=risk_res.nutrient_levels,
        detected_allergens=risk_res.detected_allergens,
        detected_additives=risk_res.detected_additives,
        risk_warnings=risk_res.risk_warnings,
        product_analysis=product_analysis,
        warnings=[w.message for w in risk_res.risk_warnings],
    )

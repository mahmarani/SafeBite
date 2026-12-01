"""Local MongoDB-backed account and bearer-token authentication for SafeBite."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from typing import Annotated

from bson import ObjectId
from bson.errors import InvalidId
import bcrypt
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field, field_validator
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.api.db import get_database

TOKEN_EXPIRES_DAYS = 7

_security = HTTPBearer(auto_error=False)


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Full name must contain at least 2 characters.")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class AccountUpdateRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr

    @field_validator("full_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Full name must contain at least 2 characters.")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserResponse(BaseModel):
    id: str
    full_name: str
    email: EmailStr
    created_at: datetime


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


from backend.api.user_data import delete_all_user_data, initialize_user_workspace


def _database() -> Collection:
    """Return the users collection from the shared MongoDB database."""
    return get_database()["users"]


def _serialize_user(user: dict) -> UserResponse:
    return UserResponse(
        id=str(user["_id"]),
        full_name=user["full_name"],
        email=user["email"],
        created_at=user["created_at"],
    )


def _jwt_secret() -> str:
    # The development default makes local setup frictionless. Deployments must set JWT_SECRET.
    return os.getenv("JWT_SECRET", "local-development-secret-change-before-deployment")


def _create_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": user_id, "iat": now, "exp": now + timedelta(days=TOKEN_EXPIRES_DAYS)},
        _jwt_secret(),
        algorithm="HS256",
    )


def register_account(payload: RegisterRequest) -> AuthResponse:
    users = _database()
    now = datetime.now(timezone.utc)
    try:
        inserted = users.insert_one(
            {
                "full_name": payload.full_name,
                "email": str(payload.email),
                "password_hash": bcrypt.hashpw(payload.password.encode(), bcrypt.gensalt()).decode(),
                "created_at": now,
                "updated_at": now,
            }
        )
    except DuplicateKeyError as error:
        raise HTTPException(status_code=409, detail="An account with this email address already exists.") from error
    except PyMongoError as error:
        raise HTTPException(status_code=503, detail="Authentication service is unavailable.") from error

    initialize_user_workspace(inserted.inserted_id, payload.full_name)
    user = _serialize_user({"_id": inserted.inserted_id, "full_name": payload.full_name, "email": str(payload.email), "created_at": now})
    return AuthResponse(access_token=_create_token(user.id), user=user)


def login_account(payload: LoginRequest) -> AuthResponse:
    user = _database().find_one({"email": str(payload.email)})
    if not user or not bcrypt.checkpw(payload.password.encode(), user["password_hash"].encode()):
        raise HTTPException(status_code=401, detail="Incorrect email address or password.")
    public_user = _serialize_user(user)
    return AuthResponse(access_token=_create_token(public_user.id), user=public_user)


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_security)],
) -> dict:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Authentication is required.")
    try:
        payload = jwt.decode(credentials.credentials, _jwt_secret(), algorithms=["HS256"])
        user_id = payload.get("sub")
    except jwt.PyJWTError as error:
        raise HTTPException(status_code=401, detail="Your session is invalid or has expired.") from error
    if not user_id:
        raise HTTPException(status_code=401, detail="Your session is invalid or has expired.")

    try:
        user = _database().find_one({"_id": ObjectId(user_id)})
    except InvalidId as error:
        raise HTTPException(status_code=401, detail="Your session is invalid or has expired.") from error
    if not user:
        raise HTTPException(status_code=401, detail="Your session is invalid or has expired.")
    return user


def get_optional_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_security)],
) -> dict | None:
    """Resolve the current user when a bearer token is supplied; otherwise return None."""
    if credentials is None:
        return None
    return get_current_user(credentials)


def update_current_user(current_user: dict, payload: AccountUpdateRequest) -> UserResponse:
    users = _database()
    try:
        users.update_one(
            {"_id": current_user["_id"]},
            {"$set": {"full_name": payload.full_name, "email": str(payload.email), "updated_at": datetime.now(timezone.utc)}},
        )
    except DuplicateKeyError as error:
        raise HTTPException(status_code=409, detail="That email address is already associated with another account.") from error
    current_user.update(full_name=payload.full_name, email=str(payload.email))
    return _serialize_user(current_user)


def change_current_password(current_user: dict, payload: PasswordChangeRequest) -> None:
    if not bcrypt.checkpw(payload.current_password.encode(), current_user["password_hash"].encode()):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    _database().update_one(
        {"_id": current_user["_id"]},
        {"$set": {"password_hash": bcrypt.hashpw(payload.new_password.encode(), bcrypt.gensalt()).decode(), "updated_at": datetime.now(timezone.utc)}},
    )


def delete_current_user(current_user: dict) -> None:
    delete_all_user_data(current_user["_id"])
    _database().delete_one({"_id": current_user["_id"]})

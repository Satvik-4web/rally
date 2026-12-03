import base64
import ctypes
import hashlib
import hmac
import os
import secrets
from pathlib import Path
from typing import Optional
from fastapi import Header, HTTPException, Query, Request
from app.config import settings

TOKEN_FILE = settings.data_dir / ".rally_token"
APPROVAL_SECRET_FILE = settings.data_dir / ".rally_approval_secret"
MEDIA_KEY_FILE = settings.data_dir / ".rally_media.key"

ALLOWED_HOSTS = {"127.0.0.1:8765", "localhost:8765", "127.0.0.1", "localhost", "testserver"}
ALLOWED_ORIGINS = {
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8765",
    "http://localhost:8765",
    "null",  # Electron local file:// origin
}


def _mark_file_hidden_windows(path: Path) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
        except Exception:
            pass


def _dpapi_protect(raw_bytes: bytes) -> bytes:
    """Protects key material with current-user Windows DPAPI when available."""
    if os.name != "nt":
        return raw_bytes
    try:
        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = (ctypes.c_ubyte * len(raw_bytes))(*raw_bytes)
        in_blob = DATA_BLOB(len(raw_bytes), buf)
        out_blob = DATA_BLOB()
        if crypt32.CryptProtectData(ctypes.byref(in_blob), "RALLY3_KEY", None, None, None, 0x01, ctypes.byref(out_blob)):
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:
        pass
    return raw_bytes


def _dpapi_unprotect(protected_bytes: bytes) -> bytes:
    if os.name != "nt":
        return protected_bytes
    try:
        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = (ctypes.c_ubyte * len(protected_bytes))(*protected_bytes)
        in_blob = DATA_BLOB(len(protected_bytes), buf)
        out_blob = DATA_BLOB()
        if crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:
        pass
    return protected_bytes


def get_or_create_secret_file(path: Path, nbytes: int = 32) -> str:
    if path.exists():
        try:
            val = path.read_text(encoding="utf-8").strip()
            if len(val) >= 32:
                return val
        except Exception:
            pass
    val = secrets.token_hex(nbytes)
    try:
        path.write_text(val, encoding="utf-8")
        _mark_file_hidden_windows(path)
    except Exception as exc:
        print(f"[SECURITY] Warning: Could not write secret file {path.name}: {exc}")
    return val


def get_or_create_api_token() -> str:
    """Retrieves or generates the persistent 256-bit local API bearer token."""
    return get_or_create_secret_file(TOKEN_FILE, 32)


def get_or_create_approval_secret() -> str:
    """Retrieves or generates the out-of-band credential required for consequential approvals."""
    return get_or_create_secret_file(APPROVAL_SECRET_FILE, 32)


def get_or_create_media_key() -> bytes:
    """
    Retrieves or creates a 32-byte Fernet-compatible key for screenshot encryption at rest.
    On Windows, attempts DPAPI sealing of the key blob.
    """
    if MEDIA_KEY_FILE.exists():
        try:
            raw = MEDIA_KEY_FILE.read_bytes()
            unsealed = _dpapi_unprotect(raw)
            if len(unsealed) == 44:  # base64 urlsafe 32-byte key
                return unsealed
        except Exception:
            pass

    key = base64.urlsafe_b64encode(secrets.token_bytes(32))
    try:
        MEDIA_KEY_FILE.write_bytes(_dpapi_protect(key))
        _mark_file_hidden_windows(MEDIA_KEY_FILE)
    except Exception:
        pass
    return key


API_TOKEN = get_or_create_api_token()
APPROVAL_SECRET = get_or_create_approval_secret()
MEDIA_KEY = get_or_create_media_key()


def encrypt_bytes(data: bytes) -> bytes:
    """Encrypts screenshot/evidence bytes at rest using Fernet (AES-128-CBC + HMAC-SHA256)."""
    try:
        from cryptography.fernet import Fernet
        return b"FERNET:" + Fernet(MEDIA_KEY).encrypt(data)
    except Exception:
        # Pure-Python authenticated XOR stream fallback using SHA-256 keystream + HMAC tag
        nonce = secrets.token_bytes(16)
        raw_key = hashlib.sha256(MEDIA_KEY).digest()
        out = bytearray(len(data))
        for i in range(0, len(data), 32):
            block_key = hashlib.sha256(raw_key + nonce + i.to_bytes(4, "big")).digest()
            chunk = data[i:i + 32]
            for j, b in enumerate(chunk):
                out[i + j] = b ^ block_key[j]
        tag = hmac.new(raw_key, nonce + bytes(out), hashlib.sha256).digest()
        return b"PYENC1:" + nonce + tag + bytes(out)


def decrypt_bytes(blob: bytes) -> bytes:
    """Decrypts bytes encrypted by encrypt_bytes; returns raw PNG unchanged if unencrypted legacy."""
    if blob.startswith(b"FERNET:"):
        from cryptography.fernet import Fernet
        return Fernet(MEDIA_KEY).decrypt(blob[7:])
    if blob.startswith(b"PYENC1:"):
        payload = blob[7:]
        nonce = payload[:16]
        tag = payload[16:48]
        cipher = payload[48:]
        raw_key = hashlib.sha256(MEDIA_KEY).digest()
        expected = hmac.new(raw_key, nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("Encrypted evidence integrity check failed (HMAC mismatch)")
        out = bytearray(len(cipher))
        for i in range(0, len(cipher), 32):
            block_key = hashlib.sha256(raw_key + nonce + i.to_bytes(4, "big")).digest()
            chunk = cipher[i:i + 32]
            for j, b in enumerate(chunk):
                out[i + j] = b ^ block_key[j]
        return bytes(out)
    return blob


def validate_host_and_origin(request: Request) -> None:
    """
    Prevents DNS rebinding attacks and cross-origin hijacking from external websites.
    Rejects any request claiming to hit localhost via an external domain.
    """
    host = request.headers.get("host", "").lower().strip()
    if host and not any(host == h or host.startswith(f"{h}:") for h in {"127.0.0.1", "localhost", "testserver"}):
        raise HTTPException(
            status_code=403,
            detail=f"Security violation: Host '{host}' rejected. RALLY only binds to localhost/127.0.0.1.",
        )

    origin = request.headers.get("origin")
    if origin:
        origin_clean = origin.lower().rstrip("/")
        if (
            origin_clean not in ALLOWED_ORIGINS
            and not origin_clean.startswith("http://127.0.0.1:")
            and not origin_clean.startswith("http://localhost:")
        ):
            raise HTTPException(
                status_code=403,
                detail=f"Security violation: Untrusted Origin '{origin}' blocked. External web pages cannot control RALLY.",
            )


def verify_bearer_token(
    request: Request,
    authorization: Optional[str] = Header(None),
    token: Optional[str] = Query(None),
) -> str:
    if request.url.path in {"/api/v1/health", "/docs", "/openapi.json"}:
        return ""

    validate_host_and_origin(request)

    extracted = None
    if authorization and authorization.startswith("Bearer "):
        extracted = authorization[7:].strip()
    elif token:
        extracted = token.strip()

    if not extracted:
        raise HTTPException(
            status_code=401,
            detail="Authentication required: Missing RALLY bearer token in Authorization header or token query parameter.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not hmac.compare_digest(extracted, API_TOKEN):
        raise HTTPException(
            status_code=401,
            detail="Authentication failed: Invalid RALLY bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return extracted


def verify_approval_secret(
    request: Request,
    x_rally_approval_token: Optional[str] = Header(None),
) -> str:
    """
    Enforces out-of-band authorization for consequential actions (Tier 2/3 approvals).
    """
    validate_host_and_origin(request)

    if not x_rally_approval_token:
        raise HTTPException(
            status_code=403,
            detail="Self-approval blocked: Consequential action approval requires out-of-band X-Rally-Approval-Token.",
        )

    if not hmac.compare_digest(x_rally_approval_token.strip(), APPROVAL_SECRET):
        raise HTTPException(
            status_code=403,
            detail="Approval rejected: Invalid out-of-band approval token.",
        )

    return x_rally_approval_token

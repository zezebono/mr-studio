"""Authentication & Private Friends Club user management.

Supports 3 seamless modes controlled by environment variables:
  1. "accounts" (INVITE_CODE set): Invite-code signup + username/password login (Cloud / Friends mode)
  2. "pin"      (KARAOKE_PIN set, no INVITE_CODE): Single PIN lock (./run-remote.sh)
  3. "none"     (neither set): Local open access (./run.sh)
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Literal, Optional

from . import cloud_storage
from .config import DATA_DIR

AUTH_COOKIE_NAME = "mr_studio_auth"
USERS_LOCAL_PATH = DATA_DIR / "users.json"
USERS_R2_KEY = "system/users.json"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days

_users_lock = threading.RLock()
_users_cache: Optional[dict[str, dict]] = None
_users_cache_ts: float = 0.0

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{2,24}$")


def auth_mode() -> Literal["accounts", "pin", "none"]:
    if os.environ.get("INVITE_CODE", "").strip():
        return "accounts"
    if os.environ.get("KARAOKE_PIN", "").strip():
        return "pin"
    return "none"


def configured_pin() -> str:
    return os.environ.get("KARAOKE_PIN", "").strip()


def configured_invite_code() -> str:
    return os.environ.get("INVITE_CODE", "").strip()


def configured_admin_invite_code() -> str:
    return os.environ.get("ADMIN_INVITE_CODE", "").strip()


def _auth_secret() -> bytes:
    env_sec = os.environ.get("AUTH_SECRET", "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    sf_path = DATA_DIR / ".auth_secret"
    if sf_path.exists():
        val = sf_path.read_text(encoding="utf-8").strip()
        if val:
            return val.encode("utf-8")
    val = secrets.token_hex(32)
    sf_path.write_text(val, encoding="utf-8")
    try:
        os.chmod(sf_path, 0o600)
    except Exception:
        pass
    return val.encode("utf-8")


# ---------------- PIN Mode Tokens ----------------


def expected_pin_token(pin: str) -> str:
    return hmac.new(_auth_secret(), f"mr_studio:{pin}".encode("utf-8"), hashlib.sha256).hexdigest()


def verify_pin_cookie(cookie_val: str) -> bool:
    pin = configured_pin()
    if not pin or not cookie_val:
        return False
    return hmac.compare_digest(cookie_val, expected_pin_token(pin))


# ---------------- Accounts Mode (scrypt + Signed Session Cookie) ----------------


def _hash_password(password: str, salt_hex: Optional[str] = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return salt.hex(), dk.hex()


def _verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    try:
        _, dk_hex = _hash_password(password, salt_hex)
        return hmac.compare_digest(dk_hex, expected_hash_hex)
    except Exception:
        return False


def _load_users(force: bool = False) -> dict[str, dict]:
    global _users_cache, _users_cache_ts
    with _users_lock:
        if not force and _users_cache is not None and (time.time() - _users_cache_ts) < 15.0:
            return _users_cache

        data = None
        if cloud_storage.is_r2_enabled():
            data = cloud_storage.get_json(USERS_R2_KEY)
        if data is None and USERS_LOCAL_PATH.exists():
            try:
                data = json.loads(USERS_LOCAL_PATH.read_text(encoding="utf-8"))
            except Exception:
                data = None

        users = data.get("users", {}) if isinstance(data, dict) else {}
        if not isinstance(users, dict):
            users = {}
        _users_cache = users
        _users_cache_ts = time.time()
        return users


def _save_users(users: dict[str, dict]) -> None:
    global _users_cache, _users_cache_ts
    with _users_lock:
        payload = {"users": users}
        tmp = USERS_LOCAL_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(USERS_LOCAL_PATH)
        if cloud_storage.is_r2_enabled():
            cloud_storage.put_json(USERS_R2_KEY, payload)
        _users_cache = users
        _users_cache_ts = time.time()


def register_user(
    username: str,
    password: str,
    invite_code: str,
    display_name: Optional[str] = None,
) -> dict:
    uname = (username or "").strip().lower()
    dname = (display_name or username or "").strip()[:24]
    code = (invite_code or "").strip()

    if not USERNAME_RE.match(uname):
        raise ValueError("아이디는 영문·숫자·밑줄 2~24자로 입력해 주세요.")
    if len(password or "") < 4:
        raise ValueError("비밀번호는 4자 이상으로 입력해 주세요.")

    std_code = configured_invite_code()
    admin_code = configured_admin_invite_code()
    is_admin_invite = bool(admin_code and hmac.compare_digest(code, admin_code))
    is_std_invite = bool(std_code and hmac.compare_digest(code, std_code))
    if not (is_std_invite or is_admin_invite):
        raise PermissionError("초대코드가 올바르지 않습니다.")

    with _users_lock:
        users = dict(_load_users(force=True))
        if uname in users:
            raise ValueError("이미 사용 중인 아이디입니다.")

        # First registered account automatically becomes admin
        role = "admin" if (is_admin_invite or len(users) == 0) else "member"
        salt_hex, hash_hex = _hash_password(password)
        user_record = {
            "id": secrets.token_hex(8),
            "username": uname,
            "display_name": dname or uname,
            "role": role,
            "salt": salt_hex,
            "password_hash": hash_hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        users[uname] = user_record
        _save_users(users)
        return _public_user(user_record)


def authenticate_user(username: str, password: str) -> Optional[dict]:
    uname = (username or "").strip().lower()
    users = _load_users(force=False)
    rec = users.get(uname)
    if not rec:
        users = _load_users(force=True)
        rec = users.get(uname)
    if not rec:
        return None
    if not _verify_password(password or "", rec["salt"], rec["password_hash"]):
        return None
    return _public_user(rec)


def _public_user(rec: dict) -> dict:
    return {
        "id": rec["id"],
        "username": rec["username"],
        "display_name": rec.get("display_name") or rec["username"],
        "role": rec.get("role", "member"),
    }


def create_session_token(user: dict) -> str:
    payload = {
        "uid": user["id"],
        "u": user["username"],
        "n": user["display_name"],
        "r": user["role"],
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_auth_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"v1.{raw}.{sig}"


def verify_session_token(token: str) -> Optional[dict]:
    if not token or not token.startswith("v1."):
        return None
    parts = token.split(".", 2)
    if len(parts) != 3:
        return None
    _, raw, sig = parts
    expected = hmac.new(_auth_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return {
            "id": payload["uid"],
            "username": payload["u"],
            "display_name": payload.get("n") or payload["u"],
            "role": payload.get("r", "member"),
        }
    except Exception:
        return None


def get_request_user(cookie_val: str) -> Optional[dict]:
    mode = auth_mode()
    if mode == "none":
        return {"id": "local", "username": "local", "display_name": "로컬 사용자", "role": "admin"}
    if mode == "pin":
        if verify_pin_cookie(cookie_val):
            return {"id": "pin", "username": "guest", "display_name": "PIN 사용자", "role": "admin"}
        return None
    return verify_session_token(cookie_val)

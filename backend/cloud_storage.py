"""Dual-mode storage backend: Local filesystem + Cloudflare R2 (S3-compatible).

When R2_BUCKET and credentials are set in environment variables, all song metadata,
stems, pitched MR files, covers, user accounts, and room AFS profiles are persisted
to Cloudflare R2 and served directly via R2 presigned/public URLs ($0 egress).
When R2_BUCKET is not set, all operations are local no-ops.
"""

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("ai-karaoke")

_client_lock = threading.Lock()
_s3_client = None


def is_r2_enabled() -> bool:
    return bool(
        os.environ.get("R2_BUCKET", "").strip()
        and os.environ.get("R2_ACCESS_KEY_ID", "").strip()
        and os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
        and (
            os.environ.get("R2_ENDPOINT_URL", "").strip()
            or os.environ.get("R2_ACCOUNT_ID", "").strip()
        )
    )


def r2_bucket() -> str:
    return os.environ.get("R2_BUCKET", "").strip()


def r2_endpoint_url() -> str:
    explicit = os.environ.get("R2_ENDPOINT_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    account_id = os.environ.get("R2_ACCOUNT_ID", "").strip()
    return f"https://{account_id}.r2.cloudflarestorage.com"


def r2_public_base_url() -> str:
    return os.environ.get("R2_PUBLIC_BASE_URL", "").strip().rstrip("/")


def _get_client():
    global _s3_client
    if _s3_client is not None:
        return _s3_client
    with _client_lock:
        if _s3_client is not None:
            return _s3_client
        import boto3
        from botocore.config import Config

        _s3_client = boto3.client(
            "s3",
            endpoint_url=r2_endpoint_url(),
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(),
            region_name="auto",
            config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
        )
        return _s3_client


def put_json(key: str, data: Any) -> None:
    if not is_r2_enabled():
        return
    body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    _get_client().put_object(
        Bucket=r2_bucket(),
        Key=key,
        Body=body,
        ContentType="application/json; charset=utf-8",
    )


def get_json(key: str) -> Optional[Any]:
    if not is_r2_enabled():
        return None
    try:
        resp = _get_client().get_object(Bucket=r2_bucket(), Key=key)
        return json.loads(resp["Body"].read().decode("utf-8"))
    except Exception as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        if code in {"NoSuchKey", "404", "NotFound"}:
            return None
        logger.warning("R2 get_json(%s) failed: %s", key, exc)
        return None


def put_file(key: str, local_path: Path, content_type: str = "application/octet-stream") -> None:
    if not is_r2_enabled() or not local_path.exists():
        return
    _get_client().upload_file(
        str(local_path),
        r2_bucket(),
        key,
        ExtraArgs={"ContentType": content_type},
    )


def download_file(key: str, local_path: Path) -> bool:
    if not is_r2_enabled():
        return local_path.exists()
    local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = local_path.with_suffix(local_path.suffix + ".dl")
    try:
        _get_client().download_file(r2_bucket(), key, str(tmp))
        tmp.replace(local_path)
        return True
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        if code not in {"NoSuchKey", "404", "NotFound"}:
            logger.warning("R2 download_file(%s) failed: %s", key, exc)
        return False


def ensure_local(key: str, local_path: Path) -> bool:
    if local_path.exists():
        return True
    return download_file(key, local_path)


def exists(key: str) -> bool:
    if not is_r2_enabled():
        return False
    try:
        _get_client().head_object(Bucket=r2_bucket(), Key=key)
        return True
    except Exception:
        return False


def list_keys(prefix: str) -> list[str]:
    if not is_r2_enabled():
        return []
    keys: list[str] = []
    paginator = _get_client().get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=r2_bucket(), Prefix=prefix):
        for obj in page.get("Contents", []):
            keys.append(obj["Key"])
    return keys


def delete_key(key: str) -> None:
    if not is_r2_enabled():
        return
    try:
        _get_client().delete_object(Bucket=r2_bucket(), Key=key)
    except Exception as exc:
        logger.warning("R2 delete_key(%s) failed: %s", key, exc)


def delete_prefix(prefix: str) -> int:
    if not is_r2_enabled():
        return 0
    keys = list_keys(prefix)
    if not keys:
        return 0
    client = _get_client()
    deleted = 0
    for i in range(0, len(keys), 500):
        batch = [{"Key": k} for k in keys[i : i + 500]]
        client.delete_objects(Bucket=r2_bucket(), Delete={"Objects": batch})
        deleted += len(batch)
    return deleted


def media_url(key: str, expires_in: int = 3600) -> Optional[str]:
    """Return a direct Cloudflare R2 URL (public custom domain or signed URL)."""
    if not is_r2_enabled():
        return None
    pub = r2_public_base_url()
    if pub:
        return f"{pub}/{key.lstrip('/')}"
    return _get_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": r2_bucket(), "Key": key},
        ExpiresIn=expires_in,
    )

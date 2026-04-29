"""Tencent Cloud COS gateway — async-safe upload via asyncio.to_thread.

All COS SDK calls are synchronous. This module wraps them in asyncio.to_thread
to avoid blocking the FastAPI event loop.

Configuration — set these environment variables (or in config/.env):
  COS_SECRET_ID     — Tencent Cloud SecretId
  COS_SECRET_KEY    — Tencent Cloud SecretKey
  COS_REGION        — Bucket region (default: ap-guangzhou)
  COS_BUCKET        — Bucket name (required)
  COS_PREFIX        — Object key prefix (default: mun-submissions/)
"""

import asyncio
import os

COS_SECRET_ID = os.getenv("COS_SECRET_ID", "")
COS_SECRET_KEY = os.getenv("COS_SECRET_KEY", "")
COS_REGION = os.getenv("COS_REGION", "ap-guangzhou")
COS_BUCKET = os.getenv("COS_BUCKET", "")
COS_PREFIX = os.getenv("COS_PREFIX", "mun-submissions/")

_cos_client = None


def _build_client():
    """Lazily build and cache the COS client singleton."""
    global _cos_client
    if _cos_client is not None:
        return _cos_client

    missing = []
    if not COS_SECRET_ID:
        missing.append("COS_SECRET_ID")
    if not COS_SECRET_KEY:
        missing.append("COS_SECRET_KEY")
    if not COS_BUCKET:
        missing.append("COS_BUCKET")
    if missing:
        raise RuntimeError(
            f"COS 未配置 — 缺少环境变量: {', '.join(missing)}。"
            f"请在 config/.env 或系统环境变量中设置。"
        )

    try:
        from qcloud_cos import CosConfig, CosS3Client
    except ImportError:
        raise RuntimeError(
            "缺少腾讯云 COS SDK。请执行: pip install cos-python-sdk-v5"
        )

    config = CosConfig(Region=COS_REGION, SecretId=COS_SECRET_ID, SecretKey=COS_SECRET_KEY)
    _cos_client = CosS3Client(config)
    return _cos_client


async def put_object(object_key: str, body: bytes, content_type: str = "application/json") -> dict:
    """Upload a bytes body to COS asynchronously.

    Uses asyncio.to_thread so the synchronous COS SDK call does NOT block
    the FastAPI event loop. The caller MUST await the result.

    Args:
        object_key: The object key (filename) within the COS bucket.
        body: Raw bytes to upload.
        content_type: MIME type for the object.

    Returns:
        dict with keys: etag, key

    Raises:
        RuntimeError: On upload failure or missing COS configuration.
    """
    client = _build_client()
    full_key = f"{COS_PREFIX.rstrip('/')}/{object_key}"

    def _sync_upload():
        return client.put_object(
            Bucket=COS_BUCKET,
            Body=body,
            Key=full_key,
            ContentType=content_type,
        )

    try:
        response = await asyncio.to_thread(_sync_upload)
        return {
            "etag": response.get("ETag", ""),
            "key": full_key,
        }
    except Exception as exc:
        raise RuntimeError(f"COS 上传失败 [{object_key}]: {exc}") from exc


async def put_json(object_key: str, json_str: str) -> dict:
    """Upload a JSON string to COS (convenience wrapper around put_object)."""
    return await put_object(object_key, json_str.encode("utf-8"), content_type="application/json")


async def get_object_bytes(object_key: str) -> bytes:
    """Download an object from COS as raw bytes, via asyncio.to_thread.

    The object_key may include a prefix (e.g. 'mun-submissions/foo.json') or
    be a bare filename — the function tries the raw key first, then falls back
    to prefix + key.
    """
    client = _build_client()

    def _sync_download(key: str):
        return client.get_object(Bucket=COS_BUCKET, Key=key)

    # Try the key as-is first, then with prefix
    candidates = [object_key]
    prefix = COS_PREFIX.rstrip("/")
    if prefix and not object_key.startswith(prefix):
        candidates.append(f"{prefix}/{object_key}")

    last_err = None
    for key in candidates:
        try:
            response = await asyncio.to_thread(_sync_download, key)
            body = response["Body"].get_raw_stream()
            return body.read()
        except Exception as exc:
            last_err = exc
            continue

    raise RuntimeError(f"COS 下载失败 [{object_key}]: {last_err}")


async def get_json(object_key: str) -> dict:
    """Download a JSON object from COS and parse it into a dict."""
    import json as _json
    raw = await get_object_bytes(object_key)
    return _json.loads(raw.decode("utf-8"))

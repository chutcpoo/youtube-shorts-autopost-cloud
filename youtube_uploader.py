"""ตัวอัปโหลดวิดีโอขึ้น YouTube Shorts ผ่าน YouTube Data API v3 (resumable chunk + retry)."""

from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from config import is_configured

LOGGER = logging.getLogger("autopost.youtube")

YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
RETRYABLE_STATUS_CODES = {500, 502, 503, 504}


class YouTubeUploadError(RuntimeError):
    """ข้อผิดพลาดพื้นฐานระหว่างอัปโหลดไป YouTube."""


class YouTubeAuthError(YouTubeUploadError):
    """OAuth2 credentials ไม่ถูกต้องหรือ Refresh Token หมดอายุ."""


class YouTubeQuotaError(YouTubeUploadError):
    """โควต้า YouTube Data API v3 หมด."""


def normalize_hashtags(hashtags: list[str] | None, *, auto_shorts: bool = True) -> list[str]:
    """จัดรูปแบบรายการ hashtag และเติม #Shorts อัตโนมัติเมื่อเปิดใช้งาน."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in hashtags or []:
        tag = str(raw).strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = "#" + tag.replace(" ", "")
        lower = tag.lower()
        if lower not in seen:
            result.append(tag)
            seen.add(lower)
    if auto_shorts and "#shorts" not in seen:
        result.append("#Shorts")
    return result


def build_youtube_metadata(
    *,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    hashtags: list[str] | None = None,
    category_id: str = "22",
    privacy_status: str = "public",
    made_for_kids: bool = False,
    publish_at: str | datetime | None = None,
    auto_shorts_tag: bool = True,
) -> dict[str, Any]:
    """สร้าง request body สำหรับ videos().insert ตามสเปก YouTube Data API v3."""
    clean_title = (title or "Untitled Short").strip()
    formatted_hashtags = normalize_hashtags(hashtags, auto_shorts=auto_shorts_tag)

    # เติม #Shorts ลงใน title หรือ description (ถ้ายังไม่มีใน title และพื้นที่พอ)
    has_shorts_in_title = "#shorts" in clean_title.lower()
    if auto_shorts_tag and not has_shorts_in_title and len(clean_title) <= 92:
        clean_title = f"{clean_title} #Shorts"
    if len(clean_title) > 100:
        clean_title = clean_title[:100].rstrip()

    desc = (description or "").strip()
    existing_lower = desc.lower()
    missing_desc_tags = [tag for tag in formatted_hashtags if tag.lower() not in existing_lower]
    if missing_desc_tags:
        desc = f"{desc}\n\n{' '.join(missing_desc_tags)}".strip() if desc else " ".join(missing_desc_tags)
    if len(desc) > 5000:
        desc = desc[:5000]

    clean_tags: list[str] = []
    seen_tags: set[str] = set()
    for raw in list(tags or []) + [t.lstrip("#") for t in formatted_hashtags]:
        item = str(raw).strip().lstrip("#")
        if not item:
            continue
        if item.lower() not in seen_tags:
            clean_tags.append(item)
            seen_tags.add(item.lower())

    status: dict[str, Any] = {
        "privacyStatus": privacy_status.strip().lower(),
        "selfDeclaredMadeForKids": bool(made_for_kids),
    }

    if publish_at:
        iso_publish = format_rfc3339_utc(publish_at)
        # YouTube บังคับว่าหากกำหนด publishAt ต้องตั้ง privacyStatus เป็น private เท่านั้น
        status["privacyStatus"] = "private"
        status["publishAt"] = iso_publish

    return {
        "snippet": {
            "title": clean_title,
            "description": desc,
            "tags": clean_tags,
            "categoryId": str(category_id or "22"),
        },
        "status": status,
    }


def format_rfc3339_utc(value: str | datetime) -> str:
    """แปลงเวลาเป็น RFC3339 UTC รูปแบบ YYYY-MM-DDTHH:MM:SSZ."""
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    else:
        text = str(value).strip()
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_http_error_reason(exc: HttpError) -> str:
    try:
        import json

        content = json.loads(exc.content.decode("utf-8"))
        errors = content.get("error", {}).get("errors", [])
        if errors:
            return str(errors[0].get("reason", ""))
    except Exception:
        pass
    return ""


class YouTubeUploader:
    """Client สำหรับอัปโหลดวิดีโอแบบ Resumable Chunk ไป YouTube Shorts."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        *,
        chunk_size_mb: int = 8,
        max_retries: int = 5,
        auto_shorts_tag: bool = True,
        default_category_id: str = "22",
        default_privacy: str = "public",
        default_made_for_kids: bool = False,
        service: Any | None = None,
    ) -> None:
        if service is None:
            if not all(is_configured(v) for v in (client_id, client_secret, refresh_token)):
                raise YouTubeAuthError(
                    "ยังไม่ได้ตั้งค่า YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN"
                )
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.refresh_token = refresh_token.strip()
        self.chunk_size = max(256 * 1024, int(chunk_size_mb) * 1024 * 1024)
        self.max_retries = max(1, max_retries)
        self.auto_shorts_tag = auto_shorts_tag
        self.default_category_id = str(default_category_id)
        self.default_privacy = default_privacy
        self.default_made_for_kids = default_made_for_kids
        self._service = service

    def _build_service(self) -> Any:
        if self._service is not None:
            return self._service
        creds = Credentials(
            token=None,
            refresh_token=self.refresh_token,
            token_uri=GOOGLE_TOKEN_URI,
            client_id=self.client_id,
            client_secret=self.client_secret,
            scopes=[YOUTUBE_UPLOAD_SCOPE],
        )
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise YouTubeAuthError(
                f"ไม่สามารถ refresh YouTube OAuth2 token ได้: {exc} (กรุณารัน python get_yt_token.py ใหม่)"
            ) from exc
        self._service = build("youtube", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def upload_short(
        self,
        video_path: str | Path,
        *,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        hashtags: list[str] | None = None,
        category_id: str | None = None,
        privacy_status: str | None = None,
        made_for_kids: bool | None = None,
        publish_at: str | datetime | None = None,
        auto_shorts_tag: bool | None = None,
    ) -> dict[str, Any]:
        """อัปโหลดวิดีโอขึ้น YouTube ด้วย resumable chunk upload พร้อม retry."""
        path = Path(video_path)
        if not path.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์วิดีโอ: {path}")

        body = build_youtube_metadata(
            title=title,
            description=description,
            tags=tags,
            hashtags=hashtags,
            category_id=category_id or self.default_category_id,
            privacy_status=privacy_status or self.default_privacy,
            made_for_kids=self.default_made_for_kids if made_for_kids is None else made_for_kids,
            publish_at=publish_at,
            auto_shorts_tag=self.auto_shorts_tag if auto_shorts_tag is None else auto_shorts_tag,
        )

        service = self._build_service()
        media = MediaFileUpload(
            str(path),
            mimetype="video/mp4",
            chunksize=self.chunk_size,
            resumable=True,
        )
        request = service.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media,
        )

        LOGGER.info(
            "YouTube Shorts upload start: %s | title=%r | privacy=%s",
            path.name,
            body["snippet"]["title"],
            body["status"]["privacyStatus"],
        )

        response: dict[str, Any] | None = None
        retry = 0
        while response is None:
            try:
                status, response = request.next_chunk()
                if status:
                    LOGGER.info("YouTube upload progress: %.1f%%", status.progress() * 100)
                retry = 0
            except HttpError as exc:
                http_status = getattr(getattr(exc, "resp", None), "status", None)
                reason = _extract_http_error_reason(exc)
                if http_status == 401:
                    raise YouTubeAuthError(f"YouTube Auth ล้มเหลว (401): {exc}") from exc
                if reason in {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded"}:
                    raise YouTubeQuotaError(f"YouTube quota เกินขีดจำกัด ({reason}): {exc}") from exc
                if http_status in RETRYABLE_STATUS_CODES and retry < self.max_retries:
                    retry += 1
                    sleep_sec = min(60.0, (2 ** retry) + random.uniform(0, 1))
                    LOGGER.warning(
                        "YouTube HTTP %s — retry %d/%d in %.1fs",
                        http_status,
                        retry,
                        self.max_retries,
                        sleep_sec,
                    )
                    time.sleep(sleep_sec)
                    continue
                raise YouTubeUploadError(f"YouTube upload ล้มเหลว (HTTP {http_status}, {reason}): {exc}") from exc
            except RefreshError as exc:
                raise YouTubeAuthError(f"YouTube OAuth2 token หมดอายุระหว่างอัปโหลด: {exc}") from exc
            except (OSError, ConnectionError, TimeoutError) as exc:
                if retry < self.max_retries:
                    retry += 1
                    sleep_sec = min(60.0, (2 ** retry) + random.uniform(0, 1))
                    LOGGER.warning(
                        "YouTube network error: %s — retry %d/%d in %.1fs",
                        exc,
                        retry,
                        self.max_retries,
                        sleep_sec,
                    )
                    time.sleep(sleep_sec)
                    continue
                raise YouTubeUploadError(f"เชื่อมต่อ YouTube ล้มเหลวหลังลอง {self.max_retries} ครั้ง: {exc}") from exc

        video_id = str(response.get("id", ""))
        if not video_id:
            raise YouTubeUploadError(f"YouTube ไม่คืนค่า video id: {response}")

        return {
            "platform": "youtube",
            "video_id": video_id,
            "url": f"https://www.youtube.com/shorts/{video_id}",
            "title": body["snippet"]["title"],
            "privacy_status": body["status"]["privacyStatus"],
            "publish_at": body["status"].get("publishAt"),
            "response": response,
        }

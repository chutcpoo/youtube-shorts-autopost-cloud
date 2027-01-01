"""ตัวอัปโหลดวิดีโอขึ้น Facebook Page ผ่าน Graph API (รองรับทั้ง Reels และ Video)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from config import is_configured

LOGGER = logging.getLogger("autopost.facebook")

GRAPH_BASE_URL = "https://graph.facebook.com"
GRAPH_VIDEO_BASE_URL = "https://graph-video.facebook.com"
RUPLOAD_BASE_URL = "https://rupload.facebook.com"

# รหัสข้อผิดพลาดของ Meta Graph API
_TOKEN_ERROR_CODES = {102, 190}
_PERMISSION_ERROR_CODES = {10, 200, 210, 220, 230, 240, 250, 283, 294, 299, 803}
_RATE_LIMIT_ERROR_CODES = {4, 17, 32, 613, 80000, 80001, 80002, 80003, 80004, 80005, 80006, 80014}


class FacebookUploadError(RuntimeError):
    """ข้อผิดพลาดพื้นฐานระหว่างอัปโหลดไป Facebook Graph API."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        subcode: int | None = None,
        http_status: int | None = None,
        fbtrace_id: str | None = None,
        error_type: str | None = None,
        raw: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.subcode = subcode
        self.http_status = http_status
        self.fbtrace_id = fbtrace_id
        self.error_type = error_type
        self.raw = raw


class FacebookAuthError(FacebookUploadError):
    """Token หมดอายุ หรือไม่ถูกต้อง."""


class FacebookPermissionError(FacebookUploadError):
    """สิทธิ์ของ Page Access Token ไม่เพียงพอ."""


class FacebookRateLimitError(FacebookUploadError):
    """เรียก Graph API เกินขีดจำกัด (Rate Limit)."""


def _classify_fb_error(
    response: requests.Response,
    *,
    context: str,
) -> FacebookUploadError:
    status = response.status_code
    payload: Any = None
    try:
        payload = response.json()
    except ValueError:
        payload = response.text

    err = payload.get("error", {}) if isinstance(payload, dict) else {}
    code = err.get("code")
    subcode = err.get("error_subcode")
    fbtrace_id = err.get("fbtrace_id")
    err_type = err.get("type")
    err_msg = err.get("message") or (str(payload)[:500] if payload else response.reason)

    details = f"Facebook API error ระหว่าง {context} (HTTP {status}"
    if code is not None:
        details += f", code={code}"
    if subcode is not None:
        details += f", subcode={subcode}"
    if fbtrace_id:
        details += f", trace={fbtrace_id}"
    details += f"): {err_msg}"

    kwargs = {
        "code": code,
        "subcode": subcode,
        "http_status": status,
        "fbtrace_id": fbtrace_id,
        "error_type": err_type,
        "raw": payload,
    }

    if code in _TOKEN_ERROR_CODES or status == 401 or err_type == "OAuthException" and code == 190:
        hint = " (กรุณาต่ออายุหรือออก Long-Lived Page Access Token ใหม่)"
        return FacebookAuthError(details + hint, **kwargs)

    if code in _RATE_LIMIT_ERROR_CODES or status == 429:
        hint = " (ติด Rate Limit กรุณารอสักครู่แล้วลองใหม่)"
        return FacebookRateLimitError(details + hint, **kwargs)

    if (
        code in _PERMISSION_ERROR_CODES
        or (isinstance(code, int) and 200 <= code <= 299)
        or status == 403
        or "permission" in str(err_msg).lower()
    ):
        hint = " (ตรวจสอบสิทธิ์ pages_manage_posts, pages_read_engagement, pages_show_list)"
        return FacebookPermissionError(details + hint, **kwargs)

    return FacebookUploadError(details, **kwargs)


def _format_caption(description: str, hashtags: list[str] | None = None) -> str:
    base = (description or "").strip()
    tags = []
    seen = {t.lower() for t in base.split() if t.startswith("#")}
    for raw in hashtags or []:
        tag = raw.strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = "#" + tag.replace(" ", "")
        if tag.lower() not in seen:
            tags.append(tag)
            seen.add(tag.lower())
    if not tags:
        return base
    if not base:
        return " ".join(tags)
    return f"{base}\n\n{' '.join(tags)}"


def _to_unix_timestamp(value: str | int | float | datetime | None) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


class FacebookUploader:
    """Client สำหรับอัปโหลด Reels และ Video ไปยัง Facebook Page."""

    def __init__(
        self,
        page_id: str,
        page_access_token: str,
        *,
        api_version: str = "v22.0",
        timeout: int = 120,
        max_retries: int = 3,
        session: requests.Session | None = None,
    ) -> None:
        if not is_configured(page_id):
            raise FacebookAuthError("ยังไม่ได้ตั้งค่า FB_PAGE_ID หรือยังเป็น placeholder")
        if not is_configured(page_access_token):
            raise FacebookAuthError("ยังไม่ได้ตั้งค่า FB_PAGE_ACCESS_TOKEN หรือยังเป็น placeholder")

        self.page_id = page_id.strip()
        self.page_access_token = page_access_token.strip()
        self.api_version = api_version.strip().lstrip("/")
        if not self.api_version.startswith("v"):
            self.api_version = f"v{self.api_version}"
        self.timeout = timeout
        self.max_retries = max(1, max_retries)
        self.session = session or requests.Session()

    def _request(
        self,
        method: str,
        url: str,
        *,
        context: str,
        retryable: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        kwargs.setdefault("timeout", self.timeout)
        last_exc: Exception | None = None
        attempts = self.max_retries if retryable else 1

        for attempt in range(1, attempts + 1):
            try:
                response = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt >= attempts:
                    raise FacebookUploadError(f"เชื่อมต่อ Facebook API ล้มเหลว ({context}): {exc}") from exc
                sleep_sec = 2 ** (attempt - 1)
                LOGGER.warning(
                    "Facebook network error (%s) attempt %d/%d: %s — retry in %ss",
                    context,
                    attempt,
                    attempts,
                    exc,
                    sleep_sec,
                )
                time.sleep(sleep_sec)
                continue

            if response.ok:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise FacebookUploadError(
                        f"ไม่สามารถอ่าน JSON response จาก Facebook ({context}): {response.text[:300]}"
                    ) from exc
                if isinstance(data, dict) and "error" in data:
                    fb_err = _classify_fb_error(response, context=context)
                    raise fb_err
                return data if isinstance(data, dict) else {"data": data}

            fb_err = _classify_fb_error(response, context=context)
            should_retry = (
                retryable
                and attempt < attempts
                and (
                    isinstance(fb_err, FacebookRateLimitError)
                    or (fb_err.http_status is not None and fb_err.http_status >= 500)
                )
            )
            if not should_retry:
                raise fb_err
            sleep_sec = 2 ** (attempt - 1)
            LOGGER.warning(
                "Facebook retryable error (%s) attempt %d/%d: %s — retry in %ss",
                context,
                attempt,
                attempts,
                fb_err,
                sleep_sec,
            )
            time.sleep(sleep_sec)

        raise FacebookUploadError(f"Facebook API ล้มเหลว ({context}): {last_exc}")

    def upload_reel(
        self,
        video_path: str | Path,
        *,
        description: str = "",
        title: str = "",
        hashtags: list[str] | None = None,
        scheduled_publish_time: str | int | float | datetime | None = None,
        video_state: str = "PUBLISHED",
    ) -> dict[str, Any]:
        """อัปโหลด Facebook Reels แบบครบ 3 ขั้นตอน: start -> upload (rupload) -> finish."""
        path = Path(video_path)
        if not path.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์วิดีโอ: {path}")

        file_size = path.stat().st_size
        caption = _format_caption(description or title, hashtags)
        reels_url = f"{GRAPH_BASE_URL}/{self.api_version}/{self.page_id}/video_reels"

        # ขั้นที่ 1: start
        LOGGER.info("FB Reels [1/3] start session (%s, %d bytes)", path.name, file_size)
        start_data = self._request(
            "POST",
            reels_url,
            context="reels:start",
            data={
                "upload_phase": "start",
                "access_token": self.page_access_token,
            },
        )
        video_id = start_data.get("video_id")
        if not video_id:
            raise FacebookUploadError(
                f"Facebook reels:start ไม่คืนค่า video_id: {start_data}",
                raw=start_data,
            )
        upload_url = start_data.get("upload_url") or (
            f"{RUPLOAD_BASE_URL}/video-upload/{self.api_version}/{video_id}"
        )

        # ขั้นที่ 2: upload ไปยัง rupload.facebook.com
        LOGGER.info("FB Reels [2/3] upload binary -> %s", upload_url)
        headers = {
            "Authorization": f"OAuth {self.page_access_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Type": "application/octet-stream",
        }
        with path.open("rb") as fh:
            upload_data = self._request(
                "POST",
                upload_url,
                context="reels:upload",
                headers=headers,
                data=fh,
                retryable=False,
            )
        if upload_data.get("success") is False:
            raise FacebookUploadError(
                f"Facebook reels:upload ล้มเหลว: {upload_data}",
                raw=upload_data,
            )

        # ขั้นที่ 3: finish
        scheduled_ts = _to_unix_timestamp(scheduled_publish_time)
        finish_payload: dict[str, Any] = {
            "upload_phase": "finish",
            "video_id": video_id,
            "access_token": self.page_access_token,
            "video_state": "SCHEDULED" if scheduled_ts else video_state.upper(),
        }
        if caption:
            finish_payload["description"] = caption
        if title:
            finish_payload["title"] = title
        if scheduled_ts:
            finish_payload["scheduled_publish_time"] = str(scheduled_ts)

        LOGGER.info("FB Reels [3/3] finish video_id=%s state=%s", video_id, finish_payload["video_state"])
        finish_data = self._request(
            "POST",
            reels_url,
            context="reels:finish",
            data=finish_payload,
        )

        post_id = finish_data.get("post_id") or video_id
        return {
            "platform": "facebook",
            "mode": "reels",
            "video_id": str(video_id),
            "post_id": str(post_id),
            "url": f"https://www.facebook.com/reel/{video_id}",
            "video_state": finish_payload["video_state"],
            "response": finish_data,
        }

    def upload_video(
        self,
        video_path: str | Path,
        *,
        title: str = "",
        description: str = "",
        hashtags: list[str] | None = None,
        scheduled_publish_time: str | int | float | datetime | None = None,
        published: bool = True,
    ) -> dict[str, Any]:
        """อัปโหลด Facebook Video แบบครบ 3 ขั้นตอน: start -> transfer -> finish."""
        path = Path(video_path)
        if not path.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์วิดีโอ: {path}")

        file_size = path.stat().st_size
        caption = _format_caption(description, hashtags)
        videos_url = f"{GRAPH_VIDEO_BASE_URL}/{self.api_version}/{self.page_id}/videos"

        # ขั้นที่ 1: start
        LOGGER.info("FB Video [1/3] start session (%s, %d bytes)", path.name, file_size)
        start_data = self._request(
            "POST",
            videos_url,
            context="video:start",
            data={
                "upload_phase": "start",
                "file_size": str(file_size),
                "access_token": self.page_access_token,
            },
        )
        upload_session_id = start_data.get("upload_session_id")
        video_id = start_data.get("video_id")
        if not upload_session_id or not video_id:
            raise FacebookUploadError(
                f"Facebook video:start ขาด upload_session_id หรือ video_id: {start_data}",
                raw=start_data,
            )

        start_offset = int(start_data.get("start_offset", 0))
        end_offset = int(start_data.get("end_offset", file_size))

        # ขั้นที่ 2: transfer แบบแบ่ง chunk ตาม offset ที่ Meta กำหนด
        LOGGER.info("FB Video [2/3] transfer chunks (session=%s)", upload_session_id)
        with path.open("rb") as fh:
            while start_offset < end_offset:
                fh.seek(start_offset)
                chunk_size = end_offset - start_offset
                chunk = fh.read(chunk_size)
                if not chunk:
                    raise FacebookUploadError(
                        f"อ่านข้อมูลไฟล์ไม่ครบที่ offset {start_offset}/{file_size}"
                    )
                transfer_data = self._request(
                    "POST",
                    videos_url,
                    context=f"video:transfer@{start_offset}",
                    data={
                        "upload_phase": "transfer",
                        "upload_session_id": upload_session_id,
                        "start_offset": str(start_offset),
                        "access_token": self.page_access_token,
                    },
                    files={"video_file_chunk": (path.name, chunk, "application/octet-stream")},
                )
                next_start = int(transfer_data.get("start_offset", end_offset))
                next_end = int(transfer_data.get("end_offset", end_offset))
                if next_start == start_offset and next_end == end_offset:
                    break
                start_offset, end_offset = next_start, next_end

        # ขั้นที่ 3: finish
        scheduled_ts = _to_unix_timestamp(scheduled_publish_time)
        finish_payload: dict[str, Any] = {
            "upload_phase": "finish",
            "upload_session_id": upload_session_id,
            "access_token": self.page_access_token,
            "published": "false" if scheduled_ts else ("true" if published else "false"),
        }
        if title:
            finish_payload["title"] = title
        if caption:
            finish_payload["description"] = caption
        if scheduled_ts:
            finish_payload["scheduled_publish_time"] = str(scheduled_ts)

        LOGGER.info("FB Video [3/3] finish video_id=%s", video_id)
        finish_data = self._request(
            "POST",
            videos_url,
            context="video:finish",
            data=finish_payload,
        )

        return {
            "platform": "facebook",
            "mode": "video",
            "video_id": str(video_id),
            "post_id": str(finish_data.get("post_id") or video_id),
            "url": f"https://www.facebook.com/{self.page_id}/videos/{video_id}",
            "published": finish_payload["published"] == "true",
            "response": finish_data,
        }

    def upload(
        self,
        video_path: str | Path,
        *,
        mode: str = "reels",
        title: str = "",
        description: str = "",
        hashtags: list[str] | None = None,
        scheduled_publish_time: str | int | float | datetime | None = None,
    ) -> dict[str, Any]:
        """เลือกระหว่างโหมด reels หรือ video อัตโนมัติ."""
        normalized_mode = mode.strip().lower()
        if normalized_mode == "reels":
            return self.upload_reel(
                video_path,
                title=title,
                description=description,
                hashtags=hashtags,
                scheduled_publish_time=scheduled_publish_time,
            )
        if normalized_mode == "video":
            return self.upload_video(
                video_path,
                title=title,
                description=description,
                hashtags=hashtags,
                scheduled_publish_time=scheduled_publish_time,
            )
        raise ValueError(f"ไม่รองรับ Facebook mode: {mode} (ใช้ได้เฉพาะ reels หรือ video)")

"""Google Drive Queue Client รองรับทั้ง OAuth2 และ Service Account + Shared Drives."""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

from config import AppConfig, is_configured

LOGGER = logging.getLogger("autopost.gdrive")

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
FOLDER_MIME = "application/vnd.google-apps.folder"


class DriveClientError(RuntimeError):
    """ข้อผิดพลาดพื้นฐานของ Google Drive Client."""


class DriveAuthError(DriveClientError):
    """ไม่พบหรือไม่สามารถยืนยันตัวตน Google Drive ได้."""


@dataclass(slots=True)
class DriveFileInfo:
    """ข้อมูลไฟล์บน Google Drive."""

    file_id: str
    name: str
    mime_type: str = ""
    size: int = 0
    parents: list[str] = field(default_factory=list)
    created_time: str = ""
    modified_time: str = ""


@dataclass(slots=True)
class DriveQueueItem:
    """คู่ไฟล์ <name>.mp4 + <name>.json ในคิว Google Drive."""

    stem: str
    video: DriveFileInfo
    meta: DriveFileInfo

    @property
    def registry_key(self) -> str:
        """Key สำหรับกันโพสต์ซ้ำใน posted_registry.json."""
        return f"gdrive:{self.video.file_id}"


def _parse_service_account_json(raw_value: str) -> dict[str, Any]:
    """แปลง JSON string หรือ Base64-encoded JSON ของ Service Account เป็น dict."""
    text = raw_value.strip()
    if text.startswith("{"):
        return json.loads(text)
    try:
        decoded = base64.b64decode(text).decode("utf-8")
        if decoded.strip().startswith("{"):
            return json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DriveAuthError(f"GDRIVE_SERVICE_ACCOUNT_JSON รูปแบบไม่ถูกต้อง: {exc}") from exc
    raise DriveAuthError("GDRIVE_SERVICE_ACCOUNT_JSON ต้องเป็น JSON string หรือ Base64 JSON")


def build_drive_credentials(
    *,
    service_account_file: str = "",
    service_account_json: str = "",
    client_id: str = "",
    client_secret: str = "",
    refresh_token: str = "",
    scopes: list[str] | None = None,
) -> tuple[Any, str]:
    """สร้าง Google credentials จาก Service Account หรือ OAuth2.

    ลำดับความสำคัญ:
    1) GDRIVE_SERVICE_ACCOUNT_JSON
    2) GDRIVE_SERVICE_ACCOUNT_FILE
    3) OAuth2 (GDRIVE_REFRESH_TOKEN หรือ YOUTUBE_REFRESH_TOKEN ที่ใช้ร่วมกัน)
    """
    target_scopes = scopes or [DRIVE_SCOPE]

    if is_configured(service_account_json):
        info = _parse_service_account_json(service_account_json)
        creds = service_account.Credentials.from_service_account_info(info, scopes=target_scopes)
        return creds, "service_account_json"

    if is_configured(service_account_file):
        sa_path = Path(service_account_file)
        if not sa_path.is_file():
            raise DriveAuthError(f"ไม่พบไฟล์ Service Account: {sa_path}")
        creds = service_account.Credentials.from_service_account_file(
            str(sa_path),
            scopes=target_scopes,
        )
        return creds, "service_account_file"

    if all(is_configured(v) for v in (client_id, client_secret, refresh_token)):
        creds = Credentials(
            token=None,
            refresh_token=refresh_token.strip(),
            token_uri=GOOGLE_TOKEN_URI,
            client_id=client_id.strip(),
            client_secret=client_secret.strip(),
            scopes=target_scopes,
        )
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise DriveAuthError(
                f"ไม่สามารถ refresh Google Drive OAuth2 token ได้: {exc} "
                "(ตรวจสอบว่าได้ขอสิทธิ์ auth/drive ด้วย get_yt_token.py)"
            ) from exc
        return creds, "oauth2"

    raise DriveAuthError(
        "ยังไม่ได้ตั้งค่าการยืนยันตัวตน Google Drive กรุณาระบุ Service Account "
        "(GDRIVE_SERVICE_ACCOUNT_FILE / GDRIVE_SERVICE_ACCOUNT_JSON) หรือ OAuth2 "
        "(GDRIVE_REFRESH_TOKEN หรือ YOUTUBE_REFRESH_TOKEN ที่มีสิทธิ์ drive)"
    )


def pair_queue_files(files: list[DriveFileInfo]) -> list[DriveQueueItem]:
    """จับคู่ไฟล์ <name>.mp4 และ <name>.json โดยใช้ชื่อฐาน (stem) ไม่สนใจตัวพิมพ์เล็กใหญ่ของนามสกุล."""
    videos: dict[str, DriveFileInfo] = {}
    metas: dict[str, DriveFileInfo] = {}

    for item in files:
        if item.mime_type == FOLDER_MIME:
            continue
        p = Path(item.name)
        ext = p.suffix.lower()
        stem = p.stem
        if not stem:
            continue
        key = stem.lower()
        if ext == ".mp4":
            videos[key] = item
        elif ext == ".json":
            metas[key] = item

    paired: list[DriveQueueItem] = []
    for key in sorted(set(videos) & set(metas)):
        video = videos[key]
        meta = metas[key]
        paired.append(DriveQueueItem(stem=Path(video.name).stem, video=video, meta=meta))

    # เรียงตามเวลาที่สร้าง (เก่าไปใหม่) แล้วตามชื่อไฟล์เพื่อให้คิวคาดเดาได้
    paired.sort(key=lambda pair: (pair.video.created_time or "", pair.stem.lower()))
    return paired


class DriveQueueClient:
    """Client จัดการคิววิดีโอสั้นบน Google Drive."""

    def __init__(
        self,
        *,
        queue_folder_id: str = "",
        posted_folder_id: str = "",
        service: Any | None = None,
        auth_mode: str = "custom",
        chunk_size_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self.queue_folder_id = queue_folder_id.strip()
        self.posted_folder_id = posted_folder_id.strip()
        self._service = service
        self.auth_mode = auth_mode
        self.chunk_size_bytes = max(256 * 1024, chunk_size_bytes)

    @classmethod
    def from_config(cls, config: AppConfig, *, service: Any | None = None) -> DriveQueueClient:
        """สร้าง DriveQueueClient จาก AppConfig (รองรับใช้ OAuth2 ร่วมกับ YouTube)."""
        if service is not None:
            return cls(
                queue_folder_id=config.gdrive_queue_folder_id,
                posted_folder_id=config.gdrive_posted_folder_id,
                service=service,
                auth_mode="mock",
            )

        effective_client_id = config.gdrive_client_id or config.youtube_client_id
        effective_client_secret = config.gdrive_client_secret or config.youtube_client_secret
        effective_refresh_token = config.gdrive_refresh_token or config.youtube_refresh_token

        creds, auth_mode = build_drive_credentials(
            service_account_file=config.gdrive_service_account_file,
            service_account_json=config.gdrive_service_account_json,
            client_id=effective_client_id,
            client_secret=effective_client_secret,
            refresh_token=effective_refresh_token,
        )
        svc = build("drive", "v3", credentials=creds, cache_discovery=False)
        LOGGER.info("เชื่อมต่อ Google Drive สำเร็จ (auth_mode=%s)", auth_mode)
        return cls(
            queue_folder_id=config.gdrive_queue_folder_id,
            posted_folder_id=config.gdrive_posted_folder_id,
            service=svc,
            auth_mode=auth_mode,
        )

    @property
    def service(self) -> Any:
        if self._service is None:
            raise DriveAuthError("Drive service ยังไม่ได้เริ่มต้น")
        return self._service

    def list_files(self, folder_id: str | None = None, *, page_size: int = 100) -> list[DriveFileInfo]:
        """ดึงรายการไฟล์ทั้งหมดในโฟลเดอร์ (รองรับ pagination และ Shared Drives)."""
        target_folder = (folder_id or self.queue_folder_id).strip()
        if not is_configured(target_folder):
            raise DriveClientError("ยังไม่ได้ตั้งค่า GDRIVE_QUEUE_FOLDER_ID หรือยังเป็น placeholder")

        query = f"'{target_folder}' in parents and trashed = false"
        fields = "nextPageToken, files(id, name, mimeType, size, parents, createdTime, modifiedTime)"
        items: list[DriveFileInfo] = []
        page_token: str | None = None

        while True:
            resp = (
                self.service.files()
                .list(
                    q=query,
                    pageSize=page_size,
                    pageToken=page_token,
                    fields=fields,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            for raw in resp.get("files", []):
                items.append(
                    DriveFileInfo(
                        file_id=str(raw["id"]),
                        name=str(raw.get("name", "")),
                        mime_type=str(raw.get("mimeType", "")),
                        size=int(raw.get("size") or 0),
                        parents=list(raw.get("parents") or []),
                        created_time=str(raw.get("createdTime", "")),
                        modified_time=str(raw.get("modifiedTime", "")),
                    )
                )
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

        return items

    def list_queue_pairs(self, folder_id: str | None = None) -> list[DriveQueueItem]:
        """ค้นหาและจับคู่ไฟล์ <name>.mp4 + <name>.json ในโฟลเดอร์คิว."""
        all_files = self.list_files(folder_id=folder_id)
        pairs = pair_queue_files(all_files)
        LOGGER.info("พบไฟล์ในคิวทั้งหมด %d ไฟล์ — จับคู่ได้ %d รายการ", len(all_files), len(pairs))
        return pairs

    def download_file(self, file_id: str, dest_path: str | Path) -> Path:
        """ดาวน์โหลดไฟล์จาก Google Drive ลง dest_path."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        request = self.service.files().get_media(fileId=file_id, supportsAllDrives=True)

        with target.open("wb") as fh:
            downloader = MediaIoBaseDownload(fh, request, chunksize=self.chunk_size_bytes)
            done = False
            while not done:
                status, done = downloader.next_chunk()
                if status:
                    LOGGER.debug("Drive download %s: %.1f%%", target.name, status.progress() * 100)
        return target

    def download_json(self, file_id: str, *, dest_path: str | Path | None = None) -> dict[str, Any]:
        """ดาวน์โหลดไฟล์ .json เพื่อตรวจสอบ metadata ก่อนดาวน์โหลด .mp4."""
        if dest_path is not None:
            saved = self.download_file(file_id, dest_path)
            raw_text = saved.read_text(encoding="utf-8")
        else:
            request = self.service.files().get_media(fileId=file_id, supportsAllDrives=True)
            buffer = io.BytesIO()
            downloader = MediaIoBaseDownload(buffer, request, chunksize=self.chunk_size_bytes)
            done = False
            while not done:
                _, done = downloader.next_chunk()
            raw_text = buffer.getvalue().decode("utf-8")

        data = json.loads(raw_text)
        if not isinstance(data, dict):
            raise DriveClientError(f"ไฟล์ metadata JSON ({file_id}) ต้องเป็น JSON object")
        return data

    def move_file(
        self,
        file_id: str,
        dest_folder_id: str | None = None,
        *,
        current_parents: list[str] | None = None,
    ) -> dict[str, Any]:
        """ย้ายไฟล์ไปยังโฟลเดอร์ปลายทาง (รองรับ Shared Drives)."""
        target_folder = (dest_folder_id or self.posted_folder_id).strip()
        if not is_configured(target_folder):
            raise DriveClientError("ยังไม่ได้ตั้งค่า GDRIVE_POSTED_FOLDER_ID หรือยังเป็น placeholder")

        parents = list(current_parents) if current_parents is not None else None
        if parents is None:
            meta = (
                self.service.files()
                .get(fileId=file_id, fields="parents", supportsAllDrives=True)
                .execute()
            )
            parents = list(meta.get("parents") or [])

        remove_parents = ",".join(p for p in parents if p != target_folder)
        kwargs: dict[str, Any] = {
            "fileId": file_id,
            "addParents": target_folder,
            "fields": "id, parents",
            "supportsAllDrives": True,
        }
        if remove_parents:
            kwargs["removeParents"] = remove_parents

        return self.service.files().update(**kwargs).execute()

    def move_pair_to_posted(
        self,
        item: DriveQueueItem,
        posted_folder_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """ย้ายทั้ง <name>.mp4 และ <name>.json ไปยัง GDRIVE_POSTED_FOLDER_ID."""
        target = (posted_folder_id or self.posted_folder_id).strip()
        LOGGER.info("ย้ายคู่ไฟล์ '%s' ไปยังโฟลเดอร์ Posted (%s)", item.stem, target)
        video_res = self.move_file(item.video.file_id, target, current_parents=item.video.parents)
        meta_res = self.move_file(item.meta.file_id, target, current_parents=item.meta.parents)
        return {"video": video_res, "meta": meta_res}

    def upload_file(
        self,
        local_path: str | Path,
        folder_id: str | None = None,
        *,
        name: str | None = None,
        mime_type: str | None = None,
    ) -> DriveFileInfo:
        """อัปโหลดไฟล์หนึ่งไฟล์ขึ้นโฟลเดอร์ Google Drive (รองรับ Shared Drives)."""
        path = Path(local_path)
        if not path.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์สำหรับอัปโหลด: {path}")

        target_folder = (folder_id or self.queue_folder_id).strip()
        if not is_configured(target_folder):
            raise DriveClientError("ยังไม่ได้ตั้งค่า GDRIVE_QUEUE_FOLDER_ID หรือยังเป็น placeholder")

        file_name = name or path.name
        if not mime_type:
            ext = path.suffix.lower()
            mime_type = (
                "video/mp4"
                if ext == ".mp4"
                else "application/json"
                if ext == ".json"
                else "application/octet-stream"
            )

        body = {
            "name": file_name,
            "parents": [target_folder],
        }
        media = MediaFileUpload(str(path), mimetype=mime_type, resumable=True)
        resp = (
            self.service.files()
            .create(
                body=body,
                media_body=media,
                fields="id, name, mimeType, size, parents, createdTime, modifiedTime",
                supportsAllDrives=True,
            )
            .execute()
        )
        return DriveFileInfo(
            file_id=str(resp["id"]),
            name=str(resp.get("name", file_name)),
            mime_type=str(resp.get("mimeType", mime_type)),
            size=int(resp.get("size") or path.stat().st_size),
            parents=list(resp.get("parents") or [target_folder]),
            created_time=str(resp.get("createdTime", "")),
            modified_time=str(resp.get("modifiedTime", "")),
        )

    def upload_pair(
        self,
        video_path: str | Path,
        meta_path: str | Path,
        folder_id: str | None = None,
    ) -> dict[str, DriveFileInfo]:
        """อัปโหลดคู่ไฟล์ <name>.mp4 + <name>.json ขึ้น GDRIVE_QUEUE_FOLDER_ID."""
        video = Path(video_path)
        meta = Path(meta_path)
        if not video.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์วิดีโอ: {video}")
        if not meta.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์ metadata: {meta}")

        target_folder = (folder_id or self.queue_folder_id).strip()
        if not is_configured(target_folder):
            raise DriveClientError("ยังไม่ได้ตั้งค่า GDRIVE_QUEUE_FOLDER_ID หรือยังเป็น placeholder")

        # อัปโหลด .mp4 ก่อน แล้วค่อยอัปโหลด .json เพื่อให้ worker เห็นคู่ไฟล์เมื่อวิดีโอพร้อมแล้วเท่านั้น
        LOGGER.info("กำลังอัปโหลด %s -> Drive folder %s", video.name, target_folder)
        video_info = self.upload_file(video, target_folder, mime_type="video/mp4")
        LOGGER.info("กำลังอัปโหลด %s -> Drive folder %s", meta.name, target_folder)
        meta_info = self.upload_file(meta, target_folder, mime_type="application/json")
        return {"video": video_info, "meta": meta_info}

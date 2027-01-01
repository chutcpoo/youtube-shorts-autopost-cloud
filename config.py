"""ระบบตั้งค่า, Logging (UTF-8), ประวัติโพสต์ (JSONL), และ Registry กันโพสต์ซ้ำ."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

_PLACEHOLDER_PATTERNS = (
    re.compile(r"^your_.+", re.IGNORECASE),
    re.compile(r"^<.+>$"),
    re.compile(r"^replace[_-]?me", re.IGNORECASE),
    re.compile(r"^changeme", re.IGNORECASE),
    re.compile(r"^todo(?:$|[_:\-\s])", re.IGNORECASE),
    re.compile(r"^example[_-]", re.IGNORECASE),
    re.compile(r"^xxx+$", re.IGNORECASE),
)

_ENV_LOADED = False


def load_env(env_path: str | Path | None = None, *, override: bool = False) -> Path | None:
    """โหลดตัวแปรสภาพแวดล้อมจากไฟล์ .env ถ้ามีอยู่."""
    global _ENV_LOADED
    candidate = Path(env_path) if env_path else BASE_DIR / ".env"
    if candidate.exists():
        load_dotenv(dotenv_path=candidate, override=override)
        _ENV_LOADED = True
        return candidate
    if not _ENV_LOADED:
        load_dotenv(override=override)
        _ENV_LOADED = True
    return None


def is_placeholder(value: str | None) -> bool:
    """คืนค่า True หากค่าเป็นค่าว่าง, whitespace, หรือ placeholder เช่น your_... / <...>."""
    if value is None:
        return True
    cleaned = str(value).strip()
    if not cleaned:
        return True
    return any(pattern.match(cleaned) for pattern in _PLACEHOLDER_PATTERNS)


def is_configured(value: str | None) -> bool:
    """คืนค่า True หากตัวแปรมีค่าใช้งานได้จริง (ไม่ว่างและไม่ใช่ placeholder)."""
    return not is_placeholder(value)


def get_clean_env(name: str, default: str = "") -> str:
    """อ่านค่า env; หากเป็นค่าว่างหรือ placeholder ให้คืนค่า default."""
    raw = os.getenv(name)
    if is_placeholder(raw):
        return default
    return str(raw).strip()


def get_bool_env(name: str, default: bool = False) -> bool:
    """แปลงค่า env เป็น boolean."""
    raw = os.getenv(name)
    if is_placeholder(raw):
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


def get_int_env(name: str, default: int) -> int:
    """แปลงค่า env เป็น int พร้อม fallback เมื่อรูปแบบไม่ถูกต้อง."""
    raw = get_clean_env(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def get_float_env(name: str, default: float) -> float:
    """แปลงค่า env เป็น float พร้อม fallback เมื่อรูปแบบไม่ถูกต้อง."""
    raw = get_clean_env(name, "")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def resolve_path(raw_path: str | Path, base_dir: Path = BASE_DIR) -> Path:
    """แปลง path สัมพัทธ์ให้เป็น absolute path โดยอิงจาก repo root."""
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def get_timezone(tz_name: str = "Asia/Bangkok") -> ZoneInfo | timezone:
    """คืน ZoneInfo หรือ UTC หากไม่พบชื่อ timezone."""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone.utc


@dataclass(slots=True)
class AppConfig:
    """โครงสร้างรวมค่าตั้งทั้งหมดของระบบ."""

    # General
    source_mode: str = "gdrive"
    dry_run: bool = False
    timezone_name: str = "Asia/Bangkok"
    log_level: str = "INFO"
    max_posts_per_run: int = 1
    default_platforms: str = "both"
    fb_default_mode: str = "reels"

    # Paths
    local_queue_dir: Path = field(default_factory=lambda: BASE_DIR / "queue")
    tmp_dir: Path = field(default_factory=lambda: BASE_DIR / "tmp")
    log_dir: Path = field(default_factory=lambda: BASE_DIR / "logs")
    state_dir: Path = field(default_factory=lambda: BASE_DIR / "state")
    post_history_file: Path = field(default_factory=lambda: BASE_DIR / "logs" / "post_history.jsonl")
    posted_registry_file: Path = field(default_factory=lambda: BASE_DIR / "state" / "posted_registry.json")
    output_dir: Path = field(default_factory=lambda: BASE_DIR / "output")

    # Facebook Pages API
    fb_page_id: str = ""
    fb_page_access_token: str = ""
    fb_graph_api_version: str = "v22.0"
    fb_request_timeout: int = 120

    # YouTube Data API v3
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    youtube_category_id: str = "22"
    youtube_default_privacy: str = "public"
    youtube_made_for_kids: bool = False
    youtube_auto_shorts_tag: bool = True
    youtube_chunk_size_mb: int = 8

    # Google Drive Queue
    gdrive_queue_folder_id: str = ""
    gdrive_posted_folder_id: str = ""
    gdrive_client_id: str = ""
    gdrive_client_secret: str = ""
    gdrive_refresh_token: str = ""
    gdrive_service_account_file: str = ""
    gdrive_service_account_json: str = ""

    # Video Builder / TTS
    tts_voice: str = "th-TH-NiwatNeural"
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    tts_volume: str = "+0%"
    target_duration_sec: float = 30.0
    video_width: int = 1080
    video_height: int = 1920
    video_fps: int = 30
    thai_font_path: str = ""

    def ensure_directories(self) -> None:
        """สร้างโฟลเดอร์ runtime ที่จำเป็นอัตโนมัติ."""
        for directory in (
            self.tmp_dir,
            self.log_dir,
            self.state_dir,
            self.post_history_file.parent,
            self.posted_registry_file.parent,
            self.output_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    @property
    def tz(self) -> ZoneInfo | timezone:
        return get_timezone(self.timezone_name)

    def missing_facebook_vars(self) -> list[str]:
        missing: list[str] = []
        if not is_configured(self.fb_page_id):
            missing.append("FB_PAGE_ID")
        if not is_configured(self.fb_page_access_token):
            missing.append("FB_PAGE_ACCESS_TOKEN")
        return missing

    def missing_youtube_vars(self) -> list[str]:
        missing: list[str] = []
        if not is_configured(self.youtube_client_id):
            missing.append("YOUTUBE_CLIENT_ID")
        if not is_configured(self.youtube_client_secret):
            missing.append("YOUTUBE_CLIENT_SECRET")
        if not is_configured(self.youtube_refresh_token):
            missing.append("YOUTUBE_REFRESH_TOKEN")
        return missing

    def missing_gdrive_vars(self, *, require_posted_folder: bool = True) -> list[str]:
        missing: list[str] = []
        if not is_configured(self.gdrive_queue_folder_id):
            missing.append("GDRIVE_QUEUE_FOLDER_ID")
        if require_posted_folder and not is_configured(self.gdrive_posted_folder_id):
            missing.append("GDRIVE_POSTED_FOLDER_ID")

        has_sa = is_configured(self.gdrive_service_account_json) or is_configured(
            self.gdrive_service_account_file
        )
        effective_client_id = self.gdrive_client_id or self.youtube_client_id
        effective_client_secret = self.gdrive_client_secret or self.youtube_client_secret
        effective_refresh_token = self.gdrive_refresh_token or self.youtube_refresh_token
        has_oauth = all(
            is_configured(v)
            for v in (effective_client_id, effective_client_secret, effective_refresh_token)
        )
        if not (has_sa or has_oauth):
            missing.append(
                "GDRIVE_SERVICE_ACCOUNT_FILE / GDRIVE_SERVICE_ACCOUNT_JSON หรือ "
                "GDRIVE_REFRESH_TOKEN (หรือ YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN)"
            )
        return missing

    def validate_for_platforms(
        self,
        platforms: list[str],
        *,
        source_mode: str | None = None,
        require_posted_folder: bool = True,
    ) -> list[str]:
        """ตรวจสอบตัวแปรที่จำเป็นและคืนรายการตัวแปรที่ยังขาด/เป็น placeholder."""
        missing: list[str] = []
        mode = (source_mode or self.source_mode).strip().lower()
        if mode == "gdrive":
            missing.extend(self.missing_gdrive_vars(require_posted_folder=require_posted_folder))
        normalized = {p.strip().lower() for p in platforms}
        if "facebook" in normalized or "fb" in normalized or "both" in normalized:
            missing.extend(self.missing_facebook_vars())
        if "youtube" in normalized or "yt" in normalized or "both" in normalized:
            missing.extend(self.missing_youtube_vars())
        # Preserve order without duplicates
        return list(dict.fromkeys(missing))


def load_config(env_path: str | Path | None = None, *, override: bool = False) -> AppConfig:
    """โหลดค่าทั้งหมดจาก .env และ environment variables แล้วคืน AppConfig."""
    load_env(env_path=env_path, override=override)

    source_mode = get_clean_env("SOURCE_MODE", "gdrive").lower()
    if source_mode not in {"local", "gdrive"}:
        source_mode = "gdrive"

    fb_default_mode = get_clean_env("FB_DEFAULT_MODE", "reels").lower()
    if fb_default_mode not in {"reels", "video"}:
        fb_default_mode = "reels"

    default_platforms = get_clean_env("DEFAULT_PLATFORMS", "both").lower()
    if default_platforms not in {"both", "youtube", "facebook", "all"}:
        default_platforms = "both"

    youtube_privacy = get_clean_env("YOUTUBE_DEFAULT_PRIVACY", "public").lower()
    if youtube_privacy not in {"public", "unlisted", "private"}:
        youtube_privacy = "public"

    cfg = AppConfig(
        source_mode=source_mode,
        dry_run=get_bool_env("DRY_RUN", False),
        timezone_name=get_clean_env("TIMEZONE", "Asia/Bangkok"),
        log_level=get_clean_env("LOG_LEVEL", "INFO").upper(),
        max_posts_per_run=max(1, get_int_env("MAX_POSTS_PER_RUN", 1)),
        default_platforms=default_platforms,
        fb_default_mode=fb_default_mode,
        local_queue_dir=resolve_path(get_clean_env("LOCAL_QUEUE_DIR", "queue")),
        tmp_dir=resolve_path(get_clean_env("TMP_DIR", "tmp")),
        log_dir=resolve_path(get_clean_env("LOG_DIR", "logs")),
        state_dir=resolve_path(get_clean_env("STATE_DIR", "state")),
        post_history_file=resolve_path(get_clean_env("POST_HISTORY_FILE", "logs/post_history.jsonl")),
        posted_registry_file=resolve_path(
            get_clean_env("POSTED_REGISTRY_FILE", "state/posted_registry.json")
        ),
        output_dir=resolve_path(get_clean_env("OUTPUT_DIR", "output")),
        fb_page_id=get_clean_env("FB_PAGE_ID", ""),
        fb_page_access_token=get_clean_env("FB_PAGE_ACCESS_TOKEN", ""),
        fb_graph_api_version=get_clean_env("FB_GRAPH_API_VERSION", "v22.0"),
        fb_request_timeout=max(15, get_int_env("FB_REQUEST_TIMEOUT", 120)),
        youtube_client_id=get_clean_env("YOUTUBE_CLIENT_ID", ""),
        youtube_client_secret=get_clean_env("YOUTUBE_CLIENT_SECRET", ""),
        youtube_refresh_token=get_clean_env("YOUTUBE_REFRESH_TOKEN", ""),
        youtube_category_id=get_clean_env("YOUTUBE_CATEGORY_ID", "22"),
        youtube_default_privacy=youtube_privacy,
        youtube_made_for_kids=get_bool_env("YOUTUBE_MADE_FOR_KIDS", False),
        youtube_auto_shorts_tag=get_bool_env("YOUTUBE_AUTO_SHORTS_TAG", True),
        youtube_chunk_size_mb=max(1, get_int_env("YOUTUBE_CHUNK_SIZE_MB", 8)),
        gdrive_queue_folder_id=get_clean_env("GDRIVE_QUEUE_FOLDER_ID", ""),
        gdrive_posted_folder_id=get_clean_env("GDRIVE_POSTED_FOLDER_ID", ""),
        gdrive_client_id=get_clean_env("GDRIVE_CLIENT_ID", ""),
        gdrive_client_secret=get_clean_env("GDRIVE_CLIENT_SECRET", ""),
        gdrive_refresh_token=get_clean_env("GDRIVE_REFRESH_TOKEN", ""),
        gdrive_service_account_file=get_clean_env("GDRIVE_SERVICE_ACCOUNT_FILE", ""),
        gdrive_service_account_json=get_clean_env("GDRIVE_SERVICE_ACCOUNT_JSON", ""),
        tts_voice=get_clean_env("TTS_VOICE", "th-TH-NiwatNeural"),
        tts_rate=get_clean_env("TTS_RATE", "+0%"),
        tts_pitch=get_clean_env("TTS_PITCH", "+0Hz"),
        tts_volume=get_clean_env("TTS_VOLUME", "+0%"),
        target_duration_sec=max(5.0, get_float_env("TARGET_DURATION_SEC", 30.0)),
        video_width=max(360, get_int_env("VIDEO_WIDTH", 1080)),
        video_height=max(640, get_int_env("VIDEO_HEIGHT", 1920)),
        video_fps=max(15, min(60, get_int_env("VIDEO_FPS", 30))),
        thai_font_path=get_clean_env("THAI_FONT_PATH", ""),
    )
    cfg.ensure_directories()
    return cfg


def setup_logging(
    log_level: str = "INFO",
    log_file: str | Path | None = None,
    *,
    logger_name: str = "autopost",
) -> logging.Logger:
    """ตั้งค่า Logging แบบ UTF-8 ทั้ง console และไฟล์ log."""
    # ปรับ stdout/stderr ให้รองรับ UTF-8 เสมอ (สำคัญมากบน Windows / CI)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    logger = logging.getLogger(logger_name)
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # ล้าง handler เดิมเพื่อป้องกันข้อความซ้ำเมื่อเรียกซ้ำ
    if logger.handlers:
        logger.handlers.clear()

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(numeric_level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


def append_post_history(
    record: dict[str, Any],
    history_file: str | Path | None = None,
) -> Path:
    """บันทึกประวัติการโพสต์ลงไฟล์ JSONL แบบ UTF-8 (append-only)."""
    target = Path(history_file) if history_file else BASE_DIR / "logs" / "post_history.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **record,
    }
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return target


class PostedRegistry:
    """ตัวจัดการไฟล์ state/posted_registry.json เพื่อกันโพสต์ซ้ำ."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else BASE_DIR / "state" / "posted_registry.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            content = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if isinstance(content, dict):
            return content
        return {}

    def save(self) -> None:
        """บันทึก registry แบบ atomic เพื่อลดโอกาสไฟล์เสียหาย."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)

    def is_posted(self, key: str, platform: str | None = None) -> bool:
        """ตรวจว่า key นี้ถูกโพสต์ครบแล้วหรือโพสต์บนแพลตฟอร์มที่ระบุแล้วหรือไม่."""
        entry = self._data.get(key)
        if not entry:
            return False
        if platform is None:
            return bool(entry.get("completed", False))
        platforms = entry.get("platforms", {})
        info = platforms.get(platform.lower())
        return bool(info and info.get("status") == "success")

    def get(self, key: str) -> dict[str, Any] | None:
        return self._data.get(key)

    def mark_platform(
        self,
        key: str,
        platform: str,
        status: str,
        *,
        result_id: str | None = None,
        url: str | None = None,
        error: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """บันทึกผลลัพธ์ของแพลตฟอร์มหนึ่งสำหรับ key ที่กำหนด."""
        now = datetime.now(timezone.utc).isoformat()
        entry = self._data.setdefault(
            key,
            {
                "key": key,
                "first_seen_at": now,
                "platforms": {},
                "completed": False,
            },
        )
        platform_record: dict[str, Any] = {
            "status": status,
            "updated_at": now,
        }
        if result_id:
            platform_record["id"] = result_id
        if url:
            platform_record["url"] = url
        if error:
            platform_record["error"] = error
        entry.setdefault("platforms", {})[platform.lower()] = platform_record
        entry["updated_at"] = now
        if extra:
            entry.update(extra)
        self.save()
        return entry

    def mark_completed(
        self,
        key: str,
        *,
        required_platforms: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """ทำเครื่องหมายว่าโพสต์ครบทุกแพลตฟอร์มแล้ว."""
        now = datetime.now(timezone.utc).isoformat()
        entry = self._data.setdefault(
            key,
            {
                "key": key,
                "first_seen_at": now,
                "platforms": {},
            },
        )
        if required_platforms:
            all_ok = all(self.is_posted(key, p) for p in required_platforms)
            entry["completed"] = all_ok
        else:
            entry["completed"] = True
        if entry["completed"]:
            entry["completed_at"] = now
        entry["updated_at"] = now
        if extra:
            entry.update(extra)
        self.save()
        return entry

    def pending_platforms(self, key: str, target_platforms: list[str]) -> list[str]:
        """คืนรายชื่อแพลตฟอร์มที่ยังไม่เคยโพสต์สำเร็จสำหรับ key นี้."""
        return [p for p in target_platforms if not self.is_posted(key, p)]

    def keys(self) -> list[str]:
        return list(self._data.keys())

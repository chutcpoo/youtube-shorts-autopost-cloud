"""ตัวควบคุมคิวหลัก (Autopost Queue Controller) สำหรับ YouTube Shorts และ Facebook Reels/Video."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import (
    AppConfig,
    PostedRegistry,
    append_post_history,
    get_timezone,
    load_config,
    setup_logging,
)
from drive_client import DriveQueueClient, DriveQueueItem
from facebook_uploader import FacebookUploader
from youtube_uploader import YouTubeUploader

LOGGER = logging.getLogger("autopost.main")


def parse_platforms(raw: str | list[str] | None, default: str = "both") -> list[str]:
    """แปลงค่าแพลตฟอร์ม เช่น 'both', 'youtube,facebook', ['yt'] เป็นรายการมาตรฐาน."""
    if raw is None or raw == "":
        text = default
    elif isinstance(raw, list):
        text = ",".join(str(x) for x in raw)
    else:
        text = str(raw)

    tokens = [t.strip().lower() for t in text.replace(";", ",").split(",") if t.strip()]
    if not tokens:
        tokens = [default.lower()]

    resolved: list[str] = []
    for tok in tokens:
        if tok in {"both", "all"}:
            for p in ("youtube", "facebook"):
                if p not in resolved:
                    resolved.append(p)
        elif tok in {"yt", "youtube"}:
            if "youtube" not in resolved:
                resolved.append("youtube")
        elif tok in {"fb", "facebook"}:
            if "facebook" not in resolved:
                resolved.append("facebook")
        else:
            raise ValueError(f"ไม่รองรับแพลตฟอร์ม '{tok}' (ใช้ได้: youtube, facebook, both)")
    return resolved


def parse_schedule_time(raw_value: Any, *, default_tz_name: str = "Asia/Bangkok") -> datetime | None:
    """แปลงค่า schedule_time (ISO-8601 หรือ YYYY-MM-DD HH:MM) เป็น timezone-aware UTC datetime."""
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text.replace(" ", "T", 1) if " " in text and "T" not in text else text
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_timezone(default_tz_name))
    return dt.astimezone(timezone.utc)


def is_due(
    schedule_dt: datetime | None,
    *,
    now: datetime | None = None,
    ignore_schedule: bool = False,
    use_platform_schedule: bool = False,
) -> bool:
    """ตรวจว่าถึงเวลาโพสต์แล้วหรือควรส่งให้แพลตฟอร์มตั้งเวลาแทน."""
    if schedule_dt is None or ignore_schedule or use_platform_schedule:
        return True
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return schedule_dt <= current


def compute_local_registry_key(video_path: Path, stem: str | None = None) -> str:
    """สร้าง key กันโพสต์ซ้ำสำหรับไฟล์ในเครื่อง (local:<stem>:<sha256_prefix>)."""
    hasher = hashlib.sha256()
    with video_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()[:16]
    return f"local:{stem or video_path.stem}:{digest}"


def _cleanup_files(paths: list[Path]) -> None:
    """ลบไฟล์ชั่วคราวทั้งหมดโดยไม่ให้ exception ขัดจังหวะการทำงาน."""
    for path in paths:
        try:
            if path.exists():
                path.unlink()
                LOGGER.debug("ลบไฟล์ชั่วคราวแล้ว: %s", path)
        except OSError as exc:
            LOGGER.warning("ไม่สามารถลบไฟล์ชั่วคราว %s: %s", path, exc)


def _upload_to_platforms(
    video_path: Path,
    meta: dict[str, Any],
    pending_platforms: list[str],
    *,
    config: AppConfig,
    registry: PostedRegistry,
    registry_key: str,
    fb_mode_override: str | None,
    schedule_dt: datetime | None,
    use_platform_schedule: bool,
    youtube_uploader: YouTubeUploader | None = None,
    facebook_uploader: FacebookUploader | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """อัปโหลดวิดีโอไปยังแพลตฟอร์มที่ยังค้างอยู่และบันทึกผลทีละแพลตฟอร์ม."""
    results: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}

    title = str(meta.get("title") or video_path.stem).strip()
    description = str(meta.get("description") or "").strip()
    tags = list(meta.get("tags") or [])
    hashtags = list(meta.get("hashtags") or [])
    category_id = str(meta.get("category_id") or config.youtube_category_id)
    privacy_status = str(meta.get("privacy_status") or config.youtube_default_privacy)
    made_for_kids = bool(meta.get("made_for_kids", config.youtube_made_for_kids))
    fb_mode = str(fb_mode_override or meta.get("fb_mode") or config.fb_default_mode).lower()

    now_utc = datetime.now(timezone.utc)
    platform_schedule_dt = (
        schedule_dt if (use_platform_schedule and schedule_dt and schedule_dt > now_utc) else None
    )

    for platform in pending_platforms:
        try:
            if platform == "youtube":
                yt = youtube_uploader or YouTubeUploader(
                    client_id=config.youtube_client_id,
                    client_secret=config.youtube_client_secret,
                    refresh_token=config.youtube_refresh_token,
                    chunk_size_mb=config.youtube_chunk_size_mb,
                    auto_shorts_tag=config.youtube_auto_shorts_tag,
                    default_category_id=config.youtube_category_id,
                    default_privacy=config.youtube_default_privacy,
                    default_made_for_kids=config.youtube_made_for_kids,
                )
                res = yt.upload_short(
                    video_path,
                    title=title,
                    description=description,
                    tags=tags,
                    hashtags=hashtags,
                    category_id=category_id,
                    privacy_status=privacy_status,
                    made_for_kids=made_for_kids,
                    publish_at=platform_schedule_dt,
                )
            elif platform == "facebook":
                fb = facebook_uploader or FacebookUploader(
                    page_id=config.fb_page_id,
                    page_access_token=config.fb_page_access_token,
                    api_version=config.fb_graph_api_version,
                    timeout=config.fb_request_timeout,
                )
                res = fb.upload(
                    video_path,
                    mode=fb_mode,
                    title=title,
                    description=description,
                    hashtags=hashtags,
                    scheduled_publish_time=platform_schedule_dt,
                )
            else:
                raise ValueError(f"ไม่รู้จักแพลตฟอร์ม: {platform}")

            results[platform] = res
            registry.mark_platform(
                registry_key,
                platform,
                "success",
                result_id=str(res.get("video_id") or res.get("post_id") or ""),
                url=res.get("url"),
                extra={"title": title},
            )
            LOGGER.info("อัปโหลด %s สำเร็จ: %s", platform, res.get("url") or res.get("video_id"))
        except Exception as exc:
            err_msg = str(exc)
            errors[platform] = err_msg
            registry.mark_platform(
                registry_key,
                platform,
                "failed",
                error=err_msg,
                extra={"title": title},
            )
            LOGGER.error("อัปโหลด %s ล้มเหลว: %s", platform, err_msg)

    return results, errors


def _discover_local_pairs(queue_dir: Path) -> list[tuple[Path, Path]]:
    """ค้นหาคู่ไฟล์ <name>.mp4 + <name>.json ในโฟลเดอร์เครื่อง."""
    if not queue_dir.is_dir():
        return []
    videos = {p.stem.lower(): p for p in queue_dir.iterdir() if p.is_file() and p.suffix.lower() == ".mp4"}
    metas = {p.stem.lower(): p for p in queue_dir.iterdir() if p.is_file() and p.suffix.lower() == ".json"}
    pairs: list[tuple[Path, Path]] = []
    for key in sorted(set(videos) & set(metas)):
        pairs.append((videos[key], metas[key]))
    return pairs


def process_local_item(
    video_path: Path,
    meta_path: Path,
    *,
    config: AppConfig,
    registry: PostedRegistry,
    platforms_override: str | None = None,
    fb_mode_override: str | None = None,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    use_platform_schedule: bool = False,
    youtube_uploader: YouTubeUploader | None = None,
    facebook_uploader: FacebookUploader | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """ประมวลผลโพสต์ 1 รายการจากไฟล์ในเครื่อง."""
    if not video_path.is_file():
        raise FileNotFoundError(f"ไม่พบไฟล์วิดีโอ: {video_path}")
    if not meta_path.is_file():
        raise FileNotFoundError(f"ไม่พบไฟล์ metadata JSON: {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        raise ValueError(f"ไฟล์ metadata ต้องเป็น JSON object: {meta_path}")

    registry_key = compute_local_registry_key(video_path, stem=video_path.stem)
    target_platforms = parse_platforms(platforms_override or meta.get("platforms"), config.default_platforms)

    pending = registry.pending_platforms(registry_key, target_platforms)
    if not pending:
        LOGGER.info("ข้าม '%s' (key=%s) เนื่องจากโพสต์ครบแล้ว", video_path.stem, registry_key)
        return {"status": "skipped_duplicate", "key": registry_key, "stem": video_path.stem}

    schedule_dt = parse_schedule_time(meta.get("schedule_time"), default_tz_name=config.timezone_name)
    if not is_due(
        schedule_dt,
        now=now,
        ignore_schedule=ignore_schedule,
        use_platform_schedule=use_platform_schedule,
    ):
        LOGGER.info(
            "ข้าม '%s' ยังไม่ถึงเวลา schedule_time=%s",
            video_path.stem,
            schedule_dt.isoformat() if schedule_dt else "",
        )
        return {
            "status": "skipped_not_due",
            "key": registry_key,
            "stem": video_path.stem,
            "schedule_time": schedule_dt.isoformat() if schedule_dt else None,
        }

    if dry_run:
        LOGGER.info(
            "[DRY-RUN] จะโพสต์ '%s' (key=%s) ไปยัง %s",
            video_path.stem,
            registry_key,
            ", ".join(pending),
        )
        record = {
            "source_mode": "local",
            "status": "dry_run",
            "key": registry_key,
            "stem": video_path.stem,
            "title": meta.get("title", ""),
            "platforms": pending,
        }
        append_post_history(record, config.post_history_file)
        return record

    results, errors = _upload_to_platforms(
        video_path,
        meta,
        pending,
        config=config,
        registry=registry,
        registry_key=registry_key,
        fb_mode_override=fb_mode_override,
        schedule_dt=schedule_dt,
        use_platform_schedule=use_platform_schedule,
        youtube_uploader=youtube_uploader,
        facebook_uploader=facebook_uploader,
    )

    all_ok = not errors and all(registry.is_posted(registry_key, p) for p in target_platforms)
    if all_ok:
        registry.mark_completed(registry_key, required_platforms=target_platforms)

    status = "success" if all_ok else ("partial_failed" if results else "failed")
    record = {
        "source_mode": "local",
        "status": status,
        "key": registry_key,
        "stem": video_path.stem,
        "title": meta.get("title", ""),
        "platforms": target_platforms,
        "results": {k: {"video_id": v.get("video_id"), "url": v.get("url")} for k, v in results.items()},
        "errors": errors,
    }
    append_post_history(record, config.post_history_file)
    return record


def process_gdrive_item(
    item: DriveQueueItem,
    drive_client: DriveQueueClient,
    *,
    config: AppConfig,
    registry: PostedRegistry,
    platforms_override: str | None = None,
    fb_mode_override: str | None = None,
    dry_run: bool = False,
    ignore_schedule: bool = False,
    use_platform_schedule: bool = False,
    no_move: bool = False,
    youtube_uploader: YouTubeUploader | None = None,
    facebook_uploader: FacebookUploader | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """ประมวลผลโพสต์ 1 รายการจาก Google Drive.

    กฎสำคัญ:
    1) ดาวน์โหลดเฉพาะ .json มาตรวจก่อน หาก --dry-run หรือยังไม่ถึงเวลา schedule_time จะไม่ดาวน์โหลด .mp4
    2) ใช้ key 'gdrive:<file_id>' กันโพสต์ซ้ำ
    3) ย้ายทั้ง .mp4 และ .json ไป GDRIVE_POSTED_FOLDER_ID เฉพาะเมื่อโพสต์สำเร็จครบทุกแพลตฟอร์ม
    4) ลบไฟล์ชั่วคราวใน tmp/ เสมอใน finally
    """
    registry_key = item.registry_key
    temp_files: list[Path] = []
    config.tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_meta_path = config.tmp_dir / f"{item.video.file_id}_{item.meta.name}"
    tmp_video_path = config.tmp_dir / f"{item.video.file_id}_{item.video.name}"

    try:
        # ถ้าโพสต์ครบแล้วตาม registry key ไม่ต้องดาวน์โหลดอะไรเลย
        if platforms_override is None and registry.is_posted(registry_key):
            LOGGER.info("ข้าม '%s' (key=%s) เนื่องจากโพสต์ครบแล้ว", item.stem, registry_key)
            return {"status": "skipped_duplicate", "key": registry_key, "stem": item.stem}

        # ขั้นที่ 1: ดาวน์โหลดเฉพาะ .json มาตรวจสอบก่อนเสมอ
        LOGGER.info("ดาวน์โหลด metadata JSON ก่อน: %s (%s)", item.meta.name, item.meta.file_id)
        temp_files.append(tmp_meta_path)
        meta = drive_client.download_json(item.meta.file_id, dest_path=tmp_meta_path)

        target_platforms = parse_platforms(
            platforms_override or meta.get("platforms"),
            config.default_platforms,
        )
        pending = registry.pending_platforms(registry_key, target_platforms)
        if not pending:
            LOGGER.info("ข้าม '%s' (key=%s) เนื่องจากโพสต์ครบทุกแพลตฟอร์มแล้ว", item.stem, registry_key)
            return {"status": "skipped_duplicate", "key": registry_key, "stem": item.stem}

        schedule_dt = parse_schedule_time(meta.get("schedule_time"), default_tz_name=config.timezone_name)
        if not is_due(
            schedule_dt,
            now=now,
            ignore_schedule=ignore_schedule,
            use_platform_schedule=use_platform_schedule,
        ):
            LOGGER.info(
                "ยังไม่ถึงเวลา '%s' (schedule_time=%s) — ไม่ดาวน์โหลด .mp4",
                item.stem,
                schedule_dt.isoformat() if schedule_dt else "",
            )
            return {
                "status": "skipped_not_due",
                "key": registry_key,
                "stem": item.stem,
                "schedule_time": schedule_dt.isoformat() if schedule_dt else None,
                "downloaded_video": False,
            }

        if dry_run:
            LOGGER.info(
                "[DRY-RUN] '%s' (key=%s) พร้อมโพสต์ไปยัง %s — ไม่ดาวน์โหลด .mp4 และไม่ย้ายไฟล์",
                item.stem,
                registry_key,
                ", ".join(pending),
            )
            record = {
                "source_mode": "gdrive",
                "status": "dry_run",
                "key": registry_key,
                "stem": item.stem,
                "title": meta.get("title", ""),
                "platforms": pending,
                "downloaded_video": False,
                "moved": False,
            }
            append_post_history(record, config.post_history_file)
            return record

        # ขั้นที่ 2: ถึงเวลาแล้วและไม่ใช่ dry-run -> ดาวน์โหลด .mp4
        LOGGER.info("ดาวน์โหลดวิดีโอ: %s (%s)", item.video.name, item.video.file_id)
        temp_files.append(tmp_video_path)
        drive_client.download_file(item.video.file_id, tmp_video_path)

        # ขั้นที่ 3: อัปโหลดไปยังแพลตฟอร์มที่ยังค้างอยู่
        results, errors = _upload_to_platforms(
            tmp_video_path,
            meta,
            pending,
            config=config,
            registry=registry,
            registry_key=registry_key,
            fb_mode_override=fb_mode_override,
            schedule_dt=schedule_dt,
            use_platform_schedule=use_platform_schedule,
            youtube_uploader=youtube_uploader,
            facebook_uploader=facebook_uploader,
        )

        all_ok = not errors and all(registry.is_posted(registry_key, p) for p in target_platforms)
        moved = False
        if all_ok:
            registry.mark_completed(
                registry_key,
                required_platforms=target_platforms,
                extra={"stem": item.stem, "video_file_id": item.video.file_id, "meta_file_id": item.meta.file_id},
            )
            if not no_move:
                drive_client.move_pair_to_posted(item, config.gdrive_posted_folder_id)
                moved = True
            else:
                LOGGER.info("ระบุ --no-move: คงไฟล์ '%s' ไว้ในโฟลเดอร์คิวเดิม", item.stem)
        else:
            LOGGER.warning(
                "ยังไม่ย้ายไฟล์ '%s' เนื่องจากยังโพสต์ไม่ครบทุกแพลตฟอร์ม (errors=%s)",
                item.stem,
                list(errors.keys()),
            )

        status = "success" if all_ok else ("partial_failed" if results else "failed")
        record = {
            "source_mode": "gdrive",
            "status": status,
            "key": registry_key,
            "stem": item.stem,
            "title": meta.get("title", ""),
            "platforms": target_platforms,
            "downloaded_video": True,
            "moved": moved,
            "results": {k: {"video_id": v.get("video_id"), "url": v.get("url")} for k, v in results.items()},
            "errors": errors,
        }
        append_post_history(record, config.post_history_file)
        return record
    finally:
        # ลบไฟล์ชั่วคราวใน tmp/ เสมอไม่ว่าจะสำเร็จหรือเกิดข้อผิดพลาด
        _cleanup_files(temp_files)


def run_queue(
    *,
    config: AppConfig | None = None,
    source_mode: str | None = None,
    video_path: str | Path | None = None,
    meta_path: str | Path | None = None,
    platform: str | None = None,
    fb_mode: str | None = None,
    dry_run: bool | None = None,
    ignore_schedule: bool = False,
    use_platform_schedule: bool = False,
    no_move: bool = False,
    max_posts: int | None = None,
    drive_client: DriveQueueClient | None = None,
    youtube_uploader: YouTubeUploader | None = None,
    facebook_uploader: FacebookUploader | None = None,
) -> list[dict[str, Any]]:
    """รันตัวควบคุมคิวตาม source_mode และ options ที่ระบุ."""
    cfg = config or load_config()
    effective_mode = (source_mode or cfg.source_mode).strip().lower()
    effective_dry_run = cfg.dry_run if dry_run is None else bool(dry_run)
    limit = max(1, max_posts if max_posts is not None else cfg.max_posts_per_run)
    registry = PostedRegistry(cfg.posted_registry_file)
    outcomes: list[dict[str, Any]] = []

    if effective_mode == "local":
        if video_path or meta_path:
            if not (video_path and meta_path):
                raise ValueError("โหมด local ที่ระบุไฟล์เองต้องส่งทั้ง --video และ --meta")
            outcome = process_local_item(
                Path(video_path),
                Path(meta_path),
                config=cfg,
                registry=registry,
                platforms_override=platform,
                fb_mode_override=fb_mode,
                dry_run=effective_dry_run,
                ignore_schedule=ignore_schedule,
                use_platform_schedule=use_platform_schedule,
                youtube_uploader=youtube_uploader,
                facebook_uploader=facebook_uploader,
            )
            outcomes.append(outcome)
            return outcomes

        pairs = _discover_local_pairs(cfg.local_queue_dir)
        LOGGER.info("LOCAL queue '%s': พบ %d คู่ไฟล์", cfg.local_queue_dir, len(pairs))
        processed = 0
        for vp, mp in pairs:
            outcome = process_local_item(
                vp,
                mp,
                config=cfg,
                registry=registry,
                platforms_override=platform,
                fb_mode_override=fb_mode,
                dry_run=effective_dry_run,
                ignore_schedule=ignore_schedule,
                use_platform_schedule=use_platform_schedule,
                youtube_uploader=youtube_uploader,
                facebook_uploader=facebook_uploader,
            )
            outcomes.append(outcome)
            if outcome.get("status") not in {"skipped_duplicate", "skipped_not_due"}:
                processed += 1
                if processed >= limit:
                    break
        return outcomes

    if effective_mode == "gdrive":
        client = drive_client or DriveQueueClient.from_config(cfg)
        pairs = client.list_queue_pairs(cfg.gdrive_queue_folder_id)
        if not pairs:
            LOGGER.info("ไม่พบคู่ไฟล์ .mp4 + .json ในคิว Google Drive")
            return []

        processed = 0
        for item in pairs:
            outcome = process_gdrive_item(
                item,
                client,
                config=cfg,
                registry=registry,
                platforms_override=platform,
                fb_mode_override=fb_mode,
                dry_run=effective_dry_run,
                ignore_schedule=ignore_schedule,
                use_platform_schedule=use_platform_schedule,
                no_move=no_move,
                youtube_uploader=youtube_uploader,
                facebook_uploader=facebook_uploader,
            )
            outcomes.append(outcome)
            if outcome.get("status") not in {"skipped_duplicate", "skipped_not_due"}:
                processed += 1
                if processed >= limit:
                    break
        return outcomes

    raise ValueError(f"ไม่รองรับ source-mode '{effective_mode}' (ใช้ได้เฉพาะ local หรือ gdrive)")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ตัวควบคุมคิวโพสต์วิดีโอสั้น 9:16 อัตโนมัติ (YouTube Shorts & Facebook Reels/Video)"
    )
    parser.add_argument(
        "--source-mode",
        choices=["local", "gdrive"],
        default=None,
        help="แหล่งคิววิดีโอ: local หรือ gdrive (ค่าเริ่มต้นจาก SOURCE_MODE ใน .env)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="จำลองการทำงานโดยไม่อัปโหลดจริง ไม่ดาวน์โหลด .mp4 จาก Drive และไม่ย้ายไฟล์",
    )
    parser.add_argument("--video", default=None, help="path ไฟล์ .mp4 (ใช้กับ --source-mode local)")
    parser.add_argument("--meta", default=None, help="path ไฟล์ .json (ใช้กับ --source-mode local)")
    parser.add_argument(
        "--platform",
        default=None,
        help="แพลตฟอร์มปลายทาง เช่น both, youtube, facebook หรือ youtube,facebook",
    )
    parser.add_argument(
        "--fb-mode",
        choices=["reels", "video"],
        default=None,
        help="โหมดอัปโหลด Facebook: reels หรือ video",
    )
    parser.add_argument(
        "--ignore-schedule",
        action="store_true",
        help="โพสต์ทันทีโดยไม่สน schedule_time ในไฟล์ .json",
    )
    parser.add_argument(
        "--use-platform-schedule",
        action="store_true",
        help="อัปโหลดทันทีและส่ง schedule_time เป็น publishAt / scheduled_publish_time ให้แพลตฟอร์ม",
    )
    parser.add_argument(
        "--no-move",
        action="store_true",
        help="ไม่ย้ายไฟล์ไปยัง GDRIVE_POSTED_FOLDER_ID หลังโพสต์สำเร็จ",
    )
    parser.add_argument(
        "--max-posts",
        type=int,
        default=None,
        help="จำนวนวิดีโอสูงสุดที่ประมวลผลต่อรอบ (ค่าเริ่มต้นจาก MAX_POSTS_PER_RUN)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    setup_logging(cfg.log_level, cfg.log_dir / "autopost.log")
    args = parse_args(argv)

    outcomes = run_queue(
        config=cfg,
        source_mode=args.source_mode,
        video_path=args.video,
        meta_path=args.meta,
        platform=args.platform,
        fb_mode=args.fb_mode,
        dry_run=True if args.dry_run else None,
        ignore_schedule=args.ignore_schedule,
        use_platform_schedule=args.use_platform_schedule,
        no_move=args.no_move,
        max_posts=args.max_posts,
    )

    if not outcomes:
        print("ไม่มีรายการที่ต้องประมวลผลในรอบนี้")
        return 0

    has_failure = False
    for item in outcomes:
        status = item.get("status")
        print(f"- {item.get('stem')}: {status} (key={item.get('key')})")
        if status in {"failed", "partial_failed"}:
            has_failure = True

    return 1 if has_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())

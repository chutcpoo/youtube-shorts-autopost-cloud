"""ตัวรับงานจากแอปมือถือ (ผ่าน Google Apps Script) -> สร้างวิดีโอ 9:16 -> โพสต์ -> ส่งสถานะกลับ."""

from __future__ import annotations

import argparse
import json
import logging
import re
from pathlib import Path
from typing import Any

import requests

import main as main_mod
import video_builder
from config import AppConfig, get_clean_env, is_configured, load_config, setup_logging
from drive_client import DriveQueueClient

LOGGER = logging.getLogger("autopost.cloud_runner")

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
_SCENE_ACCENTS = ["#22d3ee", "#3b82f6", "#10b981", "#f59e0b", "#8b5cf6"]


def _parse_hashtags(raw: str | list[str] | None) -> list[str]:
    if isinstance(raw, list):
        tokens = [str(x).strip() for x in raw]
    else:
        tokens = re.split(r"[\s,]+", str(raw or "").strip())
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if not tok:
            continue
        tag = tok if tok.startswith("#") else f"#{tok}"
        if tag.lower() not in seen:
            out.append(tag)
            seen.add(tag.lower())
    if "#shorts" not in seen:
        out.append("#Shorts")
    return out


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Gemini output must be a JSON object")
    return data


def generate_scenes_with_gemini(
    topic_text: str,
    *,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    title_hint: str = "",
    timeout: int = 45,
) -> dict[str, Any]:
    """เรียก Gemini API แตกหัวข้อสั้นเป็นสคริปต์ 4 ฉาก 9:16 Infographic JSON."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    prompt = (
        "คุณคือนักเขียนสคริปต์วิดีโอสั้นแนวตั้ง 9:16 (YouTube Shorts / Facebook Reels) ความยาว ~30 วินาทีภาษาไทย\n"
        "ให้แปลงหัวข้อด้านล่างเป็น JSON object เท่านั้น (ห้ามมีคำอธิบายนอก JSON) ตามโครงสร้างนี้:\n"
        "{\n"
        '  "title": "หัวข้อคลิปสั้นกระชับไม่เกิน 75 ตัวอักษร",\n'
        '  "description": "คำอธิบายคลิปสั้น 1-2 ประโยค",\n'
        '  "tags": ["คีย์เวิร์ด1", "คีย์เวิร์ด2"],\n'
        '  "hashtags": ["#Shorts", "#แท็ก1", "#แท็ก2"],\n'
        '  "scenes": [\n'
        '    {"badge": "HOOK", "title": "...", "subtitle": "...", "highlight": "...", "chart_type": "none", "accent_color": "#22d3ee", "narration": "บทพูดไทยสั้นกระชับ"},\n'
        '    {"badge": "POINT 1", "title": "...", "subtitle": "...", "chart_type": "bar", "unit": "%", "data": [{"label":"...", "value": 80}], "accent_color": "#3b82f6", "narration": "..."},\n'
        '    {"badge": "POINT 2", "title": "...", "subtitle": "...", "chart_type": "cards", "data": [{"label":"...", "value": "..."}], "accent_color": "#10b981", "narration": "..."},\n'
        '    {"badge": "SUMMARY", "title": "...", "subtitle": "...", "chart_type": "kpi", "metric_value": "3X", "metric_label": "...", "trend": "กดติดตามไว้เลย", "accent_color": "#f59e0b", "narration": "..."}\n'
        "  ]\n"
        "}\n"
        "หมายเหตุ: รวมบทพูดทุกฉากให้ยาวประมาณ 65-95 คำไทย (อ่านแล้วได้ ~25-35 วินาที)\n"
        f"หัวข้อแนะนำ: {title_hint or '(ตั้งให้เหมาะสม)'}\n"
        f"คำสั่งผู้ใช้: {topic_text}"
    )

    resp = requests.post(
        url,
        params={"key": api_key},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"},
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    text = payload["candidates"][0]["content"]["parts"][0]["text"]
    result = _extract_json_object(text)
    if not isinstance(result.get("scenes"), list) or not result["scenes"]:
        raise ValueError("Gemini JSON ไม่มีฟิลด์ scenes")
    return result


def build_fallback_scenes(script_text: str, title_hint: str = "") -> dict[str, Any]:
    """แบ่งข้อความไทยเป็น 3-4 ฉาก Infographic อัตโนมัติแบบไม่ต้องพึ่ง AI API."""
    raw_lines = [line.strip() for line in re.split(r"[\r\n]+", script_text or "") if line.strip()]
    if len(raw_lines) <= 1 and raw_lines:
        # ถ้าพูดต่อเนื่องเป็นย่อหน้าเดียว ให้แบ่งตามประโยค/ช่องว่างยาว
        parts = [p.strip() for p in re.split(r"(?<=[!?.,;])\s+|\s{2,}", raw_lines[0]) if p.strip()]
        if len(parts) >= 2:
            raw_lines = parts
        else:
            words = raw_lines[0].split(" ")
            if len(words) >= 6:
                chunk_size = max(2, (len(words) + 2) // 3)
                raw_lines = [" ".join(words[i : i + chunk_size]) for i in range(0, len(words), chunk_size)]
            else:
                raw_lines = [raw_lines[0]]

    # จำกัดไม่เกิน 5 ฉากเพื่อคุมความยาว ~30 วินาที
    if len(raw_lines) > 5:
        merged = raw_lines[:4] + [" ".join(raw_lines[4:])]
        raw_lines = merged

    badge_labels = ["HOOK", "POINT 1", "POINT 2", "INSIGHT", "SUMMARY"]
    scenes: list[dict[str, Any]] = []
    for idx, line in enumerate(raw_lines):
        clean_line = re.sub(r"^(?:ฉาก|scene)\s*\d+\s*[:\-]\s*", "", line, flags=re.IGNORECASE).strip()
        short_heading = clean_line if len(clean_line) <= 36 else clean_line[:36].rstrip() + "…"
        is_first = idx == 0
        is_last = idx == len(raw_lines) - 1
        badge = "HOOK" if is_first else ("SUMMARY" if is_last and len(raw_lines) > 1 else badge_labels[min(idx, len(badge_labels) - 1)])

        scene: dict[str, Any] = {
            "badge": badge,
            "title": short_heading,
            "subtitle": title_hint[:48] if (is_first and title_hint and title_hint != short_heading) else "",
            "highlight": short_heading,
            "chart_type": "cards" if (not is_first and not is_last and len(raw_lines) >= 3) else "none",
            "accent_color": _SCENE_ACCENTS[idx % len(_SCENE_ACCENTS)],
            "narration": clean_line,
        }
        if scene["chart_type"] == "cards":
            scene["data"] = [
                {"label": f"ประเด็นที่ {idx}", "value": clean_line[:52], "color": scene["accent_color"]}
            ]
        scenes.append(scene)

    title = (title_hint or raw_lines[0][:68]).strip()
    return {
        "title": title,
        "description": (script_text or title)[:300],
        "tags": ["Shorts", "AutoPost", "สาระน่ารู้"],
        "hashtags": ["#Shorts", "#สาระน่ารู้"],
        "scenes": scenes,
    }


def job_to_render_meta(
    job: dict[str, Any],
    *,
    config: AppConfig,
    gemini_api_key: str = "",
) -> dict[str, Any]:
    """แปลงข้อมูล Job จากแอปมือถือ/Sheets เป็น metadata JSON สำหรับ video_builder (auto_render)."""
    input_mode = str(job.get("input_mode") or "topic").strip().lower()
    script_text = str(job.get("script_text") or "").strip()
    title_hint = str(job.get("title") or "").strip()
    hashtags = _parse_hashtags(job.get("hashtags"))

    if input_mode == "json":
        meta = json.loads(script_text)
        if not isinstance(meta, dict):
            raise ValueError("JSON สคริปต์ต้องเป็น object")
    elif input_mode == "topic" and is_configured(gemini_api_key):
        try:
            LOGGER.info("เรียก Gemini API แตกหัวข้อเป็น 4 ฉาก infographic...")
            meta = generate_scenes_with_gemini(
                script_text,
                api_key=gemini_api_key,
                model=get_clean_env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
                title_hint=title_hint,
            )
        except Exception as exc:
            LOGGER.warning("Gemini API ไม่สำเร็จ (%s) — ใช้การแบ่งฉากอัตโนมัติแทน", exc)
            meta = build_fallback_scenes(script_text, title_hint=title_hint)
    else:
        meta = build_fallback_scenes(script_text, title_hint=title_hint)

    # ผสานค่าตั้งจากแอปมือถือทับค่าเริ่มต้น
    if title_hint and input_mode != "json":
        meta["title"] = title_hint
    meta["hashtags"] = _parse_hashtags(list(meta.get("hashtags") or []) + hashtags)
    meta["platforms"] = str(job.get("platforms") or config.default_platforms)
    meta["fb_mode"] = str(job.get("fb_mode") or config.fb_default_mode)
    meta["privacy_status"] = str(job.get("privacy_status") or config.youtube_default_privacy)
    meta["tts_voice"] = str(job.get("tts_voice") or config.tts_voice)
    meta["channel_name"] = str(job.get("channel_name") or meta.get("channel_name") or "").strip()
    meta["schedule_time"] = str(job.get("schedule_time") or "").strip() or None
    meta["output_name"] = str(job.get("job_id") or meta.get("output_name") or "mobile_short")
    return meta


class AppsScriptClient:
    """Client ติดต่อ Google Apps Script Web App (/exec)."""

    def __init__(self, web_app_url: str, *, pin: str = "", timeout: int = 30, session: requests.Session | None = None) -> None:
        if not is_configured(web_app_url):
            raise ValueError("ยังไม่ได้ตั้งค่า APPS_SCRIPT_URL หรือยังเป็น placeholder")
        self.url = web_app_url.strip()
        self.pin = pin.strip()
        self.timeout = timeout
        self.session = session or requests.Session()

    def get_job(self, job_id: str | None = None) -> dict[str, Any] | None:
        params: dict[str, str] = {"action": "get_job" if job_id else "next_job"}
        if job_id:
            params["job_id"] = job_id
        if self.pin:
            params["pin"] = self.pin
        resp = self.session.get(self.url, params=params, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Apps Script get_job error: {data.get('error')}")
        return data.get("job")

    def update_job(
        self,
        job_id: str,
        *,
        status: str,
        youtube_url: str = "",
        facebook_url: str = "",
        error: str = "",
    ) -> dict[str, Any]:
        payload = {
            "action": "update_job",
            "pin": self.pin,
            "job_id": job_id,
            "status": status.upper(),
            "youtube_url": youtube_url,
            "facebook_url": facebook_url,
            "error": error,
        }
        resp = self.session.post(
            self.url,
            headers={"Content-Type": "text/plain;charset=utf-8"},
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Apps Script update_job error: {data.get('error')}")
        return data


def run_cloud_job(
    *,
    apps_client: AppsScriptClient,
    config: AppConfig,
    job_id: str | None = None,
    dry_run_override: bool | None = None,
    gemini_api_key: str = "",
    drive_client: DriveQueueClient | None = None,
) -> dict[str, Any]:
    """ดึง 1 งานจาก Apps Script -> สร้างวิดีโอ -> โพสต์ -> อัปเดตผลกลับเข้า Google Sheets."""
    job = apps_client.get_job(job_id=job_id)
    if not job:
        LOGGER.info("ไม่มีงานสถานะ QUEUED ที่ถึงเวลาโพสต์")
        return {"status": "no_job"}

    jid = str(job.get("job_id") or "")
    effective_dry_run = (
        dry_run_override
        if dry_run_override is not None
        else (job.get("dry_run") is True or str(job.get("dry_run", "")).lower() == "true")
    )
    LOGGER.info("เริ่มประมวลผลงาน %s (dry_run=%s)", jid, effective_dry_run)
    apps_client.update_job(jid, status="RUNNING", error="")

    temp_meta_path = config.tmp_dir / f"{jid}_source.json"
    package: dict[str, Any] | None = None
    try:
        render_meta = job_to_render_meta(job, config=config, gemini_api_key=gemini_api_key)
        config.tmp_dir.mkdir(parents=True, exist_ok=True)
        temp_meta_path.write_text(json.dumps(render_meta, ensure_ascii=False, indent=2), encoding="utf-8")

        package = video_builder.build_video_package(
            "auto_render",
            temp_meta_path,
            output_dir=config.output_dir,
            output_name=jid,
            upload_gdrive=False,
            config=config,
        )

        if effective_dry_run:
            apps_client.update_job(jid, status="DRY_RUN", error="")
            return {"status": "DRY_RUN", "job_id": jid, "video_path": str(package["video_path"])}

        registry = main_mod.PostedRegistry(config.posted_registry_file)
        outcome = main_mod.process_local_item(
            package["video_path"],
            package["meta_path"],
            config=config,
            registry=registry,
            platforms_override=str(job.get("platforms") or config.default_platforms),
            fb_mode_override=str(job.get("fb_mode") or config.fb_default_mode),
            dry_run=False,
            ignore_schedule=True,
        )

        results = outcome.get("results") or {}
        yt_url = str((results.get("youtube") or {}).get("url") or "")
        fb_url = str((results.get("facebook") or {}).get("url") or "")
        errors = outcome.get("errors") or {}
        err_text = "; ".join(f"{k}: {v}" for k, v in errors.items())

        raw_status = str(outcome.get("status", "failed")).lower()
        final_status = "POSTED" if raw_status == "success" else raw_status.upper()

        # สำรองไฟล์ที่โพสต์สำเร็จเข้า GDRIVE_POSTED_FOLDER_ID หากตั้งค่าไว้
        if final_status == "POSTED" and is_configured(config.gdrive_posted_folder_id):
            try:
                client = drive_client or DriveQueueClient.from_config(config)
                client.upload_pair(
                    package["video_path"],
                    package["meta_path"],
                    folder_id=config.gdrive_posted_folder_id,
                )
            except Exception as exc:
                LOGGER.warning("สำรองไฟล์ไป GDRIVE_POSTED_FOLDER_ID ไม่สำเร็จ: %s", exc)

        apps_client.update_job(
            jid,
            status=final_status,
            youtube_url=yt_url,
            facebook_url=fb_url,
            error=err_text,
        )
        return {
            "status": final_status,
            "job_id": jid,
            "youtube_url": yt_url,
            "facebook_url": fb_url,
            "error": err_text,
        }
    except Exception as exc:
        LOGGER.exception("งาน %s ล้มเหลว: %s", jid, exc)
        try:
            apps_client.update_job(jid, status="FAILED", error=str(exc))
        except Exception as cb_exc:
            LOGGER.warning("แจ้งสถานะ FAILED กลับ Apps Script ไม่สำเร็จ: %s", cb_exc)
        return {"status": "FAILED", "job_id": jid, "error": str(exc)}
    finally:
        temp_meta_path.unlink(missing_ok=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="รับงานจากแอปมือถือ (Apps Script) -> สร้างคลิป -> โพสต์")
    parser.add_argument("--job-id", default=None, help="ระบุ job_id เจาะจง (เว้นว่าง = ดึงงาน QUEUED เก่าสุด)")
    parser.add_argument("--dry-run", action="store_true", help="บังคับโหมดทดสอบ (สร้างวิดีโออย่างเดียว ไม่โพสต์จริง)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    setup_logging(cfg.log_level, cfg.log_dir / "cloud_runner.log")
    args = parse_args(argv)

    apps_url = get_clean_env("APPS_SCRIPT_URL", "")
    apps_pin = get_clean_env("APPS_SCRIPT_PIN", "")
    gemini_key = get_clean_env("GEMINI_API_KEY", "")

    apps_client = AppsScriptClient(apps_url, pin=apps_pin)
    res = run_cloud_job(
        apps_client=apps_client,
        config=cfg,
        job_id=args.job_id or None,
        dry_run_override=True if args.dry_run else None,
        gemini_api_key=gemini_key,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 1 if res.get("status") in {"FAILED", "PARTIAL_FAILED"} else 0


if __name__ == "__main__":
    raise SystemExit(main())

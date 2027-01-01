"""ระบบสร้างวิดีโอสั้นแนวตั้ง 9:16 (1080x1920) ความยาว ~30 วินาที พร้อมเสียงพากย์และซับไทย.

รองรับ 2 โหมด:
1) stitch      : ต่อคลิปย่อยหลายไฟล์ด้วย FFmpeg + crossfade + เสียงพากย์ไทย edge-tts/ไฟล์แนบ + ฝังซับไทย
2) auto_render : อ่านสคริปต์แบ่งฉาก (scenes) จาก .json สร้างเสียงพากย์ไทย edge-tts คำนวณเวลาจริง
                 แล้วเรนเดอร์ 2D Motion Infographic / Data Explainer โทนเข้ม พร้อมซับไทย

ส่งออกเป็นคู่ไฟล์ <name>.mp4 + <name>.json และรองรับ --upload-gdrive เพื่อส่งเข้าคิวทันที
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from config import AppConfig, load_config, setup_logging
from drive_client import DriveQueueClient

LOGGER = logging.getLogger("autopost.builder")

# รายการตำแหน่งฟอนต์ภาษาไทยยอดนิยม (Linux / macOS / Windows)
_THAI_FONT_CANDIDATES = (
    # Prioritize fonts that include Thai + ASCII digits (0-9) + Latin (A-Z/a-z)
    # NotoSansThai on Ubuntu omits digits/Latin glyphs, causing □□□□ boxes.
    "/usr/share/fonts/opentype/tlwg/Loma-Bold.otf",
    "/usr/share/fonts/truetype/tlwg/Loma-Bold.ttf",
    "/usr/share/fonts/opentype/tlwg/Garuda-Bold.otf",
    "/usr/share/fonts/opentype/tlwg/Waree-Bold.otf",
    "/usr/share/fonts/opentype/tlwg/Loma.otf",
    "/usr/share/fonts/truetype/tlwg/Loma.ttf",
    "/usr/share/fonts/truetype/thai/Sarabun-Bold.ttf",
    "/usr/share/fonts/truetype/thai/Sarabun-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansThai-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansThai-Bold.otf",
    "/usr/share/fonts/opentype/noto/NotoSansThai-Regular.otf",
    "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerif.ttf",
    "/System/Library/Fonts/Thonburi.ttc",
    "/Library/Fonts/NotoSansThai-Bold.ttf",
    "C:/Windows/Fonts/NotoSansThai-Bold.ttf",
    "C:/Windows/Fonts/LeelUIb.ttf",
    "C:/Windows/Fonts/leelawad.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

# โทนสี Dark Mode Infographic
PALETTE = {
    "bg_top": (8, 12, 24),
    "bg_bottom": (17, 25, 48),
    "grid": (34, 48, 82),
    "card_bg": (20, 29, 52, 220),
    "card_border": (65, 88, 140, 180),
    "text_primary": (244, 247, 255),
    "text_secondary": (170, 185, 214),
    "text_muted": (122, 138, 170),
    "accent_cyan": (34, 211, 238),
    "accent_blue": (59, 130, 246),
    "accent_emerald": (16, 185, 129),
    "accent_amber": (245, 158, 11),
    "accent_rose": (244, 63, 94),
    "accent_violet": (139, 92, 246),
}

DEFAULT_CHART_COLORS = [
    (34, 211, 238),
    (59, 130, 246),
    (16, 185, 129),
    (245, 158, 11),
    (139, 92, 246),
    (244, 63, 94),
]

# อักขระสระบน/ล่างและวรรณยุกต์ไทย (ไม่นับความกว้างเป็นตัวอักษรเต็ม)
_THAI_COMBINING = set("\u0e31\u0e34\u0e35\u0e36\u0e37\u0e38\u0e39\u0e3a\u0e47\u0e48\u0e49\u0e4a\u0e4b\u0e4c\u0e4d\u0e4e")


@dataclass(slots=True)
class SubtitleCue:
    """ช่วงเวลาซับไตเติลหนึ่งบรรทัด."""

    start: float
    end: float
    text: str


@dataclass(slots=True)
class ScenePlan:
    """ข้อมูลฉากหลังคำนวณเวลาจากเสียงพากย์จริง."""

    index: int
    raw: dict[str, Any]
    narration: str
    audio_path: Path | None
    audio_duration: float
    start_time: float
    duration: float
    cues: list[SubtitleCue] = field(default_factory=list)

    @property
    def end_time(self) -> float:
        return self.start_time + self.duration


def hex_to_rgb(value: str | tuple[int, int, int] | None, default: tuple[int, int, int]) -> tuple[int, int, int]:
    """แปลงสี #RRGGBB หรือ tuple เป็น RGB."""
    if value is None:
        return default
    if isinstance(value, tuple) and len(value) == 3:
        return value
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        return default
    try:
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    except ValueError:
        return default


def find_thai_font(preferred_path: str | Path | None = None) -> str | None:
    """ค้นหาฟอนต์ที่รองรับภาษาไทยจาก path ที่ระบุหรือระบบ."""
    if preferred_path:
        p = Path(preferred_path)
        if p.is_file():
            return str(p)

    env_font = os.getenv("THAI_FONT_PATH", "").strip()
    if env_font and Path(env_font).is_file():
        return env_font

    for candidate in _THAI_FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate

    # Fallback: สอบถาม fc-match สำหรับภาษาไทยถ้ามี fontconfig
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            res = subprocess.run(
                [fc_match, "-f", "%{file}", ":lang=th:weight=bold"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            found = res.stdout.strip()
            if found and Path(found).is_file():
                return found
        except OSError:
            pass
    return None


def _load_font(font_path: str | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_path:
        try:
            return ImageFont.truetype(font_path, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def require_binary(name: str) -> str:
    """ตรวจหาคำสั่งภายนอก เช่น ffmpeg / ffprobe."""
    found = shutil.which(name)
    if not found:
        raise RuntimeError(
            f"ไม่พบโปรแกรม '{name}' ในระบบ กรุณาติดตั้ง FFmpeg ก่อนใช้งาน (เช่น sudo apt-get install ffmpeg)"
        )
    return found


def run_ffmpeg(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    """รันคำสั่ง ffmpeg ผ่าน subprocess."""
    ffmpeg_bin = require_binary("ffmpeg")
    cmd = [ffmpeg_bin, *args]
    LOGGER.debug("FFmpeg cmd: %s", " ".join(cmd))
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"FFmpeg ล้มเหลว (exit={result.returncode}): {result.stderr[-1000:]}")
    return result


def probe_duration(media_path: str | Path) -> float:
    """อ่านความยาวไฟล์วิดีโอ/เสียงเป็นวินาทีด้วย ffprobe."""
    ffprobe_bin = require_binary("ffprobe")
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe ล้มเหลวสำหรับ {media_path}: {result.stderr.strip()}")
    raw = result.stdout.strip()
    try:
        return max(0.0, float(raw))
    except ValueError as exc:
        raise RuntimeError(f"ไม่สามารถแปลงความยาวไฟล์ '{raw}' เป็นตัวเลขได้") from exc


def has_audio_stream(media_path: str | Path) -> bool:
    """ตรวจว่าไฟล์วิดีโอมี audio stream หรือไม่."""
    ffprobe_bin = require_binary("ffprobe")
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index",
        "-of",
        "csv=p=0",
        str(media_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return result.returncode == 0 and bool(result.stdout.strip())


def format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(seconds * 100)))
    hours, rem = divmod(cs_total, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _visual_length(text: str) -> int:
    return sum(1 for ch in text if ch not in _THAI_COMBINING)


def split_subtitle_segments(text: str, *, max_chars: int = 28) -> list[str]:
    """แบ่งข้อความไทย/อังกฤษเป็นท่อนสั้นสำหรับซับไตเติลแนวตั้ง 9:16."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []

    # แบ่งตามเครื่องหมายวรรคตอน/ช่องว่างก่อน
    rough_parts = [p.strip() for p in re.split(r"(?<=[!?.,;:\n])\s+|\s{2,}", cleaned) if p.strip()]
    segments: list[str] = []

    for part in rough_parts:
        if _visual_length(part) <= max_chars:
            segments.append(part)
            continue

        words = part.split(" ")
        if len(words) > 1:
            current = ""
            for word in words:
                candidate = f"{current} {word}".strip() if current else word
                if current and _visual_length(candidate) > max_chars:
                    segments.append(current)
                    current = word
                else:
                    current = candidate
            if current:
                # กรณีคำไทยยาวติดกันไม่เว้นวรรค
                if _visual_length(current) > max_chars * 1.35:
                    segments.extend(_hard_wrap_thai(current, max_chars))
                else:
                    segments.append(current)
        else:
            segments.extend(_hard_wrap_thai(part, max_chars))

    return [s.strip() for s in segments if s.strip()]


def _hard_wrap_thai(text: str, max_chars: int) -> list[str]:
    """ตัดข้อความยาวที่ไม่มีช่องว่าง โดยไม่ตัดแยกระหว่างพยัญชนะกับสระบน/ล่าง/วรรณยุกต์."""
    out: list[str] = []
    buf: list[str] = []
    vis_count = 0
    for ch in text:
        buf.append(ch)
        if ch not in _THAI_COMBINING:
            vis_count += 1
        if vis_count >= max_chars and ch not in _THAI_COMBINING:
            out.append("".join(buf).strip())
            buf = []
            vis_count = 0
    if buf:
        tail = "".join(buf).strip()
        if out and _visual_length(tail) < 6:
            out[-1] = out[-1] + tail
        else:
            out.append(tail)
    return out


def build_proportional_cues(
    text: str,
    total_duration: float,
    *,
    offset: float = 0.0,
    max_chars: int = 28,
) -> list[SubtitleCue]:
    """สร้างช่วงซับไตเติลเฉลี่ยเวลาตามสัดส่วนความยาวอักขระ."""
    segments = split_subtitle_segments(text, max_chars=max_chars)
    if not segments or total_duration <= 0:
        return []
    weights = [max(1, _visual_length(seg)) for seg in segments]
    total_weight = sum(weights)
    cues: list[SubtitleCue] = []
    cursor = offset
    for idx, (seg, weight) in enumerate(zip(segments, weights)):
        dur = total_duration * (weight / total_weight)
        end = offset + total_duration if idx == len(segments) - 1 else cursor + dur
        cues.append(SubtitleCue(start=cursor, end=end, text=seg))
        cursor = end
    return cues


def write_srt(cues: list[SubtitleCue], dest_path: str | Path) -> Path:
    """บันทึกไฟล์ซับไตเติลรูปแบบ .srt (UTF-8)."""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        lines.append(str(idx))
        lines.append(f"{format_srt_time(cue.start)} --> {format_srt_time(cue.end)}")
        lines.append(cue.text.strip())
        lines.append("")
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def write_ass(
    cues: list[SubtitleCue],
    dest_path: str | Path,
    *,
    width: int = 1080,
    height: int = 1920,
    font_name: str = "Noto Sans Thai",
    font_size: int = 54,
    margin_v: int = 240,
) -> Path:
    """บันทึกไฟล์ซับไตเติลรูปแบบ .ass (UTF-8) ที่จัดสไตล์สำหรับวิดีโอ 9:16."""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H0000FFFF,&H00101828,&H90080C18,"
        f"-1,0,0,0,100,100,0,0,3,6,0,2,70,70,{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: list[str] = []
    for cue in cues:
        safe_text = cue.text.replace("\n", "\\N").replace("{", "").replace("}", "")
        events.append(
            f"Dialogue: 0,{format_ass_time(cue.start)},{format_ass_time(cue.end)},Default,,0,0,0,,{safe_text}"
        )
    target.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return target


def escape_ffmpeg_filter_path(path: str | Path) -> str:
    """Escape path สำหรับ FFmpeg subtitles/ass filter บน Linux และ Windows."""
    text = str(Path(path).resolve()).replace("\\", "/")
    text = text.replace(":", "\\:").replace("'", "\\'")
    return text


async def synthesize_tts_async(
    text: str,
    output_audio: str | Path,
    *,
    voice: str = "th-TH-NiwatNeural",
    rate: str = "+0%",
    pitch: str = "+0Hz",
    volume: str = "+0%",
) -> tuple[Path, list[SubtitleCue]]:
    """สร้างเสียงพากย์ด้วย edge-tts และเก็บ boundary events สำหรับสร้างซับไตเติล."""
    import edge_tts

    target = Path(output_audio)
    target.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(
        text=text.strip(),
        voice=voice,
        rate=rate,
        pitch=pitch,
        volume=volume,
    )

    cues: list[SubtitleCue] = []
    with target.open("wb") as audio_fh:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                audio_fh.write(chunk["data"])
            elif ctype in {"SentenceBoundary", "WordBoundary"}:
                offset_sec = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_sec = float(chunk.get("duration", 0)) / 10_000_000.0
                cue_text = str(chunk.get("text", "")).strip()
                if cue_text:
                    cues.append(
                        SubtitleCue(
                            start=offset_sec,
                            end=offset_sec + max(0.08, dur_sec),
                            text=cue_text,
                        )
                    )

    # หากได้ WordBoundary ให้รวมเป็นบรรทัดสั้นๆ อ่านง่าย
    if cues and all(_visual_length(c.text) <= 10 for c in cues):
        merged: list[SubtitleCue] = []
        buf_text = ""
        buf_start = cues[0].start
        buf_end = cues[0].end
        for cue in cues:
            candidate = (buf_text + cue.text) if not buf_text or buf_text.endswith(" ") else (buf_text + " " + cue.text)
            if buf_text and _visual_length(candidate) > 26:
                merged.append(SubtitleCue(start=buf_start, end=buf_end, text=buf_text.strip()))
                buf_text = cue.text
                buf_start = cue.start
                buf_end = cue.end
            else:
                buf_text = candidate
                buf_end = cue.end
        if buf_text.strip():
            merged.append(SubtitleCue(start=buf_start, end=buf_end, text=buf_text.strip()))
        cues = merged

    return target, cues


def synthesize_tts(
    text: str,
    output_audio: str | Path,
    *,
    voice: str = "th-TH-NiwatNeural",
    rate: str = "+0%",
    pitch: str = "+0Hz",
    volume: str = "+0%",
) -> tuple[Path, list[SubtitleCue]]:
    """Wrapper แบบ synchronous สำหรับ synthesize_tts_async."""
    return asyncio.run(
        synthesize_tts_async(
            text,
            output_audio,
            voice=voice,
            rate=rate,
            pitch=pitch,
            volume=volume,
        )
    )


def generate_silence(dest_path: str | Path, duration: float, *, sample_rate: int = 44100) -> Path:
    """สร้างไฟล์เสียงเงียบสำหรับคั่นจังหวะหรือกรณีไม่มีเสียง."""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        [
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r={sample_rate}:cl=stereo",
            "-t",
            f"{max(0.05, duration):.3f}",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(target),
        ]
    )
    return target


def concat_audio_files(audio_paths: list[Path], dest_path: str | Path) -> Path:
    """รวมไฟล์เสียงหลายไฟล์เป็นไฟล์เดียวแบบต่อเนื่อง."""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if len(audio_paths) == 1:
        run_ffmpeg(
            [
                "-y",
                "-i",
                str(audio_paths[0]),
                "-ar",
                "44100",
                "-ac",
                "2",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(target),
            ]
        )
        return target

    list_file = target.with_suffix(".concat.txt")
    normalized_files: list[Path] = []
    try:
        for idx, ap in enumerate(audio_paths):
            norm = target.parent / f"_norm_audio_{idx}.m4a"
            run_ffmpeg(
                [
                    "-y",
                    "-i",
                    str(ap),
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    str(norm),
                ]
            )
            normalized_files.append(norm)
        lines = [f"file '{p.resolve().as_posix()}'" for p in normalized_files]
        list_file.write_text("\n".join(lines), encoding="utf-8")
        run_ffmpeg(
            [
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(target),
            ]
        )
        return target
    finally:
        list_file.unlink(missing_ok=True)
        for nf in normalized_files:
            nf.unlink(missing_ok=True)


# ==============================================================================
# MODE 1: STITCH
# ==============================================================================

def _build_scale_filter(width: int, height: int, fps: int, fit_mode: str = "cover") -> str:
    if fit_mode == "contain":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#080c18,"
            f"fps={fps},setsar=1,format=yuv420p"
        )
    # Default: cover (center-crop เต็มจอ 9:16)
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        f"fps={fps},setsar=1,format=yuv420p"
    )


def build_stitch_video(
    clip_paths: list[str | Path],
    meta: dict[str, Any],
    output_mp4: str | Path,
    *,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    crossfade: float = 0.35,
    audio_path: str | Path | None = None,
    tts_voice: str = "th-TH-NiwatNeural",
    tts_rate: str = "+0%",
    tts_pitch: str = "+0Hz",
    tts_volume: str = "+0%",
    fit_mode: str = "cover",
    font_path: str | None = None,
    work_dir: str | Path | None = None,
    target_duration: float | None = None,
) -> dict[str, Any]:
    """ต่อคลิปย่อยหลายไฟล์เป็นวิดีโอ 9:16 พร้อม crossfade, เสียงพากย์ไทย และซับไทย."""
    clips = [Path(c) for c in clip_paths]
    if not clips:
        raise ValueError("โหมด stitch ต้องระบุไฟล์คลิปอย่างน้อย 1 ไฟล์")
    for clip in clips:
        if not clip.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์คลิป: {clip}")

    out_video = Path(output_mp4)
    out_video.parent.mkdir(parents=True, exist_ok=True)
    resolved_font = find_thai_font(font_path)
    font_family = Path(resolved_font).stem.split("-")[0] if resolved_font else "Noto Sans Thai"

    if work_dir is not None:
        Path(work_dir).mkdir(parents=True, exist_ok=True)
    temp_ctx = tempfile.TemporaryDirectory(prefix="autopost_stitch_", dir=work_dir)
    with temp_ctx as tmp_str:
        tmp = Path(tmp_str)
        normalized_clips: list[Path] = []
        durations: list[float] = []
        scale_filter = _build_scale_filter(width, height, fps, fit_mode=fit_mode)

        # 1) ปรับขนาดและเฟรมเรตคลิปย่อยทุกไฟล์ให้เท่ากัน
        for idx, clip in enumerate(clips):
            norm_path = tmp / f"clip_{idx:02d}.mp4"
            clip_has_audio = has_audio_stream(clip)
            args = ["-y", "-i", str(clip)]
            if not clip_has_audio:
                args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
            args += ["-vf", scale_filter]
            args += ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"]
            if clip_has_audio:
                args += ["-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k"]
            else:
                args += ["-map", "0:v:0", "-map", "1:a:0", "-shortest", "-c:a", "aac", "-b:a", "128k"]
            args.append(str(norm_path))
            run_ffmpeg(args)
            normalized_clips.append(norm_path)
            durations.append(probe_duration(norm_path))

        # 2) ต่อคลิปด้วย xfade crossfade (หรือ copy ตรงถ้ามีคลิปเดียว)
        stitched_path = tmp / "stitched.mp4"
        if len(normalized_clips) == 1:
            shutil.copy2(normalized_clips[0], stitched_path)
            total_video_dur = durations[0]
        else:
            safe_fade = max(0.0, float(crossfade))
            if safe_fade > 0:
                min_clip_dur = min(durations)
                safe_fade = min(safe_fade, max(0.05, min_clip_dur * 0.4))

            input_args: list[str] = []
            for norm in normalized_clips:
                input_args += ["-i", str(norm)]

            if safe_fade <= 0.0:
                concat_inputs = "".join(f"[{i}:v][{i}:a]" for i in range(len(normalized_clips)))
                filter_complex = f"{concat_inputs}concat=n={len(normalized_clips)}:v=1:a=1[vout][aout]"
                total_video_dur = sum(durations)
            else:
                filter_parts: list[str] = []
                offset = durations[0] - safe_fade
                prev_v = "0:v"
                prev_a = "0:a"
                for i in range(1, len(normalized_clips)):
                    next_v = f"v{i}" if i < len(normalized_clips) - 1 else "vout"
                    next_a = f"a{i}" if i < len(normalized_clips) - 1 else "aout"
                    filter_parts.append(
                        f"[{prev_v}][{i}:v]xfade=transition=fade:duration={safe_fade:.3f}:offset={max(0.0, offset):.3f}[{next_v}]"
                    )
                    filter_parts.append(
                        f"[{prev_a}][{i}:a]acrossfade=d={safe_fade:.3f}:c1=tri:c2=tri[{next_a}]"
                    )
                    prev_v = next_v
                    prev_a = next_a
                    if i < len(normalized_clips) - 1:
                        offset += durations[i] - safe_fade
                filter_complex = ";".join(filter_parts)
                total_video_dur = sum(durations) - safe_fade * (len(normalized_clips) - 1)

            run_ffmpeg(
                [
                    "-y",
                    *input_args,
                    "-filter_complex",
                    filter_complex,
                    "-map",
                    "[vout]",
                    "-map",
                    "[aout]",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "20",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    str(stitched_path),
                ]
            )

        # 3) เตรียมเสียงพากย์ (ไฟล์แนบ > edge-tts จาก narration > เสียงเดิมจากคลิป)
        narration = str(meta.get("narration") or "").strip()
        if not narration and isinstance(meta.get("scenes"), list):
            narration = " ".join(
                str(sc.get("narration", "")).strip() for sc in meta["scenes"] if sc.get("narration")
            ).strip()

        final_audio_path: Path | None = None
        cues: list[SubtitleCue] = []
        audio_source = audio_path or meta.get("audio_path")

        if audio_source:
            src_audio = Path(audio_source)
            if not src_audio.is_file():
                raise FileNotFoundError(f"ไม่พบไฟล์เสียงพากย์: {src_audio}")
            final_audio_path = src_audio
            audio_dur = probe_duration(src_audio)
            if narration:
                cues = build_proportional_cues(narration, audio_dur)
        elif narration:
            tts_mp3 = tmp / "narration.mp3"
            voice = str(meta.get("tts_voice") or tts_voice)
            LOGGER.info("สร้างเสียงพากย์ไทย (edge-tts, voice=%s)", voice)
            final_audio_path, cues = synthesize_tts(
                narration,
                tts_mp3,
                voice=voice,
                rate=tts_rate,
                pitch=tts_pitch,
                volume=tts_volume,
            )
            audio_dur = probe_duration(final_audio_path)
            if not cues:
                cues = build_proportional_cues(narration, audio_dur)
        else:
            audio_dur = total_video_dur

        # 4) ส่งออกไฟล์ซับไตเติล (.srt และ .ass)
        srt_path = out_video.with_suffix(".srt")
        ass_path = tmp / "subtitles.ass"
        if cues:
            write_srt(cues, srt_path)
            write_ass(cues, ass_path, width=width, height=height, font_name=font_family)

        # 5) รวมภาพ + เสียง + ฝังซับไตเติลลงวิดีโอปลายทาง
        final_args = ["-y", "-i", str(stitched_path)]
        if final_audio_path is not None:
            final_args += ["-i", str(final_audio_path)]

        vf_filters: list[str] = []
        if cues and ass_path.is_file():
            vf_filters.append(f"ass='{escape_ffmpeg_filter_path(ass_path)}'")

        if vf_filters:
            final_args += ["-vf", ",".join(vf_filters)]

        if final_audio_path is not None:
            final_args += ["-map", "0:v:0", "-map", "1:a:0"]
        else:
            final_args += ["-map", "0:v:0", "-map", "0:a:0"]

        effective_duration = target_duration or max(total_video_dur, audio_dur if final_audio_path else total_video_dur)
        if target_duration:
            final_args += ["-t", f"{float(target_duration):.3f}"]
        elif final_audio_path and total_video_dur > 0:
            # ตัดให้พอดีกับส่วนที่สั้นกว่าหากคลิปยาวกว่าเสียงมาก หรือใช้ shortest เฉพาะเมื่อจำเป็น
            effective_duration = min(total_video_dur, audio_dur) if total_video_dur > audio_dur + 1.0 else total_video_dur
            final_args += ["-t", f"{effective_duration:.3f}"]

        final_args += [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(out_video),
        ]
        run_ffmpeg(final_args)

        final_dur = probe_duration(out_video)
        return {
            "video_path": out_video,
            "subtitle_path": srt_path if cues else None,
            "duration_sec": round(final_dur, 2),
            "build_mode": "stitch",
            "narration": narration,
            "clip_count": len(clips),
        }


# ==============================================================================
# MODE 2: AUTO_RENDER (2D Motion Infographic / Data Explainer โทนเข้ม)
# ==============================================================================

def _ease_out_cubic(t: float) -> float:
    x = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - x) ** 3


def _ease_out_back(t: float) -> float:
    x = max(0.0, min(1.0, t))
    c1 = 1.70158
    c3 = c1 + 1
    return 1.0 + c3 * ((x - 1) ** 3) + c1 * ((x - 1) ** 2)


def _wrap_text_pixels(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    """ตัดบรรทัดข้อความไทย/อังกฤษให้พอดีกับความกว้างเป็นพิกเซล."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []

    bbox = draw.textbbox((0, 0), cleaned, font=font)
    if (bbox[2] - bbox[0]) <= max_width:
        return [cleaned]

    lines: list[str] = []
    # ถ้ามีช่องว่างให้ลองตัดตามคำก่อน
    words = cleaned.split(" ")
    if len(words) > 1:
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip() if current else word
            cb = draw.textbbox((0, 0), candidate, font=font)
            if current and (cb[2] - cb[0]) > max_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        if all((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) <= max_width for ln in lines):
            return lines

    # Fallback: ตัดทีละตัวอักษรโดยไม่แยกสระบน/ล่าง/วรรณยุกต์ไทย
    lines = []
    buf = ""
    for ch in cleaned:
        candidate = buf + ch
        if ch in _THAI_COMBINING:
            buf = candidate
            continue
        cb = draw.textbbox((0, 0), candidate, font=font)
        if buf and (cb[2] - cb[0]) > max_width:
            lines.append(buf.strip())
            buf = ch
        else:
            buf = candidate
    if buf.strip():
        lines.append(buf.strip())
    return lines


def _create_base_background(width: int, height: int) -> Image.Image:
    """สร้างพื้นหลัง gradient โทนเข้ม + เส้นกริดจางๆ แค่ครั้งเดียวเพื่อความเร็ว."""
    img = Image.new("RGB", (width, height), PALETTE["bg_top"])
    draw = ImageDraw.Draw(img)
    r1, g1, b1 = PALETTE["bg_top"]
    r2, g2, b2 = PALETTE["bg_bottom"]
    for y in range(height):
        t = y / max(1, height - 1)
        color = (
            int(r1 + (r2 - r1) * t),
            int(g1 + (g2 - g1) * t),
            int(b1 + (b2 - b1) * t),
        )
        draw.line([(0, y), (width, y)], fill=color)

    # Subtle grid
    step = 90
    for x in range(0, width, step):
        draw.line([(x, 0), (x, height)], fill=(22, 32, 58), width=1)
    for y in range(0, height, step):
        draw.line([(0, y), (width, y)], fill=(22, 32, 58), width=1)
    return img


def _render_scene_frame(
    base_bg: Image.Image,
    scene: ScenePlan,
    *,
    total_scenes: int,
    local_t: float,
    global_t: float,
    total_duration: float,
    fonts: dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont],
    channel_name: str = "",
) -> Image.Image:
    """เรนเดอร์ 1 เฟรมของวิดีโอ 2D Motion Infographic (9:16)."""
    width, height = base_bg.size
    frame = base_bg.copy().convert("RGBA")
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    raw = scene.raw
    accent = hex_to_rgb(raw.get("accent_color"), DEFAULT_CHART_COLORS[scene.index % len(DEFAULT_CHART_COLORS)])
    enter = _ease_out_cubic(local_t / 0.55)
    chart_progress = _ease_out_cubic((local_t - 0.15) / 1.15)

    # วงกลมแสงเรืองนุ่มๆ ด้านหลัง (animated drift)
    orb_cx = int(width * (0.2 + 0.6 * (0.5 + 0.5 * math.sin(global_t * 0.45 + scene.index))))
    orb_cy = int(height * 0.30 + 35 * math.cos(global_t * 0.35))
    for radius, alpha in ((420, 14), (290, 20), (170, 28)):
        draw.ellipse(
            [orb_cx - radius, orb_cy - radius, orb_cx + radius, orb_cy + radius],
            fill=(*accent, alpha),
        )

    # Top progress bar
    bar_margin = 56
    bar_y = 66
    bar_w = width - bar_margin * 2
    draw.rounded_rectangle([bar_margin, bar_y, bar_margin + bar_w, bar_y + 10], radius=5, fill=(40, 54, 86, 210))
    overall_ratio = max(0.0, min(1.0, global_t / max(0.1, total_duration)))
    draw.rounded_rectangle(
        [bar_margin, bar_y, bar_margin + int(bar_w * overall_ratio), bar_y + 10],
        radius=5,
        fill=(*accent, 255),
    )

    # Top pill badge & chapter indicator
    badge_text = str(raw.get("badge") or raw.get("label") or f"SCENE {scene.index + 1:02d}").upper()
    badge_font = fonts["badge"]
    bb = draw.textbbox((0, 0), badge_text, font=badge_font)
    bw = (bb[2] - bb[0]) + 46
    draw.rounded_rectangle([bar_margin, 108, bar_margin + bw, 166], radius=29, fill=(*accent, 38), outline=(*accent, 210), width=2)
    draw.text((bar_margin + 23, 120), badge_text, font=badge_font, fill=(*accent, 255))

    chap_text = f"{scene.index + 1:02d} / {total_scenes:02d}"
    cb = draw.textbbox((0, 0), chap_text, font=badge_font)
    draw.text((width - bar_margin - (cb[2] - cb[0]), 120), chap_text, font=badge_font, fill=PALETTE["text_muted"])

    # Heading + Subtitle text (slide up + fade)
    title_y = int(218 + (1.0 - enter) * 44)
    title = str(raw.get("title") or raw.get("heading") or "").strip()
    title_font = fonts["title"]
    max_text_w = width - bar_margin * 2
    title_lines = _wrap_text_pixels(draw, title, title_font, max_text_w)[:3]
    for line in title_lines:
        draw.text((bar_margin, title_y), line, font=title_font, fill=(*PALETTE["text_primary"], int(255 * enter)))
        title_y += 84

    subtitle = str(raw.get("subtitle") or "").strip()
    if subtitle:
        sub_font = fonts["subtitle"]
        sub_lines = _wrap_text_pixels(draw, subtitle, sub_font, max_text_w)[:2]
        title_y += 10
        for line in sub_lines:
            draw.text((bar_margin, title_y), line, font=sub_font, fill=(*PALETTE["text_secondary"], int(235 * enter)))
            title_y += 50

    # Data visualization / Infographic area
    card_top = max(510, title_y + 38)
    card_bottom = 1435
    card_rect = [bar_margin, card_top, width - bar_margin, card_bottom]
    draw.rounded_rectangle(
        card_rect,
        radius=36,
        fill=PALETTE["card_bg"],
        outline=PALETTE["card_border"],
        width=2,
    )

    # เส้น highlight ด้านบนของการ์ด
    draw.rounded_rectangle(
        [bar_margin + 36, card_top + 2, width - bar_margin - 36, card_top + 7],
        radius=3,
        fill=(*accent, 220),
    )

    chart_type = str(raw.get("chart_type") or "none").strip().lower()
    data = list(raw.get("data") or [])
    inner_left = bar_margin + 54
    inner_right = width - bar_margin - 54
    inner_top = card_top + 56
    inner_bottom = card_bottom - 56
    inner_w = inner_right - inner_left
    inner_h = inner_bottom - inner_top

    if chart_type == "bar" and data:
        values = [float(item.get("value", 0)) for item in data]
        max_val = max(values) if max(values) > 0 else 1.0
        n = len(data)
        row_h = min(130, inner_h / max(1, n))
        start_y = inner_top + (inner_h - row_h * n) / 2
        for i, item in enumerate(data):
            val = float(item.get("value", 0))
            label = str(item.get("label", f"Item {i+1}"))
            unit = str(item.get("unit", raw.get("unit", "")))
            color = hex_to_rgb(item.get("color"), DEFAULT_CHART_COLORS[i % len(DEFAULT_CHART_COLORS)])
            item_prog = _ease_out_cubic((local_t - 0.15 - i * 0.12) / 0.85)
            y = start_y + i * row_h

            # label & numeric value
            draw.text((inner_left, y + 6), label, font=fonts["label"], fill=PALETTE["text_primary"])
            val_str = f"{val * item_prog:,.0f}{unit}" if val >= 10 else f"{val * item_prog:.1f}{unit}"
            vb = draw.textbbox((0, 0), val_str, font=fonts["label_bold"])
            draw.text((inner_right - (vb[2] - vb[0]), y + 6), val_str, font=fonts["label_bold"], fill=(*color, 255))

            track_y1 = y + 54
            track_y2 = y + 92
            draw.rounded_rectangle([inner_left, track_y1, inner_right, track_y2], radius=18, fill=(32, 44, 72, 240))
            bar_len = int(inner_w * (val / max_val) * item_prog)
            if bar_len > 14:
                draw.rounded_rectangle([inner_left, track_y1, inner_left + bar_len, track_y2], radius=18, fill=(*color, 255))

    elif chart_type == "line" and len(data) >= 2:
        values = [float(item.get("value", 0)) for item in data]
        min_v = min(values) * 0.85
        max_v = max(values) * 1.1 if max(values) > 0 else 1.0
        span = max(0.001, max_v - min_v)

        chart_top_y = inner_top + 40
        chart_bot_y = inner_bottom - 80
        chart_h = chart_bot_y - chart_top_y

        # Grid lines
        for g in range(5):
            gy = int(chart_top_y + chart_h * (g / 4))
            draw.line([(inner_left, gy), (inner_right, gy)], fill=(45, 62, 98, 170), width=2)

        pts: list[tuple[float, float]] = []
        for i, val in enumerate(values):
            px = inner_left + inner_w * (i / (len(values) - 1))
            py = chart_bot_y - ((val - min_v) / span) * chart_h
            pts.append((px, py))

        visible_f = chart_progress * (len(pts) - 1)
        full_count = int(visible_f) + 1
        drawn_pts = pts[:full_count]
        if full_count < len(pts):
            frac = visible_f - int(visible_f)
            x0, y0 = pts[full_count - 1]
            x1, y1 = pts[full_count]
            drawn_pts.append((x0 + (x1 - x0) * frac, y0 + (y1 - y0) * frac))

        if len(drawn_pts) >= 2:
            poly = drawn_pts + [(drawn_pts[-1][0], chart_bot_y), (drawn_pts[0][0], chart_bot_y)]
            draw.polygon(poly, fill=(*accent, 45))
            draw.line(drawn_pts, fill=(*accent, 255), width=8, joint="curve")

        for i, item in enumerate(data):
            px, py = pts[i]
            lbl = str(item.get("label", ""))
            lb = draw.textbbox((0, 0), lbl, font=fonts["small"])
            draw.text((px - (lb[2] - lb[0]) / 2, chart_bot_y + 24), lbl, font=fonts["small"], fill=PALETTE["text_secondary"])
            if i <= visible_f + 0.05:
                draw.ellipse([px - 14, py - 14, px + 14, py + 14], fill=(*accent, 90))
                draw.ellipse([px - 8, py - 8, px + 8, py + 8], fill=(255, 255, 255, 255))
                val_str = f"{float(item.get('value', 0)):,.0f}"
                vb = draw.textbbox((0, 0), val_str, font=fonts["small_bold"])
                draw.text((px - (vb[2] - vb[0]) / 2, py - 46), val_str, font=fonts["small_bold"], fill=(*accent, 255))

    elif chart_type == "donut":
        raw_val = float(raw.get("metric_value") or (data[0].get("value", 75) if data else 75))
        pct = max(0.0, min(100.0, raw_val))
        cx = (inner_left + inner_right) // 2
        cy = inner_top + int(inner_h * 0.44)
        radius = min(inner_w, inner_h) // 3
        bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
        ring_w = 42
        draw.arc(bbox, start=0, end=360, fill=(38, 52, 84, 240), width=ring_w)
        sweep = 360.0 * (pct / 100.0) * chart_progress
        if sweep > 1:
            draw.arc(bbox, start=-90, end=-90 + sweep, fill=(*accent, 255), width=ring_w)

        center_text = f"{pct * chart_progress:.0f}%"
        ctb = draw.textbbox((0, 0), center_text, font=fonts["hero"])
        draw.text((cx - (ctb[2] - ctb[0]) / 2, cy - 68), center_text, font=fonts["hero"], fill=PALETTE["text_primary"])

        metric_lbl = str(raw.get("metric_label") or "")
        if metric_lbl:
            for j, ln in enumerate(_wrap_text_pixels(draw, metric_lbl, fonts["label"], inner_w - 40)[:2]):
                mb = draw.textbbox((0, 0), ln, font=fonts["label"])
                draw.text((cx - (mb[2] - mb[0]) / 2, cy + radius + 34 + j * 46), ln, font=fonts["label"], fill=PALETTE["text_secondary"])

    elif chart_type == "kpi":
        metric_raw = raw.get("metric_value", "0")
        unit = str(raw.get("unit", ""))
        cx = (inner_left + inner_right) // 2
        cy = (inner_top + inner_bottom) // 2 - 40

        display_metric = str(metric_raw)
        try:
            num = float(str(metric_raw).replace(",", "").replace("%", "").replace("+", ""))
            animated_num = num * _ease_out_cubic((local_t - 0.1) / 1.0)
            prefix = "+" if str(metric_raw).strip().startswith("+") else ""
            suffix = "%" if str(metric_raw).strip().endswith("%") else unit
            if abs(num) >= 100:
                display_metric = f"{prefix}{animated_num:,.0f}{suffix}"
            else:
                display_metric = f"{prefix}{animated_num:.1f}{suffix}"
        except ValueError:
            pass

        # Ring pulse behind KPI
        pulse = 18 * math.sin(global_t * 2.4)
        for rr, aa in ((230 + pulse, 18), (170 + pulse * 0.5, 28)):
            draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(*accent, aa), width=4)

        kb = draw.textbbox((0, 0), display_metric, font=fonts["hero_xl"])
        draw.text((cx - (kb[2] - kb[0]) / 2, cy - 88), display_metric, font=fonts["hero_xl"], fill=(*accent, 255))

        metric_lbl = str(raw.get("metric_label") or raw.get("subtitle") or "")
        if metric_lbl:
            lines = _wrap_text_pixels(draw, metric_lbl, fonts["label_bold"], inner_w - 40)[:2]
            for j, ln in enumerate(lines):
                mb = draw.textbbox((0, 0), ln, font=fonts["label_bold"])
                draw.text((cx - (mb[2] - mb[0]) / 2, cy + 72 + j * 48), ln, font=fonts["label_bold"], fill=PALETTE["text_primary"])

        trend = str(raw.get("trend") or "").strip()
        if trend:
            tb = draw.textbbox((0, 0), trend, font=fonts["badge"])
            tw = (tb[2] - tb[0]) + 48
            draw.rounded_rectangle([cx - tw / 2, cy + 188, cx + tw / 2, cy + 244], radius=28, fill=(*accent, 42), outline=(*accent, 210), width=2)
            draw.text((cx - (tb[2] - tb[0]) / 2, cy + 199), trend, font=fonts["badge"], fill=(*accent, 255))

    elif chart_type == "cards" and data:
        n = min(4, len(data))
        gap = 24
        ch = int((inner_h - gap * (n - 1)) / max(1, n))
        for i, item in enumerate(data[:n]):
            p = _ease_out_cubic((local_t - 0.1 - i * 0.14) / 0.65)
            slide_x = int((1.0 - p) * 60)
            y1 = inner_top + i * (ch + gap)
            y2 = y1 + ch
            color = hex_to_rgb(item.get("color"), DEFAULT_CHART_COLORS[i % len(DEFAULT_CHART_COLORS)])
            draw.rounded_rectangle(
                [inner_left + slide_x, y1, inner_right + slide_x, y2],
                radius=24,
                fill=(30, 42, 72, int(235 * p)),
                outline=(*color, int(190 * p)),
                width=2,
            )
            # Color pill on left
            draw.rounded_rectangle(
                [inner_left + slide_x + 22, y1 + 22, inner_left + slide_x + 34, y2 - 22],
                radius=6,
                fill=(*color, int(255 * p)),
            )
            item_label = str(item.get("label", ""))
            item_val = str(item.get("value", ""))
            draw.text(
                (inner_left + slide_x + 56, y1 + max(18, (ch - 78) // 2)),
                item_label,
                font=fonts["label_bold"],
                fill=(*PALETTE["text_primary"], int(255 * p)),
            )
            if item_val:
                draw.text(
                    (inner_left + slide_x + 56, y1 + max(60, (ch + 2) // 2)),
                    item_val,
                    font=fonts["small"],
                    fill=(*PALETTE["text_secondary"], int(240 * p)),
                )
    else:
        # Hero / Hook / Outro centerpiece
        cx = (inner_left + inner_right) // 2
        cy = (inner_top + inner_bottom) // 2
        scale = _ease_out_back(min(1.0, local_t / 0.7))
        for rr, aa in ((260, 16), (195, 24), (130, 34)):
            r_eff = int(rr * (0.85 + 0.15 * scale))
            draw.ellipse([cx - r_eff, cy - r_eff, cx + r_eff, cy + r_eff], outline=(*accent, aa), width=4)
        hero_text = str(raw.get("highlight") or raw.get("metric_value") or raw.get("title") or "").strip()
        hero_lines = _wrap_text_pixels(draw, hero_text, fonts["title"], inner_w - 60)[:3]
        total_h = len(hero_lines) * 82
        hy = cy - total_h // 2
        for line in hero_lines:
            hb = draw.textbbox((0, 0), line, font=fonts["title"])
            draw.text((cx - (hb[2] - hb[0]) / 2, hy), line, font=fonts["title"], fill=PALETTE["text_primary"])
            hy += 82

    # Active Thai subtitle box near bottom (above Shorts/Reels UI safe zone)
    active_cue_text = ""
    for cue in scene.cues:
        if cue.start <= global_t <= cue.end:
            active_cue_text = cue.text
            break
    if not active_cue_text and scene.narration:
        active_cue_text = scene.cues[-1].text if scene.cues else scene.narration[:40]

    if active_cue_text:
        sub_box_y1 = 1498
        sub_box_y2 = 1692
        draw.rounded_rectangle(
            [bar_margin, sub_box_y1, width - bar_margin, sub_box_y2],
            radius=28,
            fill=(10, 16, 32, 232),
            outline=(*accent, 145),
            width=2,
        )
        sub_lines = _wrap_text_pixels(draw, active_cue_text, fonts["caption"], width - bar_margin * 2 - 70)[:2]
        line_h = 62
        sy = sub_box_y1 + ((sub_box_y2 - sub_box_y1) - line_h * len(sub_lines)) // 2 - 4
        for line in sub_lines:
            lb = draw.textbbox((0, 0), line, font=fonts["caption"])
            draw.text(((width - (lb[2] - lb[0])) / 2, sy), line, font=fonts["caption"], fill=(255, 255, 255, 255))
            sy += line_h

    # Footer / channel watermark
    footer_text = channel_name or "DATA EXPLAINER • 9:16 SHORTS"
    fb = draw.textbbox((0, 0), footer_text, font=fonts["small"])
    draw.text(((width - (fb[2] - fb[0])) / 2, 1742), footer_text, font=fonts["small"], fill=PALETTE["text_muted"])

    return Image.alpha_composite(frame, overlay).convert("RGB")


def build_auto_render_video(
    meta: dict[str, Any],
    output_mp4: str | Path,
    *,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    tts_voice: str = "th-TH-NiwatNeural",
    tts_rate: str = "+0%",
    tts_pitch: str = "+0Hz",
    tts_volume: str = "+0%",
    font_path: str | None = None,
    scene_gap_sec: float = 0.18,
    work_dir: str | Path | None = None,
) -> dict[str, Any]:
    """สร้างวิดีโอ 9:16 สไตล์ 2D Motion Infographic จากสคริปต์แบ่งฉาก (scenes)."""
    scenes_raw = meta.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise ValueError("โหมด auto_render ต้องมีฟิลด์ 'scenes' เป็นรายการอย่างน้อย 1 ฉากในไฟล์ .json")

    out_video = Path(output_mp4)
    out_video.parent.mkdir(parents=True, exist_ok=True)
    resolved_font = find_thai_font(font_path or meta.get("font_path"))
    if resolved_font:
        LOGGER.info("ใช้ฟอนต์ภาษาไทย: %s", resolved_font)
    else:
        LOGGER.warning("ไม่พบฟอนต์ภาษาไทยในระบบ — ตัวอักษรไทยอาจแสดงผลไม่ถูกต้อง")

    fonts = {
        "hero_xl": _load_font(resolved_font, 132),
        "hero": _load_font(resolved_font, 108),
        "title": _load_font(resolved_font, 62),
        "subtitle": _load_font(resolved_font, 36),
        "caption": _load_font(resolved_font, 46),
        "label_bold": _load_font(resolved_font, 38),
        "label": _load_font(resolved_font, 34),
        "badge": _load_font(resolved_font, 28),
        "small_bold": _load_font(resolved_font, 28),
        "small": _load_font(resolved_font, 26),
    }

    voice = str(meta.get("tts_voice") or tts_voice)
    channel_name = str(meta.get("channel_name") or "").strip()

    if work_dir is not None:
        Path(work_dir).mkdir(parents=True, exist_ok=True)
    temp_ctx = tempfile.TemporaryDirectory(prefix="autopost_render_", dir=work_dir)
    with temp_ctx as tmp_str:
        tmp = Path(tmp_str)
        scene_plans: list[ScenePlan] = []
        audio_segments: list[Path] = []
        all_cues: list[SubtitleCue] = []
        cursor = 0.0

        # 1) สร้างเสียงพากย์ทีละฉากด้วย edge-tts และคำนวณเวลาแต่ละฉากให้ตรงกับเสียงจริง
        for idx, raw_scene in enumerate(scenes_raw):
            narration = str(raw_scene.get("narration") or "").strip()
            min_dur = float(raw_scene.get("duration") or raw_scene.get("min_duration") or 2.5)
            scene_audio_path: Path | None = None
            scene_cues: list[SubtitleCue] = []

            if narration:
                mp3_path = tmp / f"scene_{idx:02d}.mp3"
                LOGGER.info("Scene %d/%d: สร้างเสียงพากย์ไทย (%d chars)", idx + 1, len(scenes_raw), len(narration))
                scene_audio_path, raw_cues = synthesize_tts(
                    narration,
                    mp3_path,
                    voice=voice,
                    rate=str(raw_scene.get("tts_rate") or tts_rate),
                    pitch=tts_pitch,
                    volume=tts_volume,
                )
                audio_dur = probe_duration(scene_audio_path)
                scene_dur = max(audio_dur + scene_gap_sec, min_dur)
                if raw_cues:
                    scene_cues = [
                        SubtitleCue(start=cursor + c.start, end=cursor + c.end, text=c.text)
                        for c in raw_cues
                    ]
                else:
                    scene_cues = build_proportional_cues(narration, audio_dur, offset=cursor)

                # เติมช่องว่างความเงียบให้เสียงยาวเท่ากับ scene_dur พอดี
                audio_segments.append(scene_audio_path)
                pad_dur = scene_dur - audio_dur
                if pad_dur > 0.04:
                    pad_path = tmp / f"scene_{idx:02d}_pad.m4a"
                    generate_silence(pad_path, pad_dur)
                    audio_segments.append(pad_path)
            else:
                audio_dur = 0.0
                scene_dur = max(1.5, min_dur)
                sil_path = tmp / f"scene_{idx:02d}_sil.m4a"
                generate_silence(sil_path, scene_dur)
                audio_segments.append(sil_path)

            all_cues.extend(scene_cues)
            scene_plans.append(
                ScenePlan(
                    index=idx,
                    raw=raw_scene,
                    narration=narration,
                    audio_path=scene_audio_path,
                    audio_duration=audio_dur,
                    start_time=cursor,
                    duration=scene_dur,
                    cues=scene_cues,
                )
            )
            cursor += scene_dur

        total_duration = cursor
        master_audio = tmp / "master_audio.m4a"
        concat_audio_files(audio_segments, master_audio)

        # บันทึกไฟล์ซับไตเติล .srt และ .ass คู่กัน
        srt_path = out_video.with_suffix(".srt")
        write_srt(all_cues, srt_path)

        # 2) เรนเดอร์เฟรม Pillow แล้ว pipe เข้า FFmpeg stdin โดยตรง
        ffmpeg_bin = require_binary("ffmpeg")
        cmd = [
            ffmpeg_bin,
            "-y",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-i",
            str(master_audio),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_video),
        ]
        LOGGER.info(
            "เรนเดอร์วิดีโอ auto_render: %dx%d @ %dfps ความยาว %.2fs (%d scenes)",
            width,
            height,
            fps,
            total_duration,
            len(scene_plans),
        )
        base_bg = _create_base_background(width, height)
        total_frames = max(1, int(round(total_duration * fps)))

        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        try:
            scene_idx = 0
            for f_idx in range(total_frames):
                global_t = f_idx / fps
                while scene_idx < len(scene_plans) - 1 and global_t >= scene_plans[scene_idx].end_time:
                    scene_idx += 1
                sc = scene_plans[scene_idx]
                local_t = max(0.0, global_t - sc.start_time)
                frame = _render_scene_frame(
                    base_bg,
                    sc,
                    total_scenes=len(scene_plans),
                    local_t=local_t,
                    global_t=global_t,
                    total_duration=total_duration,
                    fonts=fonts,
                    channel_name=channel_name,
                )
                proc.stdin.write(frame.tobytes())
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()

        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"FFmpeg encode ล้มเหลว (exit={ret}): {stderr_bytes.decode('utf-8', errors='replace')[-1000:]}")

        full_narration = " ".join(sp.narration for sp in scene_plans if sp.narration).strip()
        return {
            "video_path": out_video,
            "subtitle_path": srt_path if all_cues else None,
            "duration_sec": round(total_duration, 2),
            "build_mode": "auto_render",
            "narration": full_narration,
            "scene_timings": [
                {
                    "index": sp.index,
                    "title": sp.raw.get("title", ""),
                    "start_time": round(sp.start_time, 2),
                    "duration": round(sp.duration, 2),
                    "audio_duration": round(sp.audio_duration, 2),
                }
                for sp in scene_plans
            ],
        }


# ==============================================================================
# EXPORT & CLI
# ==============================================================================

def build_output_metadata(
    source_meta: dict[str, Any],
    build_result: dict[str, Any],
    *,
    config: AppConfig,
) -> dict[str, Any]:
    """สร้างไฟล์ <name>.json ปลายทางที่พร้อมเข้าคิว autopost (main.py)."""
    hashtags = list(source_meta.get("hashtags") or [])
    if config.youtube_auto_shorts_tag and not any(str(h).lower() == "#shorts" for h in hashtags):
        hashtags.append("#Shorts")

    output_meta: dict[str, Any] = {
        "title": str(source_meta.get("title") or "Untitled Short").strip(),
        "description": str(source_meta.get("description") or "").strip(),
        "tags": list(source_meta.get("tags") or []),
        "hashtags": hashtags,
        "category_id": str(source_meta.get("category_id") or config.youtube_category_id),
        "privacy_status": str(source_meta.get("privacy_status") or config.youtube_default_privacy),
        "made_for_kids": bool(source_meta.get("made_for_kids", config.youtube_made_for_kids)),
        "platforms": source_meta.get("platforms") or config.default_platforms,
        "fb_mode": str(source_meta.get("fb_mode") or config.fb_default_mode),
        "schedule_time": source_meta.get("schedule_time"),
        "narration": build_result.get("narration", source_meta.get("narration", "")),
        "duration_sec": build_result.get("duration_sec"),
        "build_mode": build_result.get("build_mode"),
    }
    if "scene_timings" in build_result:
        output_meta["scene_timings"] = build_result["scene_timings"]
    return output_meta


def build_video_package(
    mode: str,
    meta_path: str | Path,
    *,
    output_dir: str | Path | None = None,
    output_name: str | None = None,
    clips: list[str | Path] | None = None,
    audio_path: str | Path | None = None,
    crossfade: float = 0.35,
    fit_mode: str = "cover",
    voice: str | None = None,
    target_duration: float | None = None,
    upload_gdrive: bool = False,
    config: AppConfig | None = None,
    drive_client: DriveQueueClient | None = None,
) -> dict[str, Any]:
    """Pipeline หลัก: สร้างคู่ไฟล์ <name>.mp4 + <name>.json และอัปโหลดเข้า Drive เมื่อเลือก."""
    cfg = config or load_config()
    src_meta_path = Path(meta_path)
    if not src_meta_path.is_file():
        raise FileNotFoundError(f"ไม่พบไฟล์อินพุต JSON: {src_meta_path}")
    source_meta = json.loads(src_meta_path.read_text(encoding="utf-8"))
    if not isinstance(source_meta, dict):
        raise ValueError("ไฟล์อินพุต JSON ต้องเป็น object")

    stem = (output_name or source_meta.get("output_name") or src_meta_path.stem).strip()
    out_dir = Path(output_dir) if output_dir else cfg.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = out_dir / f"{stem}.mp4"
    out_json = out_dir / f"{stem}.json"

    effective_voice = voice or str(source_meta.get("tts_voice") or cfg.tts_voice)
    normalized_mode = mode.strip().lower()

    if normalized_mode == "stitch":
        clip_list = list(clips or source_meta.get("clips") or [])
        resolved_clips: list[Path] = []
        for raw_clip in clip_list:
            cp = Path(raw_clip)
            if not cp.is_absolute() and not cp.exists():
                cp = src_meta_path.parent / raw_clip
            resolved_clips.append(cp)

        result = build_stitch_video(
            resolved_clips,
            source_meta,
            out_mp4,
            width=cfg.video_width,
            height=cfg.video_height,
            fps=cfg.video_fps,
            crossfade=float(source_meta.get("crossfade", crossfade)),
            audio_path=audio_path,
            tts_voice=effective_voice,
            tts_rate=cfg.tts_rate,
            tts_pitch=cfg.tts_pitch,
            tts_volume=cfg.tts_volume,
            fit_mode=fit_mode,
            font_path=cfg.thai_font_path or None,
            work_dir=cfg.tmp_dir,
            target_duration=target_duration,
        )
    elif normalized_mode == "auto_render":
        result = build_auto_render_video(
            source_meta,
            out_mp4,
            width=cfg.video_width,
            height=cfg.video_height,
            fps=cfg.video_fps,
            tts_voice=effective_voice,
            tts_rate=cfg.tts_rate,
            tts_pitch=cfg.tts_pitch,
            tts_volume=cfg.tts_volume,
            font_path=cfg.thai_font_path or None,
            work_dir=cfg.tmp_dir,
        )
    else:
        raise ValueError(f"ไม่รองรับโหมด '{mode}' (ใช้ได้เฉพาะ stitch หรือ auto_render)")

    out_meta_data = build_output_metadata(source_meta, result, config=cfg)
    out_json.write_text(json.dumps(out_meta_data, ensure_ascii=False, indent=2), encoding="utf-8")
    LOGGER.info("ส่งออกสำเร็จ: %s และ %s (%.2fs)", out_mp4, out_json, result["duration_sec"])

    uploaded: dict[str, Any] | None = None
    if upload_gdrive:
        client = drive_client or DriveQueueClient.from_config(cfg)
        uploaded = client.upload_pair(out_mp4, out_json, folder_id=cfg.gdrive_queue_folder_id)
        LOGGER.info(
            "อัปโหลดเข้า Google Drive สำเร็จ: mp4_id=%s json_id=%s",
            uploaded["video"].file_id,
            uploaded["meta"].file_id,
        )

    return {
        "video_path": out_mp4,
        "meta_path": out_json,
        "subtitle_path": result.get("subtitle_path"),
        "duration_sec": result["duration_sec"],
        "build_mode": result["build_mode"],
        "metadata": out_meta_data,
        "gdrive_uploaded": uploaded,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="สร้างวิดีโอสั้นแนวตั้ง 9:16 (~30 วินาที) โหมด stitch หรือ auto_render"
    )
    parser.add_argument(
        "--mode",
        choices=["stitch", "auto_render"],
        required=True,
        help="โหมดสร้างวิดีโอ: stitch (ต่อคลิปย่อย) หรือ auto_render (2D Motion Infographic)",
    )
    parser.add_argument(
        "--meta",
        required=True,
        help="ไฟล์ .json ต้นทาง (มี narration/clips สำหรับ stitch หรือ scenes สำหรับ auto_render)",
    )
    parser.add_argument(
        "--clips",
        nargs="*",
        default=None,
        help="รายชื่อไฟล์คลิปย่อยสำหรับโหมด stitch (หากไม่ระบุจะอ่านจากฟิลด์ clips ใน .json)",
    )
    parser.add_argument("--audio", default=None, help="ไฟล์เสียงพากย์แนบสำหรับโหมด stitch")
    parser.add_argument("--crossfade", type=float, default=0.35, help="ความยาว crossfade (วินาที)")
    parser.add_argument(
        "--fit-mode",
        choices=["cover", "contain"],
        default="cover",
        help="การปรับคลิปให้เป็น 9:16: cover (ครอปเต็มจอ) หรือ contain (เติมขอบ)",
    )
    parser.add_argument("--voice", default=None, help="เสียง edge-tts เช่น th-TH-NiwatNeural")
    parser.add_argument("--target-duration", type=float, default=None, help="จำกัดความยาววิดีโอ (วินาที)")
    parser.add_argument("--output-dir", default=None, help="โฟลเดอร์ปลายทางสำหรับคู่ไฟล์ .mp4/.json")
    parser.add_argument("--name", default=None, help="ชื่อไฟล์ปลายทาง (ไม่ใส่นามสกุล)")
    parser.add_argument(
        "--upload-gdrive",
        action="store_true",
        help="อัปโหลดคู่ไฟล์ <name>.mp4 + <name>.json เข้า GDRIVE_QUEUE_FOLDER_ID ทันที",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    cfg = load_config()
    setup_logging(cfg.log_level, cfg.log_dir / "video_builder.log")
    args = parse_args(argv)

    package = build_video_package(
        args.mode,
        args.meta,
        output_dir=args.output_dir,
        output_name=args.name,
        clips=args.clips,
        audio_path=args.audio,
        crossfade=args.crossfade,
        fit_mode=args.fit_mode,
        voice=args.voice,
        target_duration=args.target_duration,
        upload_gdrive=args.upload_gdrive,
        config=cfg,
    )
    print(f"สร้างเสร็จแล้ว: {package['video_path']} ({package['duration_sec']}s)")
    print(f"Metadata JSON: {package['meta_path']}")
    if package.get("gdrive_uploaded"):
        print(
            "อัปโหลดเข้า Google Drive เรียบร้อย "
            f"(video_id={package['gdrive_uploaded']['video'].file_id})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

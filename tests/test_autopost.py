"""ชุด Unit Tests แบบ offline สำหรับระบบผลิตและโพสต์วิดีโอสั้น 9:16."""

from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from googleapiclient.errors import HttpError
import httplib2
import requests

import cloud_job_runner
import config
import drive_client
import facebook_uploader
import get_yt_token
import main as main_mod
import video_builder
import youtube_uploader


def _make_response(status_code: int, body: dict | str) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status_code
    if isinstance(body, dict):
        resp._content = json.dumps(body).encode("utf-8")
        resp.headers["Content-Type"] = "application/json"
    else:
        resp._content = body.encode("utf-8")
    return resp


def _make_http_error(status: int, reason: str = "internalError", message: str = "boom") -> HttpError:
    resp = httplib2.Response({"status": str(status)})
    content = json.dumps({"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}).encode("utf-8")
    return HttpError(resp, content)


class TestConfig(unittest.TestCase):
    def test_placeholder_detection(self) -> None:
        self.assertTrue(config.is_placeholder(None))
        self.assertTrue(config.is_placeholder(""))
        self.assertTrue(config.is_placeholder("   "))
        self.assertTrue(config.is_placeholder("your_facebook_page_id"))
        self.assertTrue(config.is_placeholder("YOUR_TOKEN_HERE"))
        self.assertTrue(config.is_placeholder("<FOLDER_ID>"))
        self.assertTrue(config.is_placeholder("TODO_fill_this"))
        self.assertFalse(config.is_placeholder("1234567890"))
        self.assertFalse(config.is_placeholder("1AbCdEfGhIjKlMnOp"))

    def test_load_env_and_clean_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "SOURCE_MODE=gdrive\n"
                "FB_PAGE_ID=your_page_id\n"
                "YOUTUBE_CATEGORY_ID=28\n"
                "GDRIVE_QUEUE_FOLDER_ID=real_folder_123\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = config.load_config(env_path=env_file, override=True)
                self.assertEqual(cfg.source_mode, "gdrive")
                self.assertEqual(cfg.fb_page_id, "")
                self.assertEqual(cfg.youtube_category_id, "28")
                self.assertEqual(cfg.gdrive_queue_folder_id, "real_folder_123")
                self.assertIn("FB_PAGE_ID", cfg.missing_facebook_vars())

    def test_history_and_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hist_path = tmp_path / "logs" / "post_history.jsonl"
            reg_path = tmp_path / "state" / "posted_registry.json"

            config.append_post_history({"title": "ทดสอบภาษาไทย", "status": "success"}, hist_path)
            lines = hist_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["title"], "ทดสอบภาษาไทย")

            reg = config.PostedRegistry(reg_path)
            key = "gdrive:vid123"
            self.assertFalse(reg.is_posted(key))
            reg.mark_platform(key, "youtube", "success", result_id="yt1")
            self.assertTrue(reg.is_posted(key, "youtube"))
            self.assertFalse(reg.is_posted(key, "facebook"))
            self.assertEqual(reg.pending_platforms(key, ["youtube", "facebook"]), ["facebook"])

            reg.mark_platform(key, "facebook", "success", result_id="fb1")
            reg.mark_completed(key, required_platforms=["youtube", "facebook"])
            self.assertTrue(reg.is_posted(key))

            # Reload from disk
            reg2 = config.PostedRegistry(reg_path)
            self.assertTrue(reg2.is_posted(key))


class TestFacebookUploader(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.video = Path(self.tmp.name) / "sample.mp4"
        self.video.write_bytes(b"0123456789" * 10)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_upload_reel_3_steps(self) -> None:
        session = MagicMock()
        session.request.side_effect = [
            _make_response(200, {"video_id": "reel_99", "upload_url": "https://rupload.facebook.com/video-upload/v22.0/reel_99"}),
            _make_response(200, {"success": True}),
            _make_response(200, {"success": True, "post_id": "page_99"}),
        ]
        uploader = facebook_uploader.FacebookUploader("12345", "valid_token", session=session)
        res = uploader.upload_reel(self.video, description="คลิปทดสอบ", hashtags=["Shorts", "#AI"])

        self.assertEqual(res["mode"], "reels")
        self.assertEqual(res["video_id"], "reel_99")
        self.assertEqual(res["post_id"], "page_99")
        self.assertEqual(session.request.call_count, 3)

        # Verify step 2 hit rupload.facebook.com
        step2_call = session.request.call_args_list[1]
        self.assertIn("rupload.facebook.com", step2_call.args[1])
        self.assertEqual(step2_call.kwargs["headers"]["Authorization"], "OAuth valid_token")
        self.assertEqual(step2_call.kwargs["headers"]["offset"], "0")

        # Verify step 3 finish payload includes hashtags
        step3_data = session.request.call_args_list[2].kwargs["data"]
        self.assertEqual(step3_data["upload_phase"], "finish")
        self.assertIn("#Shorts", step3_data["description"])
        self.assertIn("#AI", step3_data["description"])

    def test_upload_video_3_steps_chunked(self) -> None:
        session = MagicMock()
        session.request.side_effect = [
            _make_response(200, {"upload_session_id": "sess_1", "video_id": "vid_1", "start_offset": "0", "end_offset": "50"}),
            _make_response(200, {"start_offset": "50", "end_offset": "100"}),
            _make_response(200, {"start_offset": "100", "end_offset": "100"}),
            _make_response(200, {"success": True, "post_id": "post_1"}),
        ]
        uploader = facebook_uploader.FacebookUploader("12345", "valid_token", session=session)
        res = uploader.upload_video(self.video, title="วิดีโอทดสอบ", description="คำอธิบาย")

        self.assertEqual(res["mode"], "video")
        self.assertEqual(res["video_id"], "vid_1")
        self.assertEqual(session.request.call_count, 4)

    def test_error_classification_auth_permission_ratelimit(self) -> None:
        # Expired token (code 190)
        s_auth = MagicMock()
        s_auth.request.return_value = _make_response(400, {"error": {"code": 190, "message": "Token expired", "type": "OAuthException"}})
        fb_auth = facebook_uploader.FacebookUploader("12345", "expired", session=s_auth)
        with self.assertRaises(facebook_uploader.FacebookAuthError):
            fb_auth.upload_reel(self.video)

        # Insufficient permission (code 200)
        s_perm = MagicMock()
        s_perm.request.return_value = _make_response(403, {"error": {"code": 200, "message": "Permissions error"}})
        fb_perm = facebook_uploader.FacebookUploader("12345", "tok", session=s_perm)
        with self.assertRaises(facebook_uploader.FacebookPermissionError):
            fb_perm.upload_reel(self.video)

        # Rate limit (code 17 / HTTP 429)
        s_rate = MagicMock()
        s_rate.request.return_value = _make_response(429, {"error": {"code": 17, "message": "Rate limit hit"}})
        fb_rate = facebook_uploader.FacebookUploader("12345", "tok", max_retries=1, session=s_rate)
        with self.assertRaises(facebook_uploader.FacebookRateLimitError):
            fb_rate.upload_reel(self.video)


class TestYouTubeUploaderAndToken(unittest.TestCase):
    def test_metadata_auto_shorts_and_publish_at(self) -> None:
        body = youtube_uploader.build_youtube_metadata(
            title="สรุปข้อมูล AI ปี 2027",
            description="คำอธิบายคลิป",
            tags=["AI", "Data"],
            hashtags=["#Tech", "DataExplainer"],
            category_id="28",
            privacy_status="public",
            made_for_kids=False,
            publish_at="2027-01-10T10:00:00+07:00",
            auto_shorts_tag=True,
        )
        self.assertIn("#Shorts", body["snippet"]["title"])
        self.assertIn("#Tech", body["snippet"]["description"])
        self.assertIn("#Shorts", body["snippet"]["description"])
        self.assertEqual(body["snippet"]["categoryId"], "28")
        self.assertFalse(body["status"]["selfDeclaredMadeForKids"])
        # publishAt requires privacyStatus = private
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertEqual(body["status"]["publishAt"], "2027-01-10T03:00:00Z")

    def test_resumable_upload_with_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "short.mp4"
            video.write_bytes(b"fake_mp4")

            fake_status = MagicMock()
            fake_status.progress.return_value = 0.5
            fake_request = MagicMock()
            fake_request.next_chunk.side_effect = [
                _make_http_error(503, "backendError", "temporary"),
                (fake_status, None),
                (None, {"id": "yt_abc123"}),
            ]
            fake_service = MagicMock()
            fake_service.videos.return_value.insert.return_value = fake_request

            uploader = youtube_uploader.YouTubeUploader(
                "cid", "csec", "rtok", service=fake_service, max_retries=3
            )
            with patch("youtube_uploader.time.sleep", return_value=None):
                res = uploader.upload_short(video, title="ทดสอบ", description="รายละเอียด")

            self.assertEqual(res["video_id"], "yt_abc123")
            self.assertEqual(res["url"], "https://www.youtube.com/shorts/yt_abc123")
            self.assertEqual(fake_request.next_chunk.call_count, 3)

    def test_get_yt_token_scopes(self) -> None:
        both = get_yt_token.resolve_scopes()
        self.assertIn(get_yt_token.YOUTUBE_SCOPE, both)
        self.assertIn(get_yt_token.DRIVE_SCOPE, both)
        self.assertEqual(get_yt_token.resolve_scopes(youtube_only=True), [get_yt_token.YOUTUBE_SCOPE])
        self.assertEqual(get_yt_token.resolve_scopes(drive_only=True), [get_yt_token.DRIVE_SCOPE])
        with self.assertRaises(ValueError):
            get_yt_token.resolve_scopes(youtube_only=True, drive_only=True)


class TestDriveClient(unittest.TestCase):
    def test_list_queue_pairs_pagination_and_shared_drives(self) -> None:
        service = MagicMock()
        list_mock = service.files.return_value.list
        list_mock.return_value.execute.side_effect = [
            {
                "nextPageToken": "page2",
                "files": [
                    {"id": "v1", "name": "clip_a.mp4", "mimeType": "video/mp4", "parents": ["q_folder"], "createdTime": "2027-01-01T00:00:00Z"},
                    {"id": "orphan", "name": "alone.mp4", "mimeType": "video/mp4", "parents": ["q_folder"]},
                ],
            },
            {
                "files": [
                    {"id": "m1", "name": "clip_a.json", "mimeType": "application/json", "parents": ["q_folder"]},
                ],
            },
        ]
        client = drive_client.DriveQueueClient(
            queue_folder_id="q_folder",
            posted_folder_id="p_folder",
            service=service,
        )
        pairs = client.list_queue_pairs()
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].stem, "clip_a")
        self.assertEqual(pairs[0].registry_key, "gdrive:v1")

        # Verify Shared Drives flags were passed
        call_kwargs = list_mock.call_args_list[0].kwargs
        self.assertTrue(call_kwargs["supportsAllDrives"])
        self.assertTrue(call_kwargs["includeItemsFromAllDrives"])

    def test_upload_pair_and_move_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "video1.mp4"
            meta = Path(tmp) / "video1.json"
            mp4.write_bytes(b"mp4data")
            meta.write_text('{"title": "test"}', encoding="utf-8")

            service = MagicMock()
            service.files.return_value.create.return_value.execute.side_effect = [
                {"id": "up_mp4", "name": "video1.mp4", "mimeType": "video/mp4", "parents": ["q_folder"]},
                {"id": "up_json", "name": "video1.json", "mimeType": "application/json", "parents": ["q_folder"]},
            ]
            service.files.return_value.update.return_value.execute.side_effect = [
                {"id": "up_mp4", "parents": ["p_folder"]},
                {"id": "up_json", "parents": ["p_folder"]},
            ]

            client = drive_client.DriveQueueClient(
                queue_folder_id="q_folder",
                posted_folder_id="p_folder",
                service=service,
            )
            uploaded = client.upload_pair(mp4, meta)
            self.assertEqual(uploaded["video"].file_id, "up_mp4")
            self.assertEqual(uploaded["meta"].file_id, "up_json")

            item = drive_client.DriveQueueItem(
                stem="video1",
                video=uploaded["video"],
                meta=uploaded["meta"],
            )
            client.move_pair_to_posted(item)
            self.assertEqual(service.files.return_value.update.call_count, 2)

    def test_parse_service_account_base64_json(self) -> None:
        fake_sa = {"type": "service_account", "project_id": "demo", "client_email": "bot@demo.iam.gserviceaccount.com"}
        encoded = base64.b64encode(json.dumps(fake_sa).encode("utf-8")).decode("utf-8")
        parsed = drive_client._parse_service_account_json(encoded)
        self.assertEqual(parsed["project_id"], "demo")


class TestVideoBuilder(unittest.TestCase):
    def test_subtitle_helpers_thai(self) -> None:
        text = "รู้ไหมครับว่าในปี 2027 การใช้งานเอไอเติบโตเร็วมากจริงๆ เลยครับทุกคน"
        cues = video_builder.build_proportional_cues(text, 10.0)
        self.assertGreaterEqual(len(cues), 2)
        self.assertAlmostEqual(cues[0].start, 0.0, places=2)
        self.assertAlmostEqual(cues[-1].end, 10.0, places=2)

        with tempfile.TemporaryDirectory() as tmp:
            srt = video_builder.write_srt(cues, Path(tmp) / "sub.srt")
            ass = video_builder.write_ass(cues, Path(tmp) / "sub.ass")
            self.assertIn("-->", srt.read_text(encoding="utf-8"))
            self.assertIn("Dialogue:", ass.read_text(encoding="utf-8"))

    def test_stitch_mode_mocked_and_upload_gdrive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            clip1 = tmp_path / "clip1.mp4"
            clip2 = tmp_path / "clip2.mp4"
            clip1.write_bytes(b"clip1")
            clip2.write_bytes(b"clip2")
            meta_file = tmp_path / "stitch_job.json"
            meta_file.write_text(
                json.dumps(
                    {
                        "output_name": "my_stitch_video",
                        "title": "ทดสอบต่อคลิป",
                        "description": "คำอธิบาย",
                        "hashtags": ["#AI"],
                        "clips": [str(clip1), str(clip2)],
                        "narration": "สวัสดีครับ นี่คือเสียงพากย์ทดสอบโหมดต่อคลิป",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            def fake_run_ffmpeg(args: list[str], check: bool = True):
                # Touch output file (last argument)
                Path(args[-1]).write_bytes(b"rendered_mp4")
                return MagicMock(returncode=0)

            def fake_tts(text: str, out_audio: Path, **kwargs):
                out_audio.write_bytes(b"fake_mp3")
                return out_audio, [video_builder.SubtitleCue(0.0, 4.0, text[:20])]

            fake_drive = MagicMock()
            fake_drive.upload_pair.return_value = {
                "video": drive_client.DriveFileInfo(file_id="gd_v1", name="my_stitch_video.mp4"),
                "meta": drive_client.DriveFileInfo(file_id="gd_m1", name="my_stitch_video.json"),
            }

            cfg = config.AppConfig(
                output_dir=tmp_path / "out",
                tmp_dir=tmp_path / "tmp",
                log_dir=tmp_path / "logs",
                state_dir=tmp_path / "state",
                post_history_file=tmp_path / "logs" / "h.jsonl",
                posted_registry_file=tmp_path / "state" / "r.json",
                gdrive_queue_folder_id="queue_123",
            )

            with (
                patch.object(video_builder, "has_audio_stream", return_value=True),
                patch.object(video_builder, "probe_duration", return_value=5.0),
                patch.object(video_builder, "run_ffmpeg", side_effect=fake_run_ffmpeg),
                patch.object(video_builder, "synthesize_tts", side_effect=fake_tts),
            ):
                pkg = video_builder.build_video_package(
                    "stitch",
                    meta_file,
                    output_dir=cfg.output_dir,
                    upload_gdrive=True,
                    config=cfg,
                    drive_client=fake_drive,
                )

            self.assertTrue(pkg["video_path"].is_file())
            self.assertTrue(pkg["meta_path"].is_file())
            saved_meta = json.loads(pkg["meta_path"].read_text(encoding="utf-8"))
            self.assertIn("#Shorts", saved_meta["hashtags"])
            self.assertEqual(saved_meta["build_mode"], "stitch")
            fake_drive.upload_pair.assert_called_once()

    def test_auto_render_mode_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            meta_file = Path(__file__).resolve().parent.parent / "assets" / "examples" / "auto_render_example.json"

            captured_bytes = bytearray()

            class _CapturingPipe(io.BytesIO):
                def write(self, b):  # type: ignore[override]
                    captured_bytes.extend(b)
                    return len(b)

            fake_proc = MagicMock()
            fake_proc.stdin = _CapturingPipe()
            fake_proc.stderr = io.BytesIO(b"")
            fake_proc.wait.return_value = 0

            def fake_tts(text: str, out_audio: Path, **kwargs):
                out_audio.write_bytes(b"mp3")
                return out_audio, [video_builder.SubtitleCue(0.0, 2.0, text[:18])]

            def fake_run_ffmpeg(args: list[str], check: bool = True):
                Path(args[-1]).write_bytes(b"audio")
                return MagicMock(returncode=0)

            cfg = config.AppConfig(
                output_dir=tmp_path / "out",
                tmp_dir=tmp_path / "tmp",
                log_dir=tmp_path / "logs",
                state_dir=tmp_path / "state",
                post_history_file=tmp_path / "logs" / "h.jsonl",
                posted_registry_file=tmp_path / "state" / "r.json",
                video_width=360,
                video_height=640,
                video_fps=2,  # Low fps for fast unit test
            )

            with (
                patch.object(video_builder, "require_binary", return_value="/usr/bin/ffmpeg"),
                patch.object(video_builder, "synthesize_tts", side_effect=fake_tts),
                patch.object(video_builder, "probe_duration", return_value=1.0),
                patch.object(video_builder, "run_ffmpeg", side_effect=fake_run_ffmpeg),
                patch.object(video_builder.subprocess, "Popen", return_value=fake_proc),
            ):
                pkg = video_builder.build_video_package(
                    "auto_render",
                    meta_file,
                    output_dir=cfg.output_dir,
                    config=cfg,
                )

            self.assertEqual(pkg["build_mode"], "auto_render")
            self.assertTrue(pkg["meta_path"].is_file())
            self.assertGreater(len(captured_bytes), 0)
            saved_meta = json.loads(pkg["meta_path"].read_text(encoding="utf-8"))
            self.assertEqual(len(saved_meta["scene_timings"]), 4)


class TestMainController(unittest.TestCase):
    def _make_cfg(self, tmp_path: Path) -> config.AppConfig:
        cfg = config.AppConfig(
            source_mode="gdrive",
            tmp_dir=tmp_path / "tmp",
            log_dir=tmp_path / "logs",
            state_dir=tmp_path / "state",
            post_history_file=tmp_path / "logs" / "post_history.jsonl",
            posted_registry_file=tmp_path / "state" / "posted_registry.json",
            output_dir=tmp_path / "out",
            gdrive_queue_folder_id="q_id",
            gdrive_posted_folder_id="p_id",
        )
        cfg.ensure_directories()
        return cfg

    def _make_item(self, vid_id: str = "v100", meta_id: str = "m100", stem: str = "ep01") -> drive_client.DriveQueueItem:
        return drive_client.DriveQueueItem(
            stem=stem,
            video=drive_client.DriveFileInfo(file_id=vid_id, name=f"{stem}.mp4", parents=["q_id"]),
            meta=drive_client.DriveFileInfo(file_id=meta_id, name=f"{stem}.json", parents=["q_id"]),
        )

    def test_gdrive_dry_run_skips_mp4_download_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_cfg(Path(tmp))
            reg = config.PostedRegistry(cfg.posted_registry_file)
            item = self._make_item()

            fake_drive = MagicMock()
            def fake_download_json(fid, dest_path=None):
                data = {"title": "Dry Run Test", "platforms": "both"}
                if dest_path:
                    Path(dest_path).write_text(json.dumps(data), encoding="utf-8")
                return data
            fake_drive.download_json.side_effect = fake_download_json

            res = main_mod.process_gdrive_item(
                item,
                fake_drive,
                config=cfg,
                registry=reg,
                dry_run=True,
            )
            self.assertEqual(res["status"], "dry_run")
            self.assertFalse(res["downloaded_video"])
            fake_drive.download_file.assert_not_called()
            fake_drive.move_pair_to_posted.assert_not_called()
            self.assertEqual(list(cfg.tmp_dir.iterdir()), [])

    def test_gdrive_future_schedule_skips_mp4_download(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_cfg(Path(tmp))
            reg = config.PostedRegistry(cfg.posted_registry_file)
            item = self._make_item()
            future = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()

            fake_drive = MagicMock()
            fake_drive.download_json.return_value = {"title": "Future Post", "schedule_time": future}

            res = main_mod.process_gdrive_item(
                item,
                fake_drive,
                config=cfg,
                registry=reg,
            )
            self.assertEqual(res["status"], "skipped_not_due")
            fake_drive.download_file.assert_not_called()
            fake_drive.move_pair_to_posted.assert_not_called()

    def test_gdrive_partial_failure_does_not_move_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_cfg(Path(tmp))
            reg = config.PostedRegistry(cfg.posted_registry_file)
            item = self._make_item()

            fake_drive = MagicMock()
            fake_drive.download_json.return_value = {"title": "Partial Test", "platforms": "both"}
            def fake_dl_mp4(fid, dest):
                Path(dest).write_bytes(b"video_bytes")
                return Path(dest)
            fake_drive.download_file.side_effect = fake_dl_mp4

            fake_yt = MagicMock()
            fake_yt.upload_short.return_value = {"video_id": "yt1", "url": "https://youtu.be/yt1"}
            fake_fb = MagicMock()
            fake_fb.upload.side_effect = facebook_uploader.FacebookRateLimitError("rate limited")

            res = main_mod.process_gdrive_item(
                item,
                fake_drive,
                config=cfg,
                registry=reg,
                youtube_uploader=fake_yt,
                facebook_uploader=fake_fb,
            )
            self.assertEqual(res["status"], "partial_failed")
            self.assertFalse(res["moved"])
            fake_drive.move_pair_to_posted.assert_not_called()
            self.assertTrue(reg.is_posted(item.registry_key, "youtube"))
            self.assertFalse(reg.is_posted(item.registry_key, "facebook"))
            self.assertEqual(list(cfg.tmp_dir.iterdir()), [])

    def test_gdrive_full_success_moves_and_prevents_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_cfg(Path(tmp))
            reg = config.PostedRegistry(cfg.posted_registry_file)
            item = self._make_item()

            fake_drive = MagicMock()
            fake_drive.download_json.return_value = {"title": "Full Success", "platforms": "both"}
            fake_drive.download_file.side_effect = lambda fid, dest: (Path(dest).write_bytes(b"ok"), Path(dest))[1]

            fake_yt = MagicMock()
            fake_yt.upload_short.return_value = {"video_id": "yt_ok", "url": "https://youtube.com/shorts/yt_ok"}
            fake_fb = MagicMock()
            fake_fb.upload.return_value = {"video_id": "fb_ok", "url": "https://facebook.com/reel/fb_ok"}

            res = main_mod.process_gdrive_item(
                item,
                fake_drive,
                config=cfg,
                registry=reg,
                youtube_uploader=fake_yt,
                facebook_uploader=fake_fb,
            )
            self.assertEqual(res["status"], "success")
            self.assertTrue(res["moved"])
            fake_drive.move_pair_to_posted.assert_called_once_with(item, "p_id")
            self.assertEqual(list(cfg.tmp_dir.iterdir()), [])

            # Run again -> skipped_duplicate
            res2 = main_mod.process_gdrive_item(
                item,
                fake_drive,
                config=cfg,
                registry=reg,
                youtube_uploader=fake_yt,
                facebook_uploader=fake_fb,
            )
            self.assertEqual(res2["status"], "skipped_duplicate")


class TestCloudJobRunner(unittest.TestCase):
    def test_build_fallback_scenes_multiline(self) -> None:
        script = (
            "ฉาก 1: กาแฟดำช่วยเพิ่มโฟกัสได้จริง\n"
            "ฉาก 2: คาเฟอีนออกฤทธิ์ภายใน 20 นาที\n"
            "ฉาก 3: ดื่มพอดีวันละ 1-2 แก้วดีต่อสุขภาพ"
        )
        meta = cloud_job_runner.build_fallback_scenes(script, title_hint="ประโยชน์ของกาแฟดำ")
        self.assertEqual(meta["title"], "ประโยชน์ของกาแฟดำ")
        self.assertEqual(len(meta["scenes"]), 3)
        self.assertEqual(meta["scenes"][0]["badge"], "HOOK")
        self.assertEqual(meta["scenes"][-1]["badge"], "SUMMARY")
        self.assertIn("#Shorts", meta["hashtags"])

    def test_job_to_render_meta_gemini_fallback(self) -> None:
        cfg = config.AppConfig()
        job = {
            "job_id": "job_test_1",
            "input_mode": "topic",
            "title": "AI 2027",
            "script_text": "ทำคลิปสรุป AI ปี 2027 ให้คนทำงานเข้าใจง่าย",
            "hashtags": "#AI เทคโนโลยี",
            "platforms": "both",
            "fb_mode": "reels",
        }
        with patch.object(cloud_job_runner, "generate_scenes_with_gemini", side_effect=RuntimeError("quota")):
            meta = cloud_job_runner.job_to_render_meta(job, config=cfg, gemini_api_key="fake_key")
        self.assertEqual(meta["title"], "AI 2027")
        self.assertIn("#AI", meta["hashtags"])
        self.assertIn("#Shorts", meta["hashtags"])
        self.assertTrue(meta["scenes"])

    def test_run_cloud_job_posts_and_reports_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = config.AppConfig(
                tmp_dir=tmp_path / "tmp",
                log_dir=tmp_path / "logs",
                state_dir=tmp_path / "state",
                output_dir=tmp_path / "out",
                post_history_file=tmp_path / "logs" / "h.jsonl",
                posted_registry_file=tmp_path / "state" / "r.json",
            )
            cfg.ensure_directories()

            fake_apps = MagicMock()
            fake_apps.get_job.return_value = {
                "job_id": "job_99",
                "input_mode": "script",
                "title": "คลิปจากมือถือ",
                "script_text": "ประโยคแรก\nประโยคสอง\nประโยคสาม",
                "platforms": "both",
                "fb_mode": "reels",
                "dry_run": False,
            }

            fake_mp4 = tmp_path / "out" / "job_99.mp4"
            fake_meta = tmp_path / "out" / "job_99.json"
            fake_mp4.write_bytes(b"mp4")
            fake_meta.write_text('{"title": "คลิปจากมือถือ"}', encoding="utf-8")

            with (
                patch.object(
                    cloud_job_runner.video_builder,
                    "build_video_package",
                    return_value={"video_path": fake_mp4, "meta_path": fake_meta},
                ),
                patch.object(
                    cloud_job_runner.main_mod,
                    "process_local_item",
                    return_value={
                        "status": "success",
                        "results": {
                            "youtube": {"url": "https://youtube.com/shorts/abc"},
                            "facebook": {"url": "https://facebook.com/reel/xyz"},
                        },
                        "errors": {},
                    },
                ),
            ):
                res = cloud_job_runner.run_cloud_job(apps_client=fake_apps, config=cfg)

            self.assertEqual(res["status"], "POSTED")
            self.assertEqual(res["youtube_url"], "https://youtube.com/shorts/abc")
            self.assertEqual(res["facebook_url"], "https://facebook.com/reel/xyz")
            # Marked RUNNING first, then POSTED
            self.assertEqual(fake_apps.update_job.call_args_list[0].kwargs["status"], "RUNNING")
            self.assertEqual(fake_apps.update_job.call_args_list[1].kwargs["status"], "POSTED")


if __name__ == "__main__":
    unittest.main()

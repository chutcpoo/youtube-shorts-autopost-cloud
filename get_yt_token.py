"""สคริปต์ขอ Google OAuth2 Refresh Token สำหรับ YouTube Upload และ/หรือ Google Drive.

ค่าเริ่มต้นจะขอทั้ง 2 scopes พร้อมกันในครั้งเดียว:
- https://www.googleapis.com/auth/youtube.upload
- https://www.googleapis.com/auth/drive

ตัวอย่างการใช้งาน:
    python get_yt_token.py --client-secret client_secret.json
    python get_yt_token.py --youtube-only
    python get_yt_token.py --drive-only
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from google_auth_oauthlib.flow import InstalledAppFlow

from config import get_clean_env, load_env

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"


def resolve_scopes(*, youtube_only: bool = False, drive_only: bool = False) -> list[str]:
    """คืนรายการ OAuth2 scopes ตาม flag ที่เลือก."""
    if youtube_only and drive_only:
        raise ValueError("ไม่สามารถระบุ --youtube-only และ --drive-only พร้อมกันได้")
    if youtube_only:
        return [YOUTUBE_SCOPE]
    if drive_only:
        return [DRIVE_SCOPE]
    return [YOUTUBE_SCOPE, DRIVE_SCOPE]


def build_client_config(
    client_secret_file: str | Path | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> dict[str, Any]:
    """สร้าง dict สำหรับ InstalledAppFlow จากไฟล์ JSON หรือ Client ID/Secret."""
    if client_secret_file:
        path = Path(client_secret_file)
        if not path.is_file():
            raise FileNotFoundError(f"ไม่พบไฟล์ client secret JSON: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if "installed" in data or "web" in data:
            return data
        raise ValueError("ไฟล์ client secret JSON ต้องมีคีย์ 'installed' หรือ 'web'")

    cid = (client_id or get_clean_env("YOUTUBE_CLIENT_ID") or get_clean_env("GDRIVE_CLIENT_ID")).strip()
    csec = (
        client_secret
        or get_clean_env("YOUTUBE_CLIENT_SECRET")
        or get_clean_env("GDRIVE_CLIENT_SECRET")
    ).strip()
    if not cid or not csec:
        raise ValueError(
            "กรุณาระบุ --client-secret <path> หรือตั้งค่า YOUTUBE_CLIENT_ID และ YOUTUBE_CLIENT_SECRET ใน .env"
        )
    return {
        "installed": {
            "client_id": cid,
            "client_secret": csec,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def obtain_credentials(
    client_config: dict[str, Any],
    scopes: list[str],
    *,
    port: int = 0,
    open_browser: bool = True,
) -> Any:
    """เปิดขั้นตอน OAuth2 เพื่อขอ Refresh Token (prompt=consent, access_type=offline)."""
    flow = InstalledAppFlow.from_client_config(client_config, scopes=scopes)
    return flow.run_local_server(
        port=port,
        access_type="offline",
        prompt="consent",
        open_browser=open_browser,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="ขอ Google OAuth2 Refresh Token สำหรับ YouTube Shorts และ Google Drive"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--youtube-only",
        action="store_true",
        help="ขอเฉพาะสิทธิ์ youtube.upload",
    )
    mode.add_argument(
        "--drive-only",
        action="store_true",
        help="ขอเฉพาะสิทธิ์ Google Drive (auth/drive)",
    )
    parser.add_argument(
        "--client-secret",
        dest="client_secret_file",
        default=None,
        help="path ไปยังไฟล์ client_secret_*.json ที่ดาวน์โหลดจาก Google Cloud Console",
    )
    parser.add_argument("--client-id", default=None, help="OAuth2 Client ID (ถ้าไม่ใช้ไฟล์ JSON)")
    parser.add_argument(
        "--client-secret-value",
        default=None,
        help="OAuth2 Client Secret (ถ้าไม่ใช้ไฟล์ JSON)",
    )
    parser.add_argument("--port", type=int, default=0, help="พอร์ตสำหรับ local callback server")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="ไม่เปิดเบราว์เซอร์อัตโนมัติ (แสดง URL ให้คัดลอกไปเปิดเอง)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="บันทึกผลลัพธ์ JSON ลงไฟล์ (เช่น token_local.json — อยู่ใน .gitignore)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = parse_args(argv)
    scopes = resolve_scopes(youtube_only=args.youtube_only, drive_only=args.drive_only)

    print("กำลังขอ OAuth2 Refresh Token ด้วย scopes:")
    for scope in scopes:
        print(f"  - {scope}")

    client_config = build_client_config(
        client_secret_file=args.client_secret_file,
        client_id=args.client_id,
        client_secret=args.client_secret_value,
    )
    creds = obtain_credentials(
        client_config,
        scopes,
        port=args.port,
        open_browser=not args.no_browser,
    )

    if not creds.refresh_token:
        print(
            "\n[คำเตือน] ไม่ได้รับ refresh_token กรุณายกเลิกสิทธิ์แอปที่ "
            "https://myaccount.google.com/permissions แล้วรันคำสั่งนี้อีกครั้ง",
            file=sys.stderr,
        )
        return 1

    print("\nสำเร็จ! นำค่าด้านล่างไปใส่ในไฟล์ .env หรือ GitHub Actions Secrets:\n")
    if args.drive_only:
        print(f"GDRIVE_REFRESH_TOKEN={creds.refresh_token}")
    else:
        print(f"YOUTUBE_REFRESH_TOKEN={creds.refresh_token}")
        if not args.youtube_only:
            print("# หมายเหตุ: token นี้มีสิทธิ์ทั้ง YouTube และ Drive สามารถเว้นว่าง GDRIVE_REFRESH_TOKEN ได้")

    if args.output:
        out_path = Path(args.output)
        out_path.write_text(
            json.dumps(
                {
                    "refresh_token": creds.refresh_token,
                    "scopes": list(creds.scopes or scopes),
                    "client_id": creds.client_id,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\nบันทึกไฟล์แล้วที่: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

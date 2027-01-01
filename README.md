# ระบบผลิตและโพสต์วิดีโอสั้นแนวตั้ง (9:16) อัตโนมัติครบชุด

ระบบ Python 3.12 สำหรับสร้างวิดีโอสั้นแนวตั้ง 9:16 (`1080x1920`) ความยาว ~30 วินาที พร้อมเสียงพากย์และซับไตเติลภาษาไทย แล้วดึงคิวจาก **Google Drive** เพื่อโพสต์อัตโนมัติลง **YouTube Shorts** และ **Facebook Reels / Video** ผ่านเครื่องหรือ **GitHub Actions**

## โครงสร้างโปรเจกต์

| ไฟล์ / โฟลเดอร์ | หน้าที่ |
| :--- | :--- |
| `config.py` | โหลด `.env`, ตรวจจับค่าว่าง/placeholder, ตั้งค่า Logging UTF-8, `logs/post_history.jsonl`, และ `PostedRegistry` (`state/posted_registry.json`) |
| `facebook_uploader.py` | อัปโหลดขึ้น Facebook Page แบบ 3 ขั้นตอนทั้ง **Reels** (`start` → `rupload.facebook.com` → `finish`) และ **Video** พร้อมแยกประเภท error ชัดเจน |
| `youtube_uploader.py` | อัปโหลด YouTube Shorts แบบ resumable chunk + retry รองรับ `#Shorts`, `tags`, `category_id`, `privacy_status`, `made_for_kids`, `publishAt` |
| `get_yt_token.py` | ขอ OAuth2 Refresh Token ที่มีทั้งสิทธิ์ `youtube.upload` และ `auth/drive` ในครั้งเดียว (`--youtube-only`, `--drive-only`) |
| `drive_client.py` | เชื่อมต่อ Google Drive (OAuth2 / Service Account), จับคู่ `<name>.mp4` + `<name>.json`, pagination, Shared Drives, โหลด `.json` ก่อน, ย้ายเข้า Posted, อัปโหลดเข้า Queue |
| `video_builder.py` | สร้างวิดีโอ 9:16 ทั้งโหมด `stitch` (ต่อคลิปย่อย + crossfade) และ `auto_render` (2D Motion Infographic โทนเข้ม) พร้อม `edge-tts` และซับไทย |
| `main.py` | ตัวควบคุมคิวหลัก รองรับ `--source-mode local\|gdrive`, `--dry-run`, `--platform`, `--fb-mode`, `--ignore-schedule`, `--use-platform-schedule`, `--no-move` |
| `assets/examples/` | ตัวอย่างไฟล์สคริปต์และ metadata สำหรับโหมด `auto_render` และ `stitch` |
| `.github/workflows/autopost.yml` | รันอัตโนมัติบน GitHub Actions ตามตารางเวลา และกดรันเอง (manual trigger) |
| `tests/test_autopost.py` | ชุด Unit Tests แบบ offline (mock API, Drive, `edge-tts`, FFmpeg) |
| `mobile_app/` | **แอปมือถือ (PWA)** Dark Mode มีปุ่มไมค์สั่งด้วยเสียงภาษาไทย (`th-TH`) ติดตั้งลงหน้าจอโฮมได้ |
| `apps_script/` | หลังบ้าน **Google Apps Script** จัดการคิวใน Google Sheets และปลุก GitHub Actions ทันที ([คู่มือติดตั้ง](apps_script/README_TH.md)) |
| `cloud_job_runner.py` | รับงานจาก Apps Script → แตกฉาก (รองรับ Gemini API หรือแบ่งอัตโนมัติ) → สร้างคลิป 9:16 → โพสต์ → ส่งลิงก์กลับเข้าแอป |

## แอปมือถือ (PWA) สั่งสร้างคลิปด้วยเสียงภาษาไทย

เปิดใช้งานแอปมือถือได้ฟรีผ่าน **GitHub Pages + Google Apps Script** (ไม่ต้องเปิดคอม):
1. ทำตามขั้นตอนใน [apps_script/README_TH.md](apps_script/README_TH.md) เพื่อวาง `Code.gs` ใน Google Sheets และ Deploy Web App
2. เปิด **Settings → Pages → Source: GitHub Actions** เพื่อให้ workflow `deploy_pages.yml` เผยแพร่โฟลเดอร์ `mobile_app/`
3. เพิ่ม GitHub Secrets: `APPS_SCRIPT_URL`, `APPS_SCRIPT_PIN` (และ `GEMINI_API_KEY` หากต้องการให้ AI แตกหัวข้อสั้นเป็น 4 ฉากอัตโนมัติ)
4. เปิด URL ของ GitHub Pages บนมือถือ → กด **Add to Home Screen** → ตั้งค่า `Web App URL` และ `APP_PIN` ในแท็บตั้งค่า

---

## การติดตั้งบนเครื่อง

```bash
python3.12 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

ติดตั้ง **FFmpeg** และฟอนต์ภาษาไทย (เช่นบน Ubuntu/Debian):

```bash
sudo apt-get update && sudo apt-get install -y ffmpeg fonts-noto-core fonts-thai-tlwg
```

---

## 1) วิธีขอ Token จาก Meta for Developers (Facebook Page)

1. ไปที่ [Meta for Developers](https://developers.facebook.com/) → สร้าง App ประเภท **Business**
2. เปิด **Graph API Explorer** แล้วเลือก App ของคุณ
3. กดขอ User Token พร้อม Permissions อย่างน้อย:
   - `pages_show_list`
   - `pages_read_engagement`
   - `pages_manage_posts`
4. เรียก `GET /me/accounts` เพื่อคัดลอก:
   - **`FB_PAGE_ID`** (ค่า `id` ของเพจ)
   - **Page Access Token**
5. แปลง User Token เป็น Long-Lived Token แล้วเรียก `/me/accounts` อีกครั้งเพื่อให้ได้ **Long-Lived Page Access Token** (ไม่หมดอายุใน 1 ชั่วโมง) นำไปใส่ใน `FB_PAGE_ACCESS_TOKEN`
6. ตรวจสอบว่า `FB_GRAPH_API_VERSION` ตรงกับเวอร์ชันที่เปิดใช้ (ค่าเริ่มต้น `v22.0`)

---

## 2) วิธีขอ Credentials จาก Google Cloud Console (YouTube + Google Drive)

1. ไปที่ [Google Cloud Console](https://console.cloud.google.com/) และสร้าง Project ใหม่
2. ไปที่ **APIs & Services → Library** แล้วกด **Enable** ทั้ง 2 API:
   - **YouTube Data API v3**
   - **Google Drive API**
3. ไปที่ **OAuth consent screen**:
   - เลือก **External** (หรือ Internal ถ้าเป็น Workspace)
   - กรอกข้อมูลแอป และเพิ่มบัญชี Gmail ของคุณใน **Test users** (หรือกด Publish App หากใช้งานจริงถาวร — *หมายเหตุ: แอปที่อยู่ในสถานะ Testing จะมี Refresh Token อายุประมาณ 7 วัน*)
4. ไปที่ **Credentials → Create Credentials → OAuth client ID**
   - Application type: **Desktop app**
   - ดาวน์โหลดไฟล์ JSON เก็บไว้เป็น `client_secret.json` (ไฟล์นี้อยู่ใน `.gitignore` แล้ว)
   - คัดลอก `client_id` → `YOUTUBE_CLIENT_ID` และ `client_secret` → `YOUTUBE_CLIENT_SECRET`
5. รันสคริปต์ขอ Refresh Token ที่รวมสิทธิ์ **YouTube + Google Drive** ในครั้งเดียว:

```bash
python get_yt_token.py --client-secret client_secret.json
```

ตัวเลือกเสริม:
```bash
# ขอเฉพาะ YouTube
python get_yt_token.py --client-secret client_secret.json --youtube-only

# ขอเฉพาะ Google Drive (สำหรับตั้งค่า GDRIVE_REFRESH_TOKEN แยกต่างหาก)
python get_yt_token.py --client-secret client_secret.json --drive-only
```

### ทางเลือก B: ใช้ Service Account สำหรับ Google Drive

1. ไปที่ **Credentials → Create Credentials → Service Account**
2. สร้าง Key แบบ JSON แล้วเก็บเป็น `service_account.json` (อยู่ใน `.gitignore` แล้ว)
3. **สำคัญ:** กด Share ทั้งโฟลเดอร์ Queue และ Posted บน Google Drive ให้กับอีเมล `...@...iam.gserviceaccount.com` แบบ **Editor**
4. ตั้งค่า `GDRIVE_SERVICE_ACCOUNT_FILE=service_account.json` (บนเครื่อง) หรือ `GDRIVE_SERVICE_ACCOUNT_JSON` (บน GitHub Actions Secrets — ใส่เป็น raw JSON หรือ Base64)

---

## 3) วิธีหา Google Drive Folder ID

เปิดโฟลเดอร์บน Google Drive ในเบราว์เซอร์ แล้วดู URL:

```text
https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz123456
                                       └────────── Folder ID ──────────┘
```

- สร้าง 2 โฟลเดอร์:
  - `autopost-queue` → นำ ID ไปใส่ `GDRIVE_QUEUE_FOLDER_ID`
  - `autopost-posted` → นำ ID ไปใส่ `GDRIVE_POSTED_FOLDER_ID`
- หากใช้ **Shared Drive** ระบบเปิด `supportsAllDrives=True` และ `includeItemsFromAllDrives=True` ไว้ให้เรียบร้อยแล้ว

---

## 4) คำสั่งใช้งาน `video_builder.py` (สร้างวิดีโอ 9:16 ~30 วินาที)

### โหมด `auto_render` (2D Motion Infographic / Data Explainer โทนเข้ม)

```bash
python video_builder.py \
  --mode auto_render \
  --meta assets/examples/auto_render_example.json
```

### โหมด `stitch` (ต่อคลิปย่อย + Crossfade + เสียงพากย์ไทย + ซับไทย)

```bash
python video_builder.py \
  --mode stitch \
  --meta assets/examples/stitch_example.json \
  --clips clip1.mp4 clip2.mp4 clip3.mp4 \
  --crossfade 0.35
```

> หากมีไฟล์เสียงพากย์เอง สามารถแนบด้วย `--audio voiceover.mp3`

### สร้างเสร็จแล้วอัปโหลดเข้าคิว Google Drive ทันที

```bash
python video_builder.py \
  --mode auto_render \
  --meta assets/examples/auto_render_example.json \
  --upload-gdrive
```

ผลลัพธ์จะได้คู่ไฟล์ `<name>.mp4` + `<name>.json` (พร้อม `.srt`) ในโฟลเดอร์ `output/`

---

## 5) คำสั่งใช้งาน `main.py` (ตัวควบคุมคิวหลัก)

```bash
# ทดสอบดึงคิวจาก Google Drive (ดาวน์โหลดเฉพาะ .json ไม่โหลด .mp4 ไม่โพสต์จริง ไม่ย้ายไฟล์)
python main.py --source-mode gdrive --dry-run

# รันจริงจาก Google Drive (โพสต์ทั้ง YouTube Shorts + Facebook Reels แล้วค่อยย้ายไฟล์)
python main.py --source-mode gdrive

# โพสต์เฉพาะแพลตฟอร์ม หรือเปลี่ยนโหมด Facebook
python main.py --source-mode gdrive --platform youtube
python main.py --source-mode gdrive --platform facebook --fb-mode video

# ข้ามเงื่อนไข schedule_time หรือส่งเวลาให้แพลตฟอร์มตั้งเวลาแทน
python main.py --source-mode gdrive --ignore-schedule
python main.py --source-mode gdrive --use-platform-schedule

# โพสต์สำเร็จแต่ไม่ย้ายไฟล์ออกจากโฟลเดอร์คิว
python main.py --source-mode gdrive --no-move

# โหมดไฟล์ในเครื่อง (ระบุไฟล์ตรง)
python main.py --source-mode local \
  --video output/ai_growth_2027_explainer.mp4 \
  --meta output/ai_growth_2027_explainer.json
```

---

## 6) ตาราง GitHub Actions Secrets

ไปที่ Repository → **Settings → Secrets and variables → Actions → New repository secret**

| Secret Name | จำเป็น | คำอธิบาย |
| :--- | :---: | :--- |
| `FB_PAGE_ID` | ถ้าโพสต์ FB | รหัสเพจ Facebook |
| `FB_PAGE_ACCESS_TOKEN` | ถ้าโพสต์ FB | Long-Lived Page Access Token |
| `FB_GRAPH_API_VERSION` | ไม่บังคับ | เวอร์ชัน Graph API (ค่าเริ่มต้น `v22.0`) |
| `YOUTUBE_CLIENT_ID` | ถ้าโพสต์ YT / Drive OAuth | OAuth2 Client ID จาก Google Cloud |
| `YOUTUBE_CLIENT_SECRET` | ถ้าโพสต์ YT / Drive OAuth | OAuth2 Client Secret จาก Google Cloud |
| `YOUTUBE_REFRESH_TOKEN` | ถ้าโพสต์ YT / Drive OAuth | Refresh Token จาก `get_yt_token.py` (รวมสิทธิ์ YT + Drive ได้) |
| `YOUTUBE_CATEGORY_ID` | ไม่บังคับ | หมวดหมู่วิดีโอ YouTube (ค่าเริ่มต้น `22`) |
| `YOUTUBE_DEFAULT_PRIVACY` | ไม่บังคับ | `public`, `unlisted`, หรือ `private` |
| `YOUTUBE_MADE_FOR_KIDS` | ไม่บังคับ | `true` หรือ `false` (ค่าเริ่มต้น `false`) |
| `GDRIVE_QUEUE_FOLDER_ID` | ใช่ (โหมด gdrive) | Folder ID ของคิวรอโพสต์ |
| `GDRIVE_POSTED_FOLDER_ID` | ใช่ (โหมด gdrive) | Folder ID สำหรับเก็บไฟล์ที่โพสต์สำเร็จ |
| `GDRIVE_CLIENT_ID` | ไม่บังคับ | กรณีใช้ OAuth2 App แยกจาก YouTube |
| `GDRIVE_CLIENT_SECRET` | ไม่บังคับ | กรณีใช้ OAuth2 App แยกจาก YouTube |
| `GDRIVE_REFRESH_TOKEN` | ไม่บังคับ | กรณีใช้ Refresh Token แยก (`--drive-only`) |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | ทางเลือก B | Service Account JSON (raw JSON หรือ Base64) |

---

## 7) การทดสอบระบบ (Offline Unit Tests)

```bash
python -m py_compile config.py facebook_uploader.py youtube_uploader.py get_yt_token.py drive_client.py video_builder.py main.py
python -m unittest discover -s tests -v
```

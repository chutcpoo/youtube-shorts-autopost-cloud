# วิธีติดตั้งหลังบ้านแอปมือถือ (Google Apps Script + GitHub Pages)

ทำครั้งเดียวใช้ได้ฟรีตลอดชีพ จากนั้นสั่งผลิตและโพสต์คลิปจากมือถือได้ 100%

## ขั้นตอนที่ 1: สร้าง Google Sheet + วางโค้ด Apps Script
1. สร้าง **Google Sheet** ใหม่ ตั้งชื่อ เช่น `Shorts AutoPost Queue`
2. เปิดเมนู **Extensions → Apps Script**
3. ลบโค้ดเดิมออก แล้ววางเนื้อหาทั้งหมดจากไฟล์ `apps_script/Code.gs` → กด **Save**

## ขั้นตอนที่ 2: ตั้งค่า Script Properties (ซ่อน Token ปลอดภัย)
1. กดไอคอนฟันเฟือง **Project Settings** → หัวข้อ **Script Properties** → **Add script property**
2. เพิ่มตัวแปรต่อไปนี้:
   - `APP_PIN` — รหัสผ่านที่คุณตั้งเองสำหรับแอปมือถือ (เช่น `257099`)
   - `GITHUB_REPO` — `chutcpoo/youtube-shorts-autopost-cloud`
   - `GITHUB_TOKEN` — Fine-grained GitHub PAT ที่เปิดสิทธิ์ **Actions: Read and write** เฉพาะ repo นี้
   - `GITHUB_WORKFLOW` — `build_and_post.yml`
   - `GITHUB_REF` — `main`

## ขั้นตอนที่ 3: Deploy เป็น Web App
1. กด **Deploy → New deployment**
2. เลือก Type: **Web app**
   - **Execute as:** `Me`
   - **Who has access:** `Anyone` *(ป้องกันด้วย `APP_PIN` ในทุก request)*
3. กด **Deploy** → อนุญาตสิทธิ์ → คัดลอก **Web app URL** ที่ลงท้ายด้วย `/exec`

## ขั้นตอนที่ 4: ตั้งค่าใน GitHub Secrets & แอปมือถือ
1. ไปที่ GitHub Repo → **Settings → Secrets and variables → Actions** เพิ่ม Secret:
   - `APPS_SCRIPT_URL` — Web App URL (`/exec`)
   - `APPS_SCRIPT_PIN` — ค่าเดียวกับ `APP_PIN`
   - *(ไม่บังคับ)* `GEMINI_API_KEY` — หากใส่ ระบบจะใช้ Gemini ช่วยแตกหัวข้อสั้น 1 ประโยคเป็นสคริปต์ 4 ฉาก + กราฟข้อมูลให้อัตโนมัติ (ถ้าไม่ใส่ ระบบจะแบ่งฉากให้อัตโนมัติแบบไม่ต้องใช้ API Key)
2. เปิด **Settings → Pages** → Source: **GitHub Actions** (เพื่อให้ workflow `deploy_pages.yml` เผยแพร่แอปมือถือ HTTPS ฟรี)
3. เปิด URL ของ GitHub Pages บนมือถือ → กด **Add to Home Screen** → เข้าแท็บ **ตั้งค่า** ในแอป → วาง `Web App URL` + `APP_PIN` → กด **ทดสอบเชื่อมต่อ**

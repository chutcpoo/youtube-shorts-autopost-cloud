# ตัวอย่างไฟล์อินพุต (`assets/examples/`)

- `auto_render_example.json` — สคริปต์แบ่งฉาก (`scenes`) สำหรับสร้างวิดีโอ 9:16 สไตล์ 2D Motion Infographic โทนเข้ม:
  ```bash
  python video_builder.py --mode auto_render --meta assets/examples/auto_render_example.json
  ```
- `stitch_example.json` — ตัวอย่างไฟล์ metadata สำหรับโหมดต่อคลิปย่อย (วางไฟล์ `clip1.mp4`, `clip2.mp4`, `clip3.mp4` ไว้ในโฟลเดอร์เดียวกัน หรือระบุผ่าน `--clips`):
  ```bash
  python video_builder.py --mode stitch --meta assets/examples/stitch_example.json --clips clip1.mp4 clip2.mp4 clip3.mp4
  ```
- หากต้องการสร้างเสร็จแล้วอัปโหลดเข้าคิว Google Drive ทันที ให้เติม flag `--upload-gdrive`

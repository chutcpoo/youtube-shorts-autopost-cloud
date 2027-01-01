/**
 * Google Apps Script Backend สำหรับแอปมือถือ Shorts AutoPost (PWA)
 *
 * วิธีตั้งค่า:
 * 1) เปิด Google Sheets -> Extensions -> Apps Script -> วางโค้ดไฟล์นี้ทั้งหมดแล้วกด Save
 * 2) ไปที่ Project Settings -> Script Properties แล้วเพิ่มค่า:
 *    - APP_PIN          (รหัสผ่านแอปมือถือ เช่น 123456)
 *    - GITHUB_REPO      (เช่น chutcpoo/youtube-shorts-autopost-cloud)
 *    - GITHUB_TOKEN     (GitHub Fine-grained PAT ที่มีสิทธิ์ Actions: Read and write)
 *    - GITHUB_WORKFLOW  (ค่าเริ่มต้น: build_and_post.yml)
 *    - GITHUB_REF       (ค่าเริ่มต้น: main)
 * 3) กด Deploy -> New deployment -> Web app
 *    - Execute as: Me
 *    - Who has access: Anyone (ปลอดภัยด้วย APP_PIN ใน Script Properties)
 * 4) คัดลอก URL ที่ลงท้ายด้วย /exec ไปวางในแท็บ "ตั้งค่า" ของแอปมือถือ และใน GitHub Secret: APPS_SCRIPT_URL
 */

const SHEET_NAME = "Jobs";
const HEADERS = [
  "job_id",
  "created_at",
  "status",
  "input_mode",
  "title",
  "script_text",
  "platforms",
  "fb_mode",
  "privacy_status",
  "tts_voice",
  "schedule_time",
  "hashtags",
  "channel_name",
  "dry_run",
  "youtube_url",
  "facebook_url",
  "error",
  "updated_at"
];

function getProp_(key, fallback) {
  const val = PropertiesService.getScriptProperties().getProperty(key);
  return val && String(val).trim() ? String(val).trim() : (fallback || "");
}

function jsonResponse_(payload) {
  return ContentService
    .createTextOutput(JSON.stringify(payload))
    .setMimeType(ContentService.MimeType.JSON);
}

function verifyPin_(pin) {
  const expected = getProp_("APP_PIN", "");
  if (!expected) return true; // ถ้ายังไม่ตั้ง APP_PIN จะยอมรับทุกคำขอ
  return String(pin || "").trim() === expected;
}

function getJobsSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(SHEET_NAME);
  if (!sheet) {
    sheet = ss.insertSheet(SHEET_NAME);
  }
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(HEADERS);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function rowToObject_(rowValues) {
  const obj = {};
  HEADERS.forEach((h, i) => {
    const val = rowValues[i];
    if (h === "dry_run") {
      obj[h] = val === true || String(val).toLowerCase() === "true";
    } else if (val instanceof Date) {
      obj[h] = val.toISOString();
    } else {
      obj[h] = val === undefined || val === null ? "" : String(val);
    }
  });
  return obj;
}

function listAllJobs_(limit) {
  const sheet = getJobsSheet_();
  const lastRow = sheet.getLastRow();
  if (lastRow <= 1) return [];
  const rows = sheet.getRange(2, 1, lastRow - 1, HEADERS.length).getValues();
  const items = rows.map(rowToObject_);
  items.reverse(); // ใหม่สุดอยู่บน
  return limit ? items.slice(0, limit) : items;
}

function findJobRowIndex_(jobId) {
  const sheet = getJobsSheet_();
  const lastRow = sheet.getLastRow();
  if (lastRow <= 1) return -1;
  const ids = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
  for (let i = 0; i < ids.length; i++) {
    if (String(ids[i][0]) === String(jobId)) {
      return i + 2; // 1-indexed row in Sheet
    }
  }
  return -1;
}

function triggerGitHubWorkflow_(inputs) {
  const token = getProp_("GITHUB_TOKEN", "");
  const repo = getProp_("GITHUB_REPO", "");
  const workflow = getProp_("GITHUB_WORKFLOW", "build_and_post.yml");
  const ref = getProp_("GITHUB_REF", "main");

  if (!token || !repo) {
    return { triggered: false, reason: "missing GITHUB_TOKEN or GITHUB_REPO" };
  }

  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`;
  const payload = {
    ref: ref,
    inputs: inputs || {}
  };

  const res = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    headers: {
      "Authorization": `Bearer ${token}`,
      "Accept": "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28"
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  });

  const code = res.getResponseCode();
  if (code >= 200 && code < 300) {
    return { triggered: true, status: code };
  }
  return { triggered: false, status: code, reason: res.getContentText().slice(0, 300) };
}

function doGet(e) {
  try {
    const params = (e && e.parameter) || {};
    if (!verifyPin_(params.pin)) {
      return jsonResponse_({ ok: false, error: "รหัส APP_PIN ไม่ถูกต้อง" });
    }

    const action = String(params.action || "ping").toLowerCase();
    if (action === "ping") {
      getJobsSheet_();
      return jsonResponse_({ ok: true, sheet: SHEET_NAME, time: new Date().toISOString() });
    }

    if (action === "list") {
      const limit = Number(params.limit || 30);
      return jsonResponse_({ ok: true, jobs: listAllJobs_(limit) });
    }

    if (action === "get_job") {
      const jobId = String(params.job_id || "").trim();
      const rowIdx = findJobRowIndex_(jobId);
      if (rowIdx === -1) return jsonResponse_({ ok: false, error: "ไม่พบ job_id: " + jobId });
      const vals = getJobsSheet_().getRange(rowIdx, 1, 1, HEADERS.length).getValues()[0];
      return jsonResponse_({ ok: true, job: rowToObject_(vals) });
    }

    if (action === "next_job") {
      const sheet = getJobsSheet_();
      const lastRow = sheet.getLastRow();
      if (lastRow <= 1) return jsonResponse_({ ok: true, job: null });
      const rows = sheet.getRange(2, 1, lastRow - 1, HEADERS.length).getValues();
      const now = new Date();
      for (let i = 0; i < rows.length; i++) {
        const job = rowToObject_(rows[i]);
        if (String(job.status).toUpperCase() !== "QUEUED") continue;
        if (job.schedule_time) {
          const sched = new Date(job.schedule_time);
          if (!isNaN(sched.getTime()) && sched > now) continue;
        }
        return jsonResponse_({ ok: true, job: job });
      }
      return jsonResponse_({ ok: true, job: null });
    }

    return jsonResponse_({ ok: false, error: "ไม่รู้จัก action: " + action });
  } catch (err) {
    return jsonResponse_({ ok: false, error: String(err) });
  }
}

function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const body = JSON.parse(raw);

    if (!verifyPin_(body.pin)) {
      return jsonResponse_({ ok: false, error: "รหัส APP_PIN ไม่ถูกต้อง" });
    }

    const action = String(body.action || "create_job").toLowerCase();

    if (action === "create_job") {
      const sheet = getJobsSheet_();
      const nowIso = new Date().toISOString();
      const jobId = "job_" + Utilities.formatDate(new Date(), "UTC", "yyyyMMdd_HHmmss") + "_" + Math.floor(Math.random() * 900 + 100);
      const dryRun = body.dry_run === true || String(body.dry_run).toLowerCase() === "true";

      const record = [
        jobId,
        nowIso,
        "QUEUED",
        String(body.input_mode || "topic"),
        String(body.title || "").trim(),
        String(body.script_text || "").trim(),
        String(body.platforms || "both"),
        String(body.fb_mode || "reels"),
        String(body.privacy_status || "public"),
        String(body.tts_voice || "th-TH-NiwatNeural"),
        String(body.schedule_time || "").trim(),
        String(body.hashtags || "#Shorts").trim(),
        String(body.channel_name || "").trim(),
        dryRun ? "true" : "false",
        "",
        "",
        "",
        nowIso
      ];
      sheet.appendRow(record);

      let triggerResult = { triggered: false, reason: "scheduled_for_later" };
      const hasFutureSchedule = body.schedule_time && new Date(body.schedule_time) > new Date();
      if (!hasFutureSchedule) {
        triggerResult = triggerGitHubWorkflow_({
          job_id: jobId,
          dry_run: dryRun ? "true" : "false"
        });
      }

      return jsonResponse_({
        ok: true,
        job_id: jobId,
        status: "QUEUED",
        triggered: triggerResult.triggered,
        trigger_detail: triggerResult
      });
    }

    if (action === "update_job") {
      const jobId = String(body.job_id || "").trim();
      const rowIdx = findJobRowIndex_(jobId);
      if (rowIdx === -1) {
        return jsonResponse_({ ok: false, error: "ไม่พบ job_id: " + jobId });
      }
      const sheet = getJobsSheet_();
      const setCol = (colName, value) => {
        const idx = HEADERS.indexOf(colName);
        if (idx >= 0 && value !== undefined) {
          sheet.getRange(rowIdx, idx + 1).setValue(value);
        }
      };
      if (body.status) setCol("status", String(body.status).toUpperCase());
      if (body.youtube_url !== undefined) setCol("youtube_url", String(body.youtube_url));
      if (body.facebook_url !== undefined) setCol("facebook_url", String(body.facebook_url));
      if (body.error !== undefined) setCol("error", String(body.error).slice(0, 500));
      setCol("updated_at", new Date().toISOString());
      return jsonResponse_({ ok: true, job_id: jobId });
    }

    if (action === "trigger") {
      const triggerResult = triggerGitHubWorkflow_({
        job_id: String(body.job_id || ""),
        dry_run: body.dry_run ? "true" : "false"
      });
      return jsonResponse_({ ok: true, ...triggerResult });
    }

    return jsonResponse_({ ok: false, error: "ไม่รู้จัก action: " + action });
  } catch (err) {
    return jsonResponse_({ ok: false, error: String(err) });
  }
}

/**
 * (เสริม) รองรับการผูก Google Form เข้ากับ Google Sheet เดียวกัน
 * ให้ตั้ง Trigger: On form submit -> onFormSubmit
 */
function onFormSubmit(e) {
  const sheet = getJobsSheet_();
  const named = (e && e.namedValues) || {};
  const title = (named["Title"] && named["Title"][0]) || (named["ชื่อคลิป"] && named["ชื่อคลิป"][0]) || "";
  const scriptText = (named["Script"] && named["Script"][0]) || (named["สคริปต์"] && named["สคริปต์"][0]) || "";
  if (!scriptText) return;

  const nowIso = new Date().toISOString();
  const jobId = "form_" + Utilities.formatDate(new Date(), "UTC", "yyyyMMdd_HHmmss");
  sheet.appendRow([
    jobId, nowIso, "QUEUED", "topic", title || scriptText.slice(0, 60), scriptText,
    "both", "reels", "public", "th-TH-NiwatNeural", "", "#Shorts", "", "false",
    "", "", "", nowIso
  ]);
  triggerGitHubWorkflow_({ job_id: jobId, dry_run: "false" });
}

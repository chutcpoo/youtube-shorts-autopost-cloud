(() => {
  const STORAGE_KEYS = {
    apiUrl: "shorts_autopost_api_url",
    appPin: "shorts_autopost_app_pin",
    channelName: "shorts_autopost_channel_name",
    ttsVoice: "shorts_autopost_tts_voice",
  };

  let currentMode = "topic";
  let recognition = null;
  let isRecording = false;
  let speechBaseText = "";

  const $ = (id) => document.getElementById(id);

  function showToast(msg, isError = false) {
    const el = $("toast");
    el.textContent = msg;
    el.className = "toast show" + (isError ? " err" : "");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => {
      el.className = "toast";
    }, 3200);
  }

  function getSettings() {
    return {
      apiUrl: (localStorage.getItem(STORAGE_KEYS.apiUrl) || "").trim(),
      appPin: (localStorage.getItem(STORAGE_KEYS.appPin) || "").trim(),
      channelName: (localStorage.getItem(STORAGE_KEYS.channelName) || "").trim(),
      ttsVoice: localStorage.getItem(STORAGE_KEYS.ttsVoice) || "th-TH-NiwatNeural",
    };
  }

  function setConnBadge(state, label) {
    const pill = $("connPill");
    pill.className = "conn-pill " + (state || "");
    $("connText").textContent = label;
  }

  function updateSetupBanner() {
    const { apiUrl } = getSettings();
    $("setupBanner").style.display = apiUrl ? "none" : "block";
    if (!apiUrl) setConnBadge("", "ยังไม่เชื่อมต่อ");
  }

  // ---------- Navigation ----------
  function switchTab(tabName) {
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
    const targetPanel = $("tab-" + tabName);
    const targetBtn = document.querySelector(`.nav-btn[data-tab="${tabName}"]`);
    if (targetPanel) targetPanel.classList.add("active");
    if (targetBtn) targetBtn.classList.add("active");
    if (tabName === "history") loadJobs();
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // ---------- Mode Switcher ----------
  const MODE_COPY = {
    topic: {
      label: "พูดหัวข้อที่อยากทำคลิป 1–2 ประโยค (รองรับ Gemini AI แตกฉาก)",
      placeholder: "เช่น ทำคลิปอธิบายว่าทำไมปี 2027 คนทำงานถึงต้องใช้ AI ทุกวัน พร้อมตัวเลขเปรียบเทียบเข้าใจง่าย",
    },
    script: {
      label: "บทพูดทั้งหมด (ขึ้นบรรทัดใหม่เพื่อแบ่งฉาก หรือพิมพ์ต่อเนื่องได้เลย)",
      placeholder: "ฉาก 1: รู้ไหมครับว่ากาแฟดำช่วยเพิ่มโฟกัสได้จริง...\nฉาก 2: งานวิจัยพบว่าคาเฟอีนออกฤทธิ์ใน 20 นาที...",
    },
    json: {
      label: "วาง JSON สคริปต์ฉาก (รูปแบบเดียวกับ assets/examples/auto_render_example.json)",
      placeholder: '{\n  "title": "...",\n  "scenes": [ { "badge": "HOOK", "title": "...", "narration": "..." } ]\n}',
    },
  };

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentMode = btn.dataset.mode;
      const copy = MODE_COPY[currentMode];
      $("scriptLabel").textContent = copy.label;
      $("scriptText").placeholder = copy.placeholder;
    });
  });

  // ---------- Web Speech API (Thai Voice Input) ----------
  function setupSpeech() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      $("voiceStatus").textContent = "เบราว์เซอร์นี้ยังไม่รองรับไมค์";
      $("voiceHint").textContent = "กดปุ่มไมค์บนคีย์บอร์ดมือถือ (Gboard / iOS) เพื่อพูดภาษาไทยได้เลย";
      $("micBtn").style.opacity = "0.55";
      return;
    }

    recognition = new SpeechRecognition();
    recognition.lang = "th-TH";
    recognition.continuous = true;
    recognition.interimResults = true;

    recognition.onstart = () => {
      isRecording = true;
      $("micBtn").classList.add("recording");
      $("micBtn").textContent = "⏹";
      $("voiceStatus").textContent = "กำลังฟังเสียงภาษาไทย...";
      $("voiceHint").textContent = "พูดได้เลย กดปุ่มแดงอีกครั้งเมื่อพูดจบ";
      const existing = $("scriptText").value.trim();
      speechBaseText = existing ? existing + " " : "";
    };

    recognition.onresult = (event) => {
      let finalChunk = "";
      let interimChunk = "";
      for (let i = 0; i < event.results.length; i++) {
        const transcript = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          finalChunk += transcript;
        } else {
          interimChunk += transcript;
        }
      }
      $("scriptText").value = (speechBaseText + finalChunk + interimChunk).trim();
    };

    recognition.onerror = (event) => {
      const msg = event.error === "not-allowed"
        ? "กรุณาอนุญาตสิทธิ์ใช้ไมโครโฟน"
        : "ไม่สามารถรับเสียงได้ (" + event.error + ")";
      showToast(msg, true);
      stopRecordingUI();
    };

    recognition.onend = () => {
      stopRecordingUI();
    };
  }

  function stopRecordingUI() {
    isRecording = false;
    $("micBtn").classList.remove("recording");
    $("micBtn").textContent = "🎤";
    $("voiceStatus").textContent = "กดไมค์เพื่อพูดภาษาไทย";
    $("voiceHint").textContent = "ระบบจะพิมพ์ข้อความลงช่องสคริปต์ด้านล่างให้อัตโนมัติ (th-TH)";
  }

  $("micBtn").addEventListener("click", () => {
    if (!recognition) {
      $("scriptText").focus();
      showToast("ใช้ปุ่มไมค์บนคีย์บอร์ดมือถือได้เลยครับ");
      return;
    }
    if (isRecording) {
      recognition.stop();
    } else {
      try {
        recognition.start();
      } catch (e) {
        showToast("กำลังรีเซ็ตไมโครโฟน ลองกดอีกครั้ง", true);
      }
    }
  });

  // ---------- API Helpers (text/plain avoids CORS preflight on Apps Script) ----------
  async function apiGet(action) {
    const { apiUrl, appPin } = getSettings();
    if (!apiUrl) throw new Error("กรุณาตั้งค่า Web App URL ในแท็บตั้งค่าก่อน");
    const url = new URL(apiUrl);
    url.searchParams.set("action", action);
    if (appPin) url.searchParams.set("pin", appPin);
    const res = await fetch(url.toString(), { method: "GET" });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || "เชื่อมต่อ API ไม่สำเร็จ");
    }
    return data;
  }

  async function apiPost(payload) {
    const { apiUrl, appPin } = getSettings();
    if (!apiUrl) throw new Error("กรุณาตั้งค่า Web App URL ในแท็บตั้งค่าก่อน");
    const res = await fetch(apiUrl, {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: JSON.stringify({ ...payload, pin: appPin }),
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || "ส่งคำสั่งไม่สำเร็จ");
    }
    return data;
  }

  // ---------- Submit Job ----------
  $("submitBtn").addEventListener("click", async () => {
    const scriptText = $("scriptText").value.trim();
    const title = $("jobTitle").value.trim();
    if (!scriptText) {
      showToast("กรุณาพูดหรือพิมพ์หัวข้อ/สคริปต์ก่อนครับ", true);
      $("scriptText").focus();
      return;
    }
    if (currentMode === "json") {
      try {
        JSON.parse(scriptText);
      } catch {
        showToast("รูปแบบ JSON ไม่ถูกต้อง กรุณาตรวจสอบอีกครั้ง", true);
        return;
      }
    }

    const scheduleRaw = $("scheduleTime").value;
    let scheduleIso = "";
    if (scheduleRaw) {
      const dt = new Date(scheduleRaw);
      if (!Number.isNaN(dt.getTime())) scheduleIso = dt.toISOString();
    }

    const channelName = $("channelName").value.trim();
    const ttsVoice = $("ttsVoice").value;
    localStorage.setItem(STORAGE_KEYS.channelName, channelName);
    localStorage.setItem(STORAGE_KEYS.ttsVoice, ttsVoice);

    const btn = $("submitBtn");
    btn.disabled = true;
    const origText = btn.textContent;
    btn.textContent = "⏳ กำลังส่งคำสั่ง...";

    try {
      const res = await apiPost({
        action: "create_job",
        input_mode: currentMode,
        title: title || scriptText.slice(0, 60),
        script_text: scriptText,
        hashtags: $("hashtags").value.trim(),
        platforms: $("platforms").value,
        fb_mode: $("fbMode").value,
        tts_voice: ttsVoice,
        privacy_status: $("privacyStatus").value,
        schedule_time: scheduleIso,
        channel_name: channelName,
        dry_run: $("dryRun").checked,
      });

      const triggeredMsg = res.triggered
        ? "ส่งเข้าคิวและสั่งเริ่มสร้างคลิปทันทีแล้ว!"
        : "บันทึกเข้าคิวแล้ว (ตรวจสอบ GITHUB_TOKEN ใน Apps Script หากต้องการรันทันที)";
      showToast(triggeredMsg);
      setConnBadge("ok", "เชื่อมต่อแล้ว");
      $("jobTitle").value = "";
      $("scriptText").value = "";
      $("scheduleTime").value = "";
      switchTab("history");
    } catch (err) {
      showToast(err.message || "เกิดข้อผิดพลาด", true);
      setConnBadge("err", "ผิดพลาด");
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  });

  // ---------- Load Queue & History ----------
  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("th-TH", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  async function loadJobs() {
    const listEl = $("jobsList");
    const { apiUrl } = getSettings();
    if (!apiUrl) {
      listEl.innerHTML = '<div class="empty-state">ไปที่แท็บ <b>ตั้งค่า</b> เพื่อใส่ Apps Script Web App URL ก่อนดูคิวครับ</div>';
      return;
    }

    listEl.innerHTML = '<div class="empty-state">⏳ กำลังโหลดรายการ...</div>';
    try {
      const data = await apiGet("list");
      setConnBadge("ok", "เชื่อมต่อแล้ว");
      const jobs = data.jobs || [];
      if (!jobs.length) {
        listEl.innerHTML = '<div class="empty-state">ยังไม่มีงานในคิว — ลองกด <b>สร้างคลิป</b> แล้วพูดสั่งงานได้เลย!</div>';
        return;
      }

      listEl.innerHTML = jobs
        .map((job) => {
          const status = String(job.status || "QUEUED").toUpperCase();
          const links = [];
          if (job.youtube_url) {
            links.push(`<a class="link-chip" href="${escapeHtml(job.youtube_url)}" target="_blank" rel="noopener">▶ YouTube</a>`);
          }
          if (job.facebook_url) {
            links.push(`<a class="link-chip" href="${escapeHtml(job.facebook_url)}" target="_blank" rel="noopener">📘 Facebook</a>`);
          }
          const dryTag = job.dry_run ? " • DRY-RUN" : "";
          const errHtml = job.error ? `<div class="job-err">⚠️ ${escapeHtml(job.error)}</div>` : "";
          return `
            <div class="job-item">
              <div class="job-head">
                <div class="job-title">${escapeHtml(job.title || "(ไม่มีชื่อ)")}</div>
                <span class="badge badge-${escapeHtml(status)}">${escapeHtml(status)}</span>
              </div>
              <div class="job-meta">
                ${escapeHtml(formatTime(job.created_at))} • ${escapeHtml(job.platforms || "both")} • ${escapeHtml(job.input_mode || "topic")}${dryTag}
              </div>
              ${links.length ? `<div class="job-links">${links.join("")}</div>` : ""}
              ${errHtml}
            </div>
          `;
        })
        .join("");
    } catch (err) {
      setConnBadge("err", "เชื่อมต่อไม่ได้");
      listEl.innerHTML = `<div class="empty-state">⚠️ ${escapeHtml(err.message)}</div>`;
    }
  }

  $("refreshBtn").addEventListener("click", loadJobs);

  $("triggerBtn").addEventListener("click", async () => {
    try {
      await apiPost({ action: "trigger" });
      showToast("ส่งคำสั่งปลุก GitHub Actions แล้ว!");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // ---------- Settings ----------
  $("saveSettingsBtn").addEventListener("click", () => {
    const apiUrl = $("apiUrl").value.trim();
    const appPin = $("appPin").value.trim();
    localStorage.setItem(STORAGE_KEYS.apiUrl, apiUrl);
    localStorage.setItem(STORAGE_KEYS.appPin, appPin);
    updateSetupBanner();
    showToast("บันทึกการตั้งค่าเรียบร้อย");
  });

  $("testConnBtn").addEventListener("click", async () => {
    localStorage.setItem(STORAGE_KEYS.apiUrl, $("apiUrl").value.trim());
    localStorage.setItem(STORAGE_KEYS.appPin, $("appPin").value.trim());
    updateSetupBanner();
    try {
      const data = await apiGet("ping");
      setConnBadge("ok", "เชื่อมต่อแล้ว");
      showToast("เชื่อมต่อสำเร็จ! (" + (data.sheet || "Jobs") + ")");
    } catch (err) {
      setConnBadge("err", "ล้มเหลว");
      showToast(err.message, true);
    }
  });

  // ---------- Init ----------
  function init() {
    const s = getSettings();
    $("apiUrl").value = s.apiUrl;
    $("appPin").value = s.appPin;
    $("channelName").value = s.channelName;
    $("ttsVoice").value = s.ttsVoice;
    updateSetupBanner();
    setupSpeech();

    if (s.apiUrl) {
      apiGet("ping")
        .then(() => setConnBadge("ok", "เชื่อมต่อแล้ว"))
        .catch(() => setConnBadge("err", "เชื่อมต่อไม่ได้"));
    }

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    }
  }

  init();
})();

// Workshop: small helpers. Pages work without this script; it adds steppers, voice notes, uploads and conveniences.
(function () {
  "use strict";

  // + / - steppers
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-step]");
    if (!b) return;
    var input = b.parentElement.querySelector("input");
    var v = parseFloat((input.value || "0").replace(",", ".")) || 0;
    var step = parseFloat(b.dataset.step);
    var dec = (input.value.split(/[.,]/)[1] || "").length;
    v = Math.max(0, v + step);
    input.value = dec ? v.toFixed(dec) : String(Math.round(v * 1000) / 1000);
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // confirmations
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-confirm]");
    if (b && !window.confirm(b.dataset.confirm)) e.preventDefault();
  });

  // copy buttons
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy]");
    if (!b) return;
    var input = document.querySelector(b.dataset.copy);
    input.select();
    (navigator.clipboard ? navigator.clipboard.writeText(input.value) : Promise.reject()).then(
      function () { b.textContent = "Copied"; },
      function () { document.execCommand("copy"); b.textContent = "Copied"; });
  });

  // pages that wait for background work refresh themselves
  var r = document.querySelector("[data-refresh]");
  if (r) setTimeout(function () { location.reload(); }, 1000 * parseInt(r.dataset.refresh, 10));

  // review: tap a proposal to highlight its marks on the photo
  var cards = document.querySelectorAll("section.cand[data-cand]");
  function highlight(id) {
    document.querySelectorAll(".photo-wrap g[data-cand]").forEach(function (g) {
      g.classList.toggle("dim", id && g.dataset.cand !== id);
    });
  }
  cards.forEach(function (card) {
    card.addEventListener("focusin", function () { highlight(card.dataset.cand); });
    card.addEventListener("click", function () { highlight(card.dataset.cand); });
  });
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-toggle-cv]");
    if (!b) return;
    var g = document.querySelector('.photo-wrap g[data-cand="' + b.dataset.toggleCv + '"]');
    if (!g) return;
    var shown = false;
    g.querySelectorAll("[data-cv]").forEach(function (m) { shown = m.style.display === "none"; m.style.display = shown ? "" : "none"; });
    b.textContent = shown ? "Hide segmentation marks" : "Show segmentation marks";
    var wrap = g.closest(".photo-wrap");
    if (wrap) wrap.scrollIntoView({ behavior: "smooth" });
  });

  // ---------- voice note recording + transcription (iPhone Safari + desktop Chrome) ----------
  var voiceInFlight = null;

  function fmtSec(sec) {
    var m = Math.floor(sec / 60), s = sec % 60;
    return m + ":" + (s < 10 ? "0" : "") + s;
  }

  function pickAudioMime() {
    if (!window.MediaRecorder || typeof MediaRecorder.isTypeSupported !== "function") return "";
    var list = ["audio/mp4", "audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/ogg"];
    for (var i = 0; i < list.length; i++) {
      if (MediaRecorder.isTypeSupported(list[i])) return list[i];
    }
    return "";
  }

  document.querySelectorAll("[data-voice-btn]").forEach(function (btn) {
    var noteEl = document.querySelector(btn.dataset.note);
    var idEl = document.querySelector(btn.dataset.voiceId);
    var boxEl = document.querySelector(btn.dataset.voiceBox);
    var statusEl = boxEl ? boxEl.querySelector("[data-voice-status]") : null;
    var playerEl = boxEl ? boxEl.querySelector("[data-voice-player]") : null;
    var clearBtn = btn.dataset.clear ? document.querySelector(btn.dataset.clear) : null;
    var fileInput = btn.dataset.voiceFile ? document.querySelector(btn.dataset.voiceFile) : null;
    var rec = null, stream = null, chunks = [], timer = null, secs = 0;

    function syncClear() {
      if (!clearBtn) return;
      var has = (noteEl && noteEl.value.trim()) || (idEl && idEl.value);
      clearBtn.style.display = has ? "" : "none";
    }
    if (noteEl) noteEl.addEventListener("input", syncClear);
    if (clearBtn) {
      clearBtn.addEventListener("click", function () {
        if (noteEl) noteEl.value = "";
        if (idEl) idEl.value = "";
        if (playerEl) { playerEl.pause(); playerEl.removeAttribute("src"); playerEl.style.display = "none"; }
        if (boxEl) boxEl.style.display = "none";
        syncClear();
      });
    }
    syncClear();

    function stopTracks() {
      if (timer) { clearInterval(timer); timer = null; }
      if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
      btn.classList.remove("recording");
      btn.textContent = "🎤 Record voice note";
      rec = null;
    }

    function sendAudio(blob, filename) {
      if (boxEl) boxEl.style.display = "";
      if (statusEl) statusEl.textContent = "Transcribing voice note…";
      var fd = new FormData();
      fd.append("file", blob, filename);
      var p = fetch("/api/voice-note", { method: "POST", body: fd, headers: { Accept: "application/json" } })
        .then(function (resp) { return resp.json().then(function (j) { return { ok: resp.ok, status: resp.status, data: j }; }); })
        .then(function (res) {
          if (!res.ok) {
            if (statusEl) statusEl.textContent = res.status === 401 ? "Signed out — please sign in again." : (res.data.error || "Voice note failed.");
            return;
          }
          var d = res.data;
          if (idEl) idEl.value = String(d.voice_note_id);
          if (noteEl && d.transcript) {
            var cur = noteEl.value.trim();
            noteEl.value = cur ? (cur + "; " + d.transcript) : d.transcript;
          }
          if (playerEl && d.audio_url) {
            playerEl.src = d.audio_url;
            playerEl.style.display = "";
          }
          if (statusEl) {
            statusEl.textContent = d.transcript
              ? ("Voice note ready (" + Math.round(d.duration_s || 0) + " s) — attached to your next photos")
              : ("Voice note saved (" + Math.round(d.duration_s || 0) + " s), no speech detected");
          }
          syncClear();
        })
        .catch(function () {
          if (statusEl) statusEl.textContent = "Could not upload voice note (no connection).";
        })
        .finally(function () {
          if (voiceInFlight === p) voiceInFlight = null;
        });
      voiceInFlight = p;
    }

    if (fileInput) {
      fileInput.addEventListener("change", function () {
        if (!fileInput.files || !fileInput.files.length) return;
        var f = fileInput.files[0];
        sendAudio(f, f.name || "voice.m4a");
        fileInput.value = "";
      });
    }

    btn.addEventListener("click", function () {
      if (rec && rec.state === "recording") {
        try { rec.stop(); } catch (e) { stopTracks(); }
        return;
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
        if (fileInput) { fileInput.click(); return; }
        if (boxEl) boxEl.style.display = "";
        if (statusEl) statusEl.textContent = "Microphone recording is not supported in this browser.";
        return;
      }
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (s) {
        stream = s;
        chunks = [];
        var mime = pickAudioMime();
        try {
          rec = mime ? new MediaRecorder(s, { mimeType: mime }) : new MediaRecorder(s);
        } catch (e) {
          rec = new MediaRecorder(s);
        }
        rec.ondataavailable = function (ev) { if (ev.data && ev.data.size > 0) chunks.push(ev.data); };
        rec.onstop = function () {
          var finalMime = (rec && rec.mimeType) || mime || "audio/mp4";
          var blob = new Blob(chunks, { type: finalMime });
          stopTracks();
          if (blob.size < 200) {
            if (boxEl) boxEl.style.display = "";
            if (statusEl) statusEl.textContent = "Recording was too short — tap and speak again.";
            return;
          }
          var ext = finalMime.indexOf("mp4") !== -1 ? "m4a" : (finalMime.indexOf("ogg") !== -1 ? "ogg" : "webm");
          sendAudio(blob, "voice." + ext);
        };
        secs = 0;
        btn.classList.add("recording");
        btn.textContent = "⏹ Stop recording (0:00)";
        if (boxEl) boxEl.style.display = "";
        if (statusEl) statusEl.textContent = "Listening… speak in English or Latvian, then tap Stop.";
        timer = setInterval(function () {
          secs += 1;
          btn.textContent = "⏹ Stop recording (" + fmtSec(secs) + ")";
          if (secs >= 90 && rec && rec.state === "recording") rec.stop();
        }, 1000);
        // 250 ms timeslice ensures short recordings on iOS Safari always flush audio chunks cleanly
        rec.start(250);
      }).catch(function () {
        if (boxEl) boxEl.style.display = "";
        if (statusEl) statusEl.textContent = "Microphone permission was denied. Allow Microphone for workshop.viitols.lv in Safari Settings.";
      });
    });
  });

  // ---------- photo uploads: sent one after another so you can keep shooting ----------
  var queueEl = document.getElementById("queue");
  var statusEl = document.getElementById("queue-status");
  var pending = [];
  var busy = false;

  function tile(file, initialText) {
    var d = document.createElement("div");
    d.className = "q";
    var img = document.createElement("img");
    img.alt = "";
    try { img.src = URL.createObjectURL(file); } catch (e) {}
    var s = document.createElement("span");
    s.textContent = initialText || "waiting";
    d.appendChild(img); d.appendChild(s);
    if (queueEl) queueEl.prepend(d);
    return s;
  }

  function next() {
    if (busy || !pending.length) {
      if (!busy && statusEl) statusEl.textContent = pending.length ? "" : "All photos uploaded. Analysis runs in the background.";
      return;
    }
    busy = true;
    var job = pending.shift();
    var fd = new FormData();
    if (job.files && job.files.length) {
      job.files.forEach(function (f, idx) { fd.append("files", f, f.name || ("photo-" + (idx + 1) + ".jpg")); });
    } else {
      fd.append("file", job.file, job.file.name || "photo.jpg");
    }
    if (job.note) fd.append("note", job.note);
    if (job.voiceId) fd.append("voice_note_id", job.voiceId);
    var xhr = new XMLHttpRequest();
    xhr.open("POST", job.url);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.onprogress = function (e) { if (e.lengthComputable) job.label.textContent = Math.round(100 * e.loaded / e.total) + "%"; };
    xhr.onload = function () {
      busy = false;
      if (xhr.status >= 200 && xhr.status < 300) {
        job.label.textContent = (job.files && job.files.length > 1) ? (job.files.length + " photos ✓") : "uploaded ✓";
        if (job.done && !pending.length) { location.href = job.done; return; }
      } else {
        var msg = "failed";
        try { msg = JSON.parse(xhr.responseText).error || msg; } catch (e) {}
        if (xhr.status === 401) msg = "signed out";
        job.label.textContent = msg;
      }
      if (statusEl) statusEl.textContent = pending.length + " left to upload";
      next();
    };
    xhr.onerror = function () {
      busy = false;
      job.label.textContent = "no connection – retrying";
      pending.unshift(job);
      setTimeout(next, 4000);
    };
    xhr.send(fd);
  }

  // ---------- 1 photo per item vs 2+ photos of same item ----------
  var singleBox = document.getElementById("single-box");
  var multiBox = document.getElementById("multi-box");
  var stagedEl = document.getElementById("staged");
  var sendMultiBtn = document.getElementById("send-multi");
  var stagedFiles = [];

  document.querySelectorAll('input[name="photo_mode"]').forEach(function (radio) {
    radio.addEventListener("change", function () {
      var multi = radio.value === "multi" && radio.checked;
      if (singleBox) singleBox.style.display = multi ? "none" : "";
      if (multiBox) multiBox.style.display = multi ? "" : "none";
    });
  });

  function renderStaged() {
    if (!stagedEl || !sendMultiBtn) return;
    stagedEl.innerHTML = "";
    stagedFiles.forEach(function (f, idx) {
      var d = document.createElement("div");
      d.className = "q";
      var img = document.createElement("img");
      img.alt = "";
      try { img.src = URL.createObjectURL(f); } catch (e) {}
      var s = document.createElement("span");
      s.textContent = "Photo " + (idx + 1);
      var rm = document.createElement("button");
      rm.type = "button";
      rm.className = "rm";
      rm.textContent = "✕";
      rm.setAttribute("aria-label", "Remove photo " + (idx + 1));
      rm.addEventListener("click", function () { stagedFiles.splice(idx, 1); renderStaged(); });
      d.appendChild(img); d.appendChild(s); d.appendChild(rm);
      stagedEl.appendChild(d);
    });
    sendMultiBtn.style.display = stagedFiles.length ? "" : "none";
    sendMultiBtn.textContent = stagedFiles.length === 1
      ? "✓ Upload 1 photo (or add another view above)"
      : ("✓ Upload " + stagedFiles.length + " photos as one item");
  }

  document.querySelectorAll("input[type=file][data-stage-photo]").forEach(function (input) {
    input.addEventListener("change", function () {
      Array.prototype.forEach.call(input.files || [], function (f) {
        if (stagedFiles.length < 8) stagedFiles.push(f);
      });
      input.value = "";
      renderStaged();
    });
  });

  if (sendMultiBtn) {
    sendMultiBtn.addEventListener("click", function () {
      if (!stagedFiles.length) return;
      var batch = stagedFiles.slice();
      stagedFiles = [];
      renderStaged();
      var noteEl = sendMultiBtn.dataset.note ? document.querySelector(sendMultiBtn.dataset.note) : null;
      var voiceIdEl = sendMultiBtn.dataset.voiceId ? document.querySelector(sendMultiBtn.dataset.voiceId) : null;
      var waitingVoice = Boolean(voiceInFlight);
      var lbl = tile(batch[0], waitingVoice ? "waiting for voice…" : (batch.length + " photos · waiting"));
      var enqueue = function () {
        var noteVal = noteEl ? noteEl.value : "";
        var voiceVal = voiceIdEl ? voiceIdEl.value : "";
        lbl.textContent = batch.length + " photos · waiting";
        pending.push({ files: batch, url: "/api/intake", note: noteVal, voiceId: voiceVal, label: lbl });
        if (statusEl) statusEl.textContent = pending.length + " left to upload";
        next();
      };
      if (voiceInFlight) {
        voiceInFlight.finally(enqueue);
      } else {
        enqueue();
      }
    });
  }

  document.querySelectorAll("input[type=file][data-upload]").forEach(function (input) {
    input.addEventListener("change", function () {
      var files = Array.prototype.slice.call(input.files || []);
      if (!files.length) return;
      input.value = "";
      var noteEl = input.dataset.note ? document.querySelector(input.dataset.note) : null;
      var voiceIdEl = input.dataset.voiceId ? document.querySelector(input.dataset.voiceId) : null;
      var waitingVoice = Boolean(voiceInFlight);
      var labels = files.map(function (f) { return tile(f, waitingVoice ? "waiting for voice…" : "waiting"); });
      var enqueue = function () {
        var noteVal = noteEl ? noteEl.value : "";
        var voiceVal = voiceIdEl ? voiceIdEl.value : "";
        files.forEach(function (f, i) {
          labels[i].textContent = "waiting";
          pending.push({ file: f, url: input.dataset.upload, note: noteVal, voiceId: voiceVal, label: labels[i], done: input.dataset.done });
        });
        if (statusEl) statusEl.textContent = pending.length + " left to upload";
        next();
      };
      if (voiceInFlight) {
        voiceInFlight.finally(enqueue);
      } else {
        enqueue();
      }
    });
  });
})();

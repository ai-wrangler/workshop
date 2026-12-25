// Workshop: small helpers. Pages work without this script; it adds steppers, uploads and conveniences.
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
    document.querySelectorAll("#photo g[data-cand]").forEach(function (g) {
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
    var g = document.querySelector('#photo g[data-cand="' + b.dataset.toggleCv + '"]');
    var shown = false;
    g.querySelectorAll("[data-cv]").forEach(function (m) { shown = m.style.display === "none"; m.style.display = shown ? "" : "none"; });
    b.textContent = shown ? "Hide segmentation marks" : "Show segmentation marks";
    document.getElementById("photo").scrollIntoView({ behavior: "smooth" });
  });

  // uploads: each chosen or taken photo is sent at once, one after another, so you can keep shooting
  var queueEl = document.getElementById("queue");
  var statusEl = document.getElementById("queue-status");
  var pending = [];
  var busy = false;

  function tile(file) {
    var d = document.createElement("div");
    d.className = "q";
    var img = document.createElement("img");
    img.alt = "";
    try { img.src = URL.createObjectURL(file); } catch (e) {}
    var s = document.createElement("span");
    s.textContent = "waiting";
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
    fd.append("file", job.file, job.file.name || "photo.jpg");
    if (job.note) fd.append("note", job.note);
    var xhr = new XMLHttpRequest();
    xhr.open("POST", job.url);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.onprogress = function (e) { if (e.lengthComputable) job.label.textContent = Math.round(100 * e.loaded / e.total) + "%"; };
    xhr.onload = function () {
      busy = false;
      if (xhr.status >= 200 && xhr.status < 300) {
        job.label.textContent = "uploaded ✓";
        if (job.done) { location.href = job.done; return; }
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

  document.querySelectorAll("input[type=file][data-upload]").forEach(function (input) {
    input.addEventListener("change", function () {
      var noteEl = input.dataset.note ? document.querySelector(input.dataset.note) : null;
      Array.prototype.forEach.call(input.files, function (f) {
        pending.push({ file: f, url: input.dataset.upload, note: noteEl ? noteEl.value : "", label: tile(f), done: input.dataset.done });
      });
      input.value = "";
      if (statusEl) statusEl.textContent = pending.length + " left to upload";
      next();
    });
  });
})();

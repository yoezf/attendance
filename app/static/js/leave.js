/**
 * leave.js — Halaman Pengajuan Izin Karyawan
 *
 * I18N keys yang dibutuhkan (definisikan di template sebelum script ini):
 *   leaveOptional, leaveDay, leaveSubmitSuccess, leaveErrorRetry,
 *   leaveTimeout, leaveConnFailed, leaveCancelSuccess, leaveCancelFailed,
 *   leaveClose, leaveDefaultType
 */

(function () {
  "use strict";

  const I18N = window.I18N || {};

  /* ── Utilitas dasar ──────────────────────────────────────────── */
  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function fetchWithTimeout(url, options, ms) {
    ms = ms || 15000;
    var controller =
      typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer;
    if (controller) {
      options = Object.assign({}, options, { signal: controller.signal });
      timer = setTimeout(function () {
        controller.abort();
      }, ms);
    }
    return fetch(url, options).then(
      function (res) {
        if (timer) clearTimeout(timer);
        return res;
      },
      function (err) {
        if (timer) clearTimeout(timer);
        throw err;
      },
    );
  }

  /* ── Scroll lock ─────────────────────────────────────────────── */
  var _scrollLockCount = 0;
  function lockScroll() {
    _scrollLockCount++;
    document.body.style.overflow = "hidden";
  }
  function unlockScroll() {
    _scrollLockCount = Math.max(0, _scrollLockCount - 1);
    if (_scrollLockCount === 0) document.body.style.overflow = "";
  }
  window.addEventListener("pageshow", function () {
    _scrollLockCount = 0;
    document.body.style.overflow = "";
  });

  /* ── Abstraksi modal ─────────────────────────────────────────── */
  function openModal(overlay, focusEl) {
    overlay.classList.add("is-open");
    overlay.removeAttribute("aria-hidden");
    lockScroll();
    setTimeout(function () {
      var el =
        focusEl ||
        overlay.querySelector(
          "button:not([disabled]), input:not([disabled]), select, textarea",
        );
      if (el) el.focus();
    }, 50);
  }

  function closeModal(overlay, returnEl) {
    overlay.classList.remove("is-open");
    overlay.setAttribute("aria-hidden", "true");
    unlockScroll();
    if (returnEl)
      setTimeout(function () {
        returnEl.focus();
      }, 50);
  }

  /* ── Referensi elemen ────────────────────────────────────────── */
  var btnOpen = document.getElementById("btnOpenModal");
  var modalOverlay = document.getElementById("modalOverlay");
  var btnCloseModal = document.getElementById("btnCloseModal");
  var btnCancelModal = document.getElementById("btnCancelModal");
  var startInput = document.getElementById("startDate");
  var endInput = document.getElementById("endDate");
  var reasonArea = document.getElementById("reason");
  var reasonHint = document.getElementById("reasonHint");
  var durSummary = document.getElementById("durationSummary");
  var durText = document.getElementById("durationText");
  var extraOffInfo = document.getElementById("extraOffInfo");
  var btnSubmit = document.getElementById("btnSubmitLeave");
  var submitText = document.getElementById("submitText");
  var submitSpin = document.getElementById("submitSpinner");
  var typeError = document.getElementById("typeError");
  var startError = document.getElementById("startError");
  var endError = document.getElementById("endError");
  var reasonError = document.getElementById("reasonError");
  var cancelOverlay = document.getElementById("cancelOverlay");
  var btnCloseCancelMd = document.getElementById("btnCloseCancelModal");
  var btnKeepLeave = document.getElementById("btnKeepLeave");
  var btnConfirmCancel = document.getElementById("btnConfirmCancel");
  var cancelTypeName = document.getElementById("cancelTypeName");
  var cancelText = document.getElementById("cancelText");
  var cancelSpin = document.getElementById("cancelSpinner");
  var statusTabs = document.getElementById("statusTabs");
  var cancelTargetId = null;

  if (modalOverlay) modalOverlay.setAttribute("aria-hidden", "true");
  if (cancelOverlay) cancelOverlay.setAttribute("aria-hidden", "true");

  /* ── Modal pengajuan ─────────────────────────────────────────── */
  function doOpenLeaveModal() {
    resetLeaveForm();
    openModal(modalOverlay);
  }
  function doCloseLeaveModal() {
    closeModal(modalOverlay, btnOpen);
  }

  if (btnOpen) btnOpen.addEventListener("click", doOpenLeaveModal);
  if (btnCloseModal) btnCloseModal.addEventListener("click", doCloseLeaveModal);
  if (btnCancelModal)
    btnCancelModal.addEventListener("click", doCloseLeaveModal);
  if (modalOverlay)
    modalOverlay.addEventListener("click", function (e) {
      if (e.target === modalOverlay) doCloseLeaveModal();
    });

  /* ── Modal konfirmasi batalkan ───────────────────────────────── */
  function doOpenCancelModal(id, typeName) {
    cancelTargetId = id;
    if (cancelTypeName) cancelTypeName.textContent = typeName;
    setCancelLoading(false);
    openModal(cancelOverlay, btnConfirmCancel);
  }
  function doCloseCancelModal() {
    cancelTargetId = null;
    closeModal(cancelOverlay);
  }

  if (btnCloseCancelMd)
    btnCloseCancelMd.addEventListener("click", doCloseCancelModal);
  if (btnKeepLeave) btnKeepLeave.addEventListener("click", doCloseCancelModal);
  if (cancelOverlay)
    cancelOverlay.addEventListener("click", function (e) {
      if (e.target === cancelOverlay) doCloseCancelModal();
    });

  /* ── Escape key ──────────────────────────────────────────────── */
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if (cancelOverlay && cancelOverlay.classList.contains("is-open"))
      doCloseCancelModal();
    else if (modalOverlay && modalOverlay.classList.contains("is-open"))
      doCloseLeaveModal();
  });

  /* ── Jenis izin radio cards ──────────────────────────────────── */
  var typeRadios = document.querySelectorAll('input[name="leave_type"]');
  typeRadios.forEach(function (radio) {
    radio.addEventListener("change", function () {
      if (typeError) typeError.hidden = true;
      if (extraOffInfo) extraOffInfo.hidden = this.value !== "extra_off";
      if (reasonHint)
        reasonHint.textContent =
          this.value === "sick" ? I18N.leaveOptional || "(opsional)" : "";
      recalcDuration();
    });
  });

  function getSelectedType() {
    var checked = document.querySelector('input[name="leave_type"]:checked');
    return checked ? checked.value : null;
  }

  /* ── Kalkulasi durasi ────────────────────────────────────────── */
  function parseDateUTC(str) {
    if (!str) return NaN;
    var p = str.split("-");
    return Date.UTC(+p[0], +p[1] - 1, +p[2]);
  }

  function recalcDuration() {
    if (!startInput || !endInput || !durSummary || !durText) return;
    var startMs = parseDateUTC(startInput.value);
    var endMs = parseDateUTC(endInput.value);
    if (isNaN(startMs) || isNaN(endMs) || endMs < startMs) {
      durSummary.hidden = true;
      return;
    }
    var days = Math.round((endMs - startMs) / 86400000) + 1;
    durText.textContent = days + " " + (I18N.leaveDay || "hari");
    durSummary.hidden = false;
  }

  if (startInput) {
    startInput.addEventListener("change", function () {
      if (endInput && endInput.value && endInput.value < this.value)
        endInput.value = this.value;
      if (endInput) endInput.min = this.value;
      if (startError) startError.hidden = true;
      recalcDuration();
    });
  }
  if (endInput) {
    endInput.addEventListener("change", function () {
      if (endError) endError.hidden = true;
      recalcDuration();
    });
  }
  if (reasonArea) {
    reasonArea.addEventListener("input", function () {
      if (reasonError && this.value.trim()) reasonError.hidden = true;
    });
  }

  /* ── Validasi form ───────────────────────────────────────────── */
  function validateLeaveForm() {
    var valid = true;
    if (!getSelectedType()) {
      if (typeError) typeError.hidden = false;
      valid = false;
    } else {
      if (typeError) typeError.hidden = true;
    }
    if (!startInput || !startInput.value) {
      if (startError) startError.hidden = false;
      valid = false;
    } else {
      if (startError) startError.hidden = true;
    }
    var s = startInput ? startInput.value : "";
    var e = endInput ? endInput.value : "";
    if (!e || (s && e < s)) {
      if (endError) endError.hidden = false;
      valid = false;
    } else {
      if (endError) endError.hidden = true;
    }
    var reason = reasonArea ? reasonArea.value.trim() : "";
    if (!reason) {
      if (reasonError) reasonError.hidden = false;
      valid = false;
    } else {
      if (reasonError) reasonError.hidden = true;
    }
    return valid;
  }

  /* ── Reset form ──────────────────────────────────────────────── */
  function resetLeaveForm() {
    typeRadios.forEach(function (r) {
      r.checked = false;
    });
    if (startInput) startInput.value = "";
    if (endInput) endInput.value = "";
    if (reasonArea) reasonArea.value = "";
    if (typeError) typeError.hidden = true;
    if (startError) startError.hidden = true;
    if (endError) endError.hidden = true;
    if (reasonError) reasonError.hidden = true;
    if (durSummary) durSummary.hidden = true;
    if (extraOffInfo) extraOffInfo.hidden = true;
    if (reasonHint) reasonHint.textContent = "";
    setSubmitLoading(false);
  }

  /* ── Submit pengajuan ────────────────────────────────────────── */
  function setSubmitLoading(loading) {
    if (!btnSubmit) return;
    btnSubmit.disabled = loading;
    if (submitText) submitText.hidden = loading;
    if (submitSpin) submitSpin.hidden = !loading;
  }

  if (btnSubmit) {
    btnSubmit.addEventListener("click", function () {
      if (!validateLeaveForm()) return;
      setSubmitLoading(true);

      fetchWithTimeout("/employee/leave", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken(),
        },
        body: JSON.stringify({
          leave_type: getSelectedType(),
          start_date: startInput ? startInput.value : "",
          end_date: endInput ? endInput.value : "",
          reason: reasonArea ? reasonArea.value.trim() : "",
        }),
      })
        .then(function (res) {
          return res.json().then(function (data) {
            return { ok: res.ok, data };
          });
        })
        .then(function (r) {
          if (r.ok) {
            doCloseLeaveModal();
            showToast(
              r.data.message ||
                I18N.leaveSubmitSuccess ||
                "Pengajuan berhasil dikirim.",
              "success",
            );
            setTimeout(function () {
              location.reload();
            }, 900);
          } else {
            showToast(
              r.data.message ||
                I18N.leaveErrorRetry ||
                "Terjadi kesalahan. Silakan coba lagi.",
              "danger",
            );
            setSubmitLoading(false);
          }
        })
        .catch(function (err) {
          showToast(
            err && err.name === "AbortError"
              ? I18N.leaveTimeout ||
                  "Permintaan timeout. Periksa koneksi internet."
              : I18N.leaveConnFailed || "Gagal terhubung ke server.",
            "danger",
          );
          setSubmitLoading(false);
        });
    });
  }

  /* ── Filter tabel ────────────────────────────────────────────── */
  if (statusTabs) {
    statusTabs.addEventListener("click", function (e) {
      var tab = e.target.closest(".tab");
      if (!tab) return;
      statusTabs.querySelectorAll(".tab").forEach(function (t) {
        t.classList.remove("active");
        t.setAttribute("aria-selected", "false");
      });
      tab.classList.add("active");
      tab.setAttribute("aria-selected", "true");
      var filter = tab.dataset.filter;
      document.querySelectorAll("#leaveTable tbody tr").forEach(function (row) {
        row.classList.toggle(
          "row-hidden",
          filter !== "all" && row.dataset.status !== filter,
        );
      });
    });
  }

  /* ── Batalkan pengajuan ──────────────────────────────────────── */
  document.addEventListener("click", function (e) {
    var btn = e.target.closest(".btn-cancel-leave");
    if (!btn) return;
    doOpenCancelModal(
      btn.dataset.id,
      btn.dataset.type || I18N.leaveDefaultType || "izin",
    );
  });

  function setCancelLoading(loading) {
    if (!btnConfirmCancel) return;
    btnConfirmCancel.disabled = loading;
    if (cancelText) cancelText.hidden = loading;
    if (cancelSpin) cancelSpin.hidden = !loading;
  }

  if (btnConfirmCancel) {
    btnConfirmCancel.addEventListener("click", function () {
      if (!cancelTargetId) return;
      setCancelLoading(true);

      fetchWithTimeout("/employee/leave/" + cancelTargetId + "/cancel", {
        method: "POST",
        headers: { "X-CSRFToken": csrfToken() },
      })
        .then(function (res) {
          return res.json().then(function (data) {
            return { ok: res.ok, data };
          });
        })
        .then(function (r) {
          if (r.ok) {
            doCloseCancelModal();
            showToast(
              r.data.message ||
                I18N.leaveCancelSuccess ||
                "Pengajuan dibatalkan.",
              "success",
            );
            setTimeout(function () {
              location.reload();
            }, 900);
          } else {
            showToast(
              r.data.message ||
                I18N.leaveCancelFailed ||
                "Gagal membatalkan pengajuan.",
              "danger",
            );
            setCancelLoading(false);
          }
        })
        .catch(function (err) {
          showToast(
            err && err.name === "AbortError"
              ? I18N.leaveTimeout || "Permintaan timeout."
              : I18N.leaveConnFailed || "Gagal terhubung ke server.",
            "danger",
          );
          setCancelLoading(false);
        });
    });
  }

  /* ── Toast notifikasi ────────────────────────────────────────── */
  function showToast(message, category) {
    var wrap = document.querySelector(".flash-wrap");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.className = "flash-wrap";
      var main = document.getElementById("main-content");
      (main || document.body).insertBefore(
        wrap,
        (main || document.body).firstChild,
      );
    }
    var flash = document.createElement("div");
    flash.className = "flash flash-" + category;
    flash.setAttribute("role", "alert");
    flash.setAttribute("aria-live", "polite");

    var msgSpan = document.createElement("span");
    msgSpan.textContent = message;

    var closeBtn = document.createElement("button");
    closeBtn.className = "flash-close";
    closeBtn.setAttribute("aria-label", I18N.leaveClose || "Tutup");
    closeBtn.textContent = "\u00d7";
    closeBtn.addEventListener("click", function () {
      flash.remove();
    });

    flash.appendChild(msgSpan);
    flash.appendChild(closeBtn);
    wrap.appendChild(flash);
    setTimeout(function () {
      if (flash.parentNode) flash.remove();
    }, 5000);
  }
})();

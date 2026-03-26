/**
 * corrections.js — Koreksi Absensi (Manager)
 *
 * Fitur baru:
 *  1. Status otomatis: dihitung dari jam check-in vs jam kerja kantor
 *     (work_start + late_tolerance_minutes). Badge "otomatis" muncul.
 *  2. Absensi manual: jika log tidak ada, tampilkan step2b untuk
 *     membuat AttendanceLog baru via POST /manager/corrections/create-log
 */

(function () {
  "use strict";

  /* ── Helpers ────────────────────────────────────────────── */
  const CSRF = () =>
    document.querySelector('meta[name="csrf-token"]')?.content || "";

  const qs = (sel, ctx = document) => ctx.querySelector(sel);
  const show = (el) => {
    el.style.display = "";
  };
  const hide = (el) => {
    el.style.display = "none";
  };

  const STATUS_LABEL = {
    present: "Hadir",
    late: "Terlambat",
    absent: "Tidak Hadir",
    sick: "Sakit",
    day_off: "Libur",
    extra_off: "Izin",
    remote: "Remote",
  };

  /* ── Hitung status otomatis dari jam check-in ───────────
   *  work_start: "HH:MM", late_tolerance: menit (integer)
   *  check_in:   "HH:MM"
   *  Return: "present" | "late" | null (jika input tidak valid)
   */
  function calcAutoStatus(checkIn, workStart, lateTolerance) {
    if (!checkIn || !workStart) return null;

    const [ciH, ciM] = checkIn.split(":").map(Number);
    const [wsH, wsM] = workStart.split(":").map(Number);
    if (isNaN(ciH) || isNaN(wsH)) return null;

    const ciMinutes = ciH * 60 + ciM;
    const wsMinutes = wsH * 60 + wsM;
    const tol = parseInt(lateTolerance) || 0;

    return ciMinutes <= wsMinutes + tol ? "present" : "late";
  }

  /* Format "HH:MM" → "08.00" untuk label */
  function fmtTime(t) {
    return t ? t.replace(":", ".") : "—";
  }

  /* ═══════════════════════════════════════════════════════
     MODAL: Koreksi Baru
  ════════════════════════════════════════════════════════ */
  const modalCorr = qs("#modalCorr");
  const btnOpenCorr = qs("#btnOpenCorr");
  const btnCloseCorr = qs("#btnCloseCorr");
  const btnCancelCorr = qs("#btnCancelCorr");

  const corrEmployee = qs("#corrEmployee");
  const corrDate = qs("#corrDate");
  const btnLoadLog = qs("#btnLoadLog");
  const loadSpinner = qs("#loadSpinner");

  const step1 = qs("#step1");
  const step2 = qs("#step2");
  const step2b = qs("#step2b");
  const notFoundNotice = qs("#notFoundNotice");
  const notFoundMsg = qs("#notFoundMsg");

  // Step 2 (koreksi)
  const previewIn = qs("#previewIn");
  const previewOut = qs("#previewOut");
  const previewStatus = qs("#previewStatus");
  const corrAttendanceId = qs("#corrAttendanceId");
  const officeInfo = qs("#officeInfo");
  const officeInfoText = qs("#officeInfoText");
  const corrNewIn = qs("#corrNewIn");
  const corrNewOut = qs("#corrNewOut");
  const corrNewStatus = qs("#corrNewStatus");
  const autoStatusBadge = qs("#autoStatusBadge");
  const autoStatusHint = qs("#autoStatusHint");
  const corrReason = qs("#corrReason");
  const corrError = qs("#corrError");
  const btnSubmitCorr = qs("#btnSubmitCorr");
  const submitSpinner = qs("#submitSpinner");

  // Step 2b (buat baru)
  const officeInfoB = qs("#officeInfoB");
  const officeInfoTextB = qs("#officeInfoTextB");
  const newLogIn = qs("#newLogIn");
  const newLogOut = qs("#newLogOut");
  const newLogStatus = qs("#newLogStatus");
  const autoStatusBadgeB = qs("#autoStatusBadgeB");
  const autoStatusHintB = qs("#autoStatusHintB");
  const newLogReason = qs("#newLogReason");
  const newLogError = qs("#newLogError");
  const btnSubmitNew = qs("#btnSubmitNew");
  const submitNewSpinner = qs("#submitNewSpinner");

  // State kantor aktif
  let _officeWorkStart = null; // "HH:MM"
  let _officeTolerance = 0; // menit
  let _officeUserId = null; // user_id yg sedang dicari

  /* ── Enable "Cari" saat keduanya terisi ──────────────── */
  function updateLoadBtn() {
    btnLoadLog.disabled = !(corrEmployee.value && corrDate.value);
  }
  corrEmployee.addEventListener("change", updateLoadBtn);
  corrDate.addEventListener("input", updateLoadBtn);

  /* ── Set max date = today ─────────────────────────────── */
  corrDate.max = new Date().toISOString().split("T")[0];

  /* ── Open / Close ─────────────────────────────────────── */
  function openModal() {
    resetModal();
    modalCorr.classList.add("open");
    corrEmployee.focus();
  }

  function closeModal() {
    modalCorr.classList.remove("open");
  }

  function resetModal() {
    corrEmployee.value = "";
    corrDate.value = "";
    btnLoadLog.disabled = true;
    hide(step2);
    hide(step2b);
    hide(notFoundNotice);
    hide(btnSubmitCorr);
    hide(btnSubmitNew);
    hide(officeInfo);
    hide(officeInfoB);
    hide(autoStatusBadge);
    hide(autoStatusHint);
    hide(autoStatusBadgeB);
    hide(autoStatusHintB);
    corrError.style.display = "none";
    newLogError.style.display = "none";
    corrNewIn.value = "";
    corrNewOut.value = "";
    corrNewStatus.value = "";
    corrReason.value = "";
    newLogIn.value = "";
    newLogOut.value = "";
    newLogStatus.value = "present";
    newLogReason.value = "";
    corrAttendanceId.value = "";
    _officeWorkStart = null;
    _officeTolerance = 0;
  }

  btnOpenCorr.addEventListener("click", openModal);
  btnCloseCorr.addEventListener("click", closeModal);
  btnCancelCorr.addEventListener("click", closeModal);
  modalCorr.addEventListener("click", (e) => {
    if (e.target === modalCorr) closeModal();
  });

  /* ── Step 1: Cari data absensi ───────────────────────── */
  btnLoadLog.addEventListener("click", async () => {
    const userId = corrEmployee.value;
    const date = corrDate.value;
    if (!userId || !date) return;

    hide(step2);
    hide(step2b);
    hide(notFoundNotice);
    corrError.style.display = "none";
    newLogError.style.display = "none";
    hide(btnSubmitCorr);
    hide(btnSubmitNew);

    loadSpinner.style.display = "inline-block";
    btnLoadLog.disabled = true;

    try {
      const res = await fetch(
        `/manager/attendance-log?user_id=${encodeURIComponent(userId)}&date=${encodeURIComponent(date)}`,
        { headers: { "X-CSRFToken": CSRF() } },
      );
      const data = await res.json();

      // Simpan info kantor untuk kalkulasi status otomatis
      if (data.work_start) {
        _officeWorkStart = data.work_start;
        _officeTolerance = data.late_tolerance || 0;
        const label = `Jam kerja kantor: ${fmtTime(data.work_start)} — toleransi telat ${_officeTolerance} menit`;
        officeInfoText.textContent = label;
        officeInfoTextB.textContent = label;
        show(officeInfo);
        show(officeInfoB);
      }

      if (res.ok && data.id) {
        // ── Log ditemukan → step 2 (koreksi) ──
        previewIn.textContent = data.check_in || "—";
        previewOut.textContent = data.check_out || "—";
        previewStatus.textContent =
          STATUS_LABEL[data.status] || data.status || "—";
        corrAttendanceId.value = data.id;

        // Pre-fill & hitung status otomatis
        if (data.check_in && data.check_in !== "—") {
          corrNewIn.value = data.check_in;
          _applyAutoStatus(
            corrNewIn.value,
            corrNewStatus,
            autoStatusBadge,
            autoStatusHint,
          );
        }
        if (data.check_out && data.check_out !== "—")
          corrNewOut.value = data.check_out;

        show(step2);
        show(btnSubmitCorr);
        btnSubmitCorr.disabled = true; // aktif setelah alasan diisi
      } else if (res.status === 404 && data.no_log) {
        // ── Log tidak ada → step 2b (buat baru) ──
        show(step2b);
        show(btnSubmitNew);
        btnSubmitNew.disabled = true;

        // Saran status default berdasarkan jam kerja
        if (_officeWorkStart) {
          newLogStatus.value = "present";
        }
      } else {
        // Error lain (karyawan tidak punya kantor, dsb)
        notFoundMsg.textContent = data.message || "Terjadi kesalahan.";
        show(notFoundNotice);
      }
    } catch {
      notFoundMsg.textContent = "Gagal mengambil data. Periksa koneksi Anda.";
      show(notFoundNotice);
    } finally {
      loadSpinner.style.display = "none";
      btnLoadLog.disabled = false;
    }
  });

  /* ── Auto-status saat check-in berubah (step2) ────────── */
  corrNewIn.addEventListener("input", () => {
    _applyAutoStatus(
      corrNewIn.value,
      corrNewStatus,
      autoStatusBadge,
      autoStatusHint,
    );
  });

  /* ── Auto-status saat check-in berubah (step2b) ──────── */
  newLogIn.addEventListener("input", () => {
    _applyAutoStatus(
      newLogIn.value,
      newLogStatus,
      autoStatusBadgeB,
      autoStatusHintB,
    );
    // Aktifkan tombol hanya jika jam diisi
    btnSubmitNew.disabled = !newLogIn.value || !newLogReason.value.trim();
  });

  function _applyAutoStatus(checkInVal, statusSelect, badgeEl, hintEl) {
    if (!checkInVal || !_officeWorkStart) {
      hide(badgeEl);
      hide(hintEl);
      return;
    }
    const auto = calcAutoStatus(checkInVal, _officeWorkStart, _officeTolerance);
    if (auto) {
      statusSelect.value = auto;
      show(badgeEl);
      const late =
        auto === "late"
          ? ` (terlambat dari jam ${fmtTime(_officeWorkStart)} + ${_officeTolerance}m toleransi)`
          : ` (tepat waktu, masuk sebelum ${fmtTime(_officeWorkStart)} + ${_officeTolerance}m)`;
      hintEl.textContent = `Status dihitung otomatis${late}`;
      show(hintEl);
    } else {
      hide(badgeEl);
      hide(hintEl);
    }
  }

  /* ── Aktifkan tombol simpan koreksi (step2) ──────────── */
  corrReason.addEventListener("input", () => {
    btnSubmitCorr.disabled = corrReason.value.trim().length === 0;
  });

  /* ── Aktifkan tombol buat absensi baru (step2b) ──────── */
  newLogReason.addEventListener("input", () => {
    btnSubmitNew.disabled = !newLogIn.value || !newLogReason.value.trim();
  });

  /* ── Submit: Simpan koreksi log yang ADA ─────────────── */
  btnSubmitCorr.addEventListener("click", async () => {
    const id = corrAttendanceId.value;
    const reason = corrReason.value.trim();
    if (!id || !reason) return;

    corrError.style.display = "none";
    submitSpinner.style.display = "inline-block";
    btnSubmitCorr.disabled = true;

    const payload = { attendance_id: id, reason };
    if (corrNewIn.value) payload.new_check_in = corrNewIn.value;
    if (corrNewOut.value) payload.new_check_out = corrNewOut.value;
    if (corrNewStatus.value) payload.new_status = corrNewStatus.value;

    try {
      const res = await fetch("/manager/corrections", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": CSRF() },
        body: JSON.stringify(payload),
      });
      const data = await res.json();

      if (res.ok && data.status === "ok") {
        closeModal();
        window.location.reload();
      } else {
        corrError.textContent = data.message || "Terjadi kesalahan.";
        corrError.style.display = "block";
        submitSpinner.style.display = "none";
        btnSubmitCorr.disabled = false;
      }
    } catch {
      corrError.textContent = "Gagal mengirim. Periksa koneksi Anda.";
      corrError.style.display = "block";
      submitSpinner.style.display = "none";
      btnSubmitCorr.disabled = false;
    }
  });

  /* ── Submit: Buat absensi baru (log tidak ada) ────────── */
  btnSubmitNew.addEventListener("click", async () => {
    const userId = corrEmployee.value;
    const date = corrDate.value;
    const reason = newLogReason.value.trim();

    if (!userId || !date || !newLogIn.value || !reason) {
      newLogError.textContent =
        "Karyawan, tanggal, jam check-in, dan alasan wajib diisi.";
      newLogError.style.display = "block";
      return;
    }

    newLogError.style.display = "none";
    submitNewSpinner.style.display = "inline-block";
    btnSubmitNew.disabled = true;

    const payload = {
      user_id: userId,
      work_date: date,
      check_in: newLogIn.value,
      check_out: newLogOut.value || null,
      status: newLogStatus.value,
      reason: reason,
    };

    try {
      const res = await fetch("/manager/corrections/create-log", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": CSRF() },
        body: JSON.stringify(payload),
      });
      const data = await res.json();

      if (res.ok && data.status === "ok") {
        closeModal();
        window.location.reload();
      } else {
        newLogError.textContent = data.message || "Terjadi kesalahan.";
        newLogError.style.display = "block";
        submitNewSpinner.style.display = "none";
        btnSubmitNew.disabled = false;
      }
    } catch {
      newLogError.textContent = "Gagal mengirim. Periksa koneksi Anda.";
      newLogError.style.display = "block";
      submitNewSpinner.style.display = "none";
      btnSubmitNew.disabled = false;
    }
  });

  /* ── Escape key ──────────────────────────────────────── */
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (modalCorr.classList.contains("open")) closeModal();
    if (modalDetail.classList.contains("open")) closeDetailModal();
  });

  /* ═══════════════════════════════════════════════════════
     MODAL: Detail Koreksi
  ════════════════════════════════════════════════════════ */
  const modalDetail = qs("#modalDetail");
  const btnCloseDetail = qs("#btnCloseDetail");
  const btnCloseDetail2 = qs("#btnCloseDetail2");

  function openDetailModal(btn) {
    qs("#detEmployee").textContent = btn.dataset.employee || "—";
    qs("#detDate").textContent = btn.dataset.date || "—";
    qs("#detCorrector").textContent = btn.dataset.corrector || "—";
    qs("#detCreated").textContent = btn.dataset.created || "—";
    qs("#detOldIn").textContent = btn.dataset.oldIn || "—";
    qs("#detOldOut").textContent = btn.dataset.oldOut || "—";
    qs("#detOldStatus").textContent =
      STATUS_LABEL[btn.dataset.oldStatus] || btn.dataset.oldStatus || "—";
    qs("#detNewIn").textContent = btn.dataset.newIn || "—";
    qs("#detNewOut").textContent = btn.dataset.newOut || "—";
    qs("#detNewStatus").textContent =
      STATUS_LABEL[btn.dataset.newStatus] || btn.dataset.newStatus || "—";
    qs("#detReason").textContent = btn.dataset.reason || "—";
    modalDetail.classList.add("open");
  }

  function closeDetailModal() {
    modalDetail.classList.remove("open");
  }

  btnCloseDetail.addEventListener("click", closeDetailModal);
  btnCloseDetail2.addEventListener("click", closeDetailModal);
  modalDetail.addEventListener("click", (e) => {
    if (e.target === modalDetail) closeDetailModal();
  });

  qs("#corrBody").addEventListener("click", (e) => {
    const btn = e.target.closest(".btn-detail-corr");
    if (btn) openDetailModal(btn);
  });

  /* ═══════════════════════════════════════════════════════
     FILTER tabel
  ════════════════════════════════════════════════════════ */
  const corrSearch = qs("#corrSearch");
  const corrStatusFilter = qs("#corrStatusFilter");
  const corrBody = qs("#corrBody");
  const corrCount = qs("#corrCount");
  const noResults = qs("#noResults");

  function filterTable() {
    const q = corrSearch.value.trim().toLowerCase();
    const statusV = corrStatusFilter.value;
    const rows = Array.from(corrBody.querySelectorAll("tr[data-name]"));
    let visible = 0;

    rows.forEach((row) => {
      const nameMatch =
        !q || (row.dataset.name || "").toLowerCase().includes(q);
      const statusMatch = !statusV || (row.dataset.status || "") === statusV;
      if (nameMatch && statusMatch) {
        row.style.display = "";
        visible++;
      } else {
        row.style.display = "none";
      }
    });

    corrCount.textContent = `${visible} entri`;
    visible === 0 && rows.length > 0 ? show(noResults) : hide(noResults);
  }

  corrSearch.addEventListener("input", filterTable);
  corrStatusFilter.addEventListener("change", filterTable);
  corrCount.textContent = `${corrBody.querySelectorAll("tr[data-name]").length} entri`;
})();

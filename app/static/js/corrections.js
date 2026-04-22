/**
 * corrections.js — Koreksi Absensi (Manager)
 *
 * I18N keys yang dibutuhkan (definisikan di template sebelum script ini):
 *   corrStatusPresent, corrStatusLate, corrStatusAbsent, corrStatusSick,
 *   corrStatusDayOff, corrStatusExtraOff, corrStatusRemote
 *   corrError, corrFetchFailed, corrSubmitFailed
 *   corrOfficeHoursLabel  (template: "{start} — toleransi telat {tol} menit")
 *   corrAutoStatus        ("Status dihitung otomatis")
 *   corrLateSuffix        (template: "(terlambat dari jam {start} + {tol}m toleransi)")
 *   corrOnTimeSuffix      (template: "(tepat waktu, masuk sebelum {start} + {tol}m)")
 *   corrRequiredFields
 *   corrEntries           (template: "{n} entri")
 */

(function () {
  "use strict";

  const I18N = window.I18N || {};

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
    present: I18N.corrStatusPresent || "Hadir",
    late: I18N.corrStatusLate || "Terlambat",
    absent: I18N.corrStatusAbsent || "Tidak Hadir",
    sick: I18N.corrStatusSick || "Sakit",
    day_off: I18N.corrStatusDayOff || "Libur",
    extra_off: I18N.corrStatusExtraOff || "Izin",
    remote: I18N.corrStatusRemote || "Remote",
  };

  /* ── Hitung status otomatis ──────────────────────────────── */
  function calcAutoStatus(checkIn, workStart, lateTolerance) {
    if (!checkIn || !workStart) return null;
    const [ciH, ciM] = checkIn.split(":").map(Number);
    const [wsH, wsM] = workStart.split(":").map(Number);
    if (isNaN(ciH) || isNaN(wsH)) return null;
    const tol = parseInt(lateTolerance) || 0;
    return ciH * 60 + ciM <= wsH * 60 + wsM + tol ? "present" : "late";
  }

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

  const corrEmployee = qs("#corrEmployee"); // hidden input (stores user_id)
  const corrEmpSearch = qs("#corrEmpSearch"); // visible text input
  const empSearchClear = qs("#empSearchClear");
  const empDropdown = qs("#empDropdown");
  const empDropdownEmpty = qs("#empDropdownEmpty");
  const empItems = Array.from(
    empDropdown?.querySelectorAll(".emp-dropdown-item") || [],
  );

  // ── Searchable employee combobox ───────────────────────
  let _empFocusIdx = -1;

  function openDropdown() {
    empDropdown.style.display = "";
    filterDropdown(corrEmpSearch.value);
  }

  function closeDropdown() {
    empDropdown.style.display = "none";
    _empFocusIdx = -1;
  }

  function filterDropdown(q) {
    const term = q.trim().toLowerCase();
    let visible = 0;
    empItems.forEach((item) => {
      const match = !term || (item.dataset.search || "").includes(term);
      item.style.display = match ? "" : "none";
      if (match) visible++;
    });
    empDropdownEmpty.style.display = visible === 0 ? "" : "none";
    _empFocusIdx = -1;
    empItems.forEach((i) => i.classList.remove("focused"));
  }

  function selectEmployee(id, name) {
    corrEmployee.value = id;
    corrEmpSearch.value = name;
    empSearchClear.style.display = id ? "" : "none";
    closeDropdown();
    updateLoadBtn();
  }

  corrEmpSearch.addEventListener("focus", () => openDropdown());

  corrEmpSearch.addEventListener("input", () => {
    // Clear selection when user types manually
    if (corrEmployee.value) {
      corrEmployee.value = "";
      empSearchClear.style.display = "none";
      updateLoadBtn();
    }
    openDropdown();
    filterDropdown(corrEmpSearch.value);
  });

  corrEmpSearch.addEventListener("keydown", (e) => {
    const visible = empItems.filter((i) => i.style.display !== "none");
    if (e.key === "ArrowDown") {
      e.preventDefault();
      _empFocusIdx = Math.min(_empFocusIdx + 1, visible.length - 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      _empFocusIdx = Math.max(_empFocusIdx - 1, 0);
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (_empFocusIdx >= 0 && visible[_empFocusIdx]) {
        const item = visible[_empFocusIdx];
        selectEmployee(item.dataset.id, item.dataset.name);
      }
      return;
    } else if (e.key === "Escape") {
      closeDropdown();
      return;
    } else {
      return;
    }
    visible.forEach((i, idx) => {
      i.classList.toggle("focused", idx === _empFocusIdx);
      if (idx === _empFocusIdx) i.scrollIntoView({ block: "nearest" });
    });
  });

  empDropdown.addEventListener("mousedown", (e) => {
    const item = e.target.closest(".emp-dropdown-item");
    if (item) {
      e.preventDefault(); // prevent blur before click
      selectEmployee(item.dataset.id, item.dataset.name);
    }
  });

  empSearchClear.addEventListener("click", () => {
    selectEmployee("", "");
    corrEmpSearch.value = "";
    corrEmpSearch.focus();
    openDropdown();
  });

  // Close on outside click
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#empSearchWrap")) closeDropdown();
  });

  const corrDate = qs("#corrDate");
  const btnLoadLog = qs("#btnLoadLog");
  const loadSpinner = qs("#loadSpinner");

  const step1 = qs("#step1");
  const step2 = qs("#step2");
  const step2b = qs("#step2b");
  const notFoundNotice = qs("#notFoundNotice");
  const notFoundMsg = qs("#notFoundMsg");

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

  let _officeWorkStart = null;
  let _officeTolerance = 0;

  function updateLoadBtn() {
    btnLoadLog.disabled = !(corrEmployee.value && corrDate.value);
  }
  corrEmployee.addEventListener("change", updateLoadBtn);
  corrDate.addEventListener("input", updateLoadBtn);
  corrDate.max = new Date().toISOString().split("T")[0];

  function openModal() {
    resetModal();
    modalCorr.classList.add("open");
    corrEmpSearch.focus();
  }
  function closeModal() {
    modalCorr.classList.remove("open");
  }

  function resetModal() {
    corrEmployee.value = "";
    corrEmpSearch.value = "";
    empSearchClear.style.display = "none";
    closeDropdown();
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

      if (data.work_start) {
        _officeWorkStart = data.work_start;
        _officeTolerance = data.late_tolerance || 0;
        const label = (
          I18N.corrOfficeHoursLabel ||
          "Jam kerja kantor: {start} — toleransi telat {tol} menit"
        )
          .replace("{start}", fmtTime(data.work_start))
          .replace("{tol}", _officeTolerance);
        officeInfoText.textContent = label;
        officeInfoTextB.textContent = label;
        show(officeInfo);
        show(officeInfoB);
      }

      if (res.ok && data.id) {
        previewIn.textContent = data.check_in || "—";
        previewOut.textContent = data.check_out || "—";
        previewStatus.textContent =
          STATUS_LABEL[data.status] || data.status || "—";
        corrAttendanceId.value = data.id;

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
        btnSubmitCorr.disabled = true;
      } else if (res.status === 404 && data.no_log) {
        show(step2b);
        show(btnSubmitNew);
        btnSubmitNew.disabled = true;
        if (_officeWorkStart) newLogStatus.value = "present";
      } else {
        notFoundMsg.textContent =
          data.message || I18N.corrError || "Terjadi kesalahan.";
        show(notFoundNotice);
      }
    } catch {
      notFoundMsg.textContent =
        I18N.corrFetchFailed || "Gagal mengambil data. Periksa koneksi Anda.";
      show(notFoundNotice);
    } finally {
      loadSpinner.style.display = "none";
      btnLoadLog.disabled = false;
    }
  });

  /* ── Auto-status ──────────────────────────────────────── */
  corrNewIn.addEventListener("input", () =>
    _applyAutoStatus(
      corrNewIn.value,
      corrNewStatus,
      autoStatusBadge,
      autoStatusHint,
    ),
  );
  newLogIn.addEventListener("input", () => {
    _applyAutoStatus(
      newLogIn.value,
      newLogStatus,
      autoStatusBadgeB,
      autoStatusHintB,
    );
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
      const suffix =
        auto === "late"
          ? (
              I18N.corrLateSuffix ||
              "(terlambat dari jam {start} + {tol}m toleransi)"
            )
              .replace("{start}", fmtTime(_officeWorkStart))
              .replace("{tol}", _officeTolerance)
          : (
              I18N.corrOnTimeSuffix ||
              "(tepat waktu, masuk sebelum {start} + {tol}m)"
            )
              .replace("{start}", fmtTime(_officeWorkStart))
              .replace("{tol}", _officeTolerance);
      hintEl.textContent =
        (I18N.corrAutoStatus || "Status dihitung otomatis") + " " + suffix;
      show(hintEl);
    } else {
      hide(badgeEl);
      hide(hintEl);
    }
  }

  corrReason.addEventListener("input", () => {
    btnSubmitCorr.disabled = corrReason.value.trim().length === 0;
  });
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
        corrError.textContent =
          data.message || I18N.corrError || "Terjadi kesalahan.";
        corrError.style.display = "block";
        submitSpinner.style.display = "none";
        btnSubmitCorr.disabled = false;
      }
    } catch {
      corrError.textContent =
        I18N.corrSubmitFailed || "Gagal mengirim. Periksa koneksi Anda.";
      corrError.style.display = "block";
      submitSpinner.style.display = "none";
      btnSubmitCorr.disabled = false;
    }
  });

  /* ── Submit: Buat absensi baru ────────────────────────── */
  btnSubmitNew.addEventListener("click", async () => {
    const userId = corrEmployee.value;
    const date = corrDate.value;
    const reason = newLogReason.value.trim();

    if (!userId || !date || !newLogIn.value || !reason) {
      newLogError.textContent =
        I18N.corrRequiredFields ||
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
      reason,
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
        newLogError.textContent =
          data.message || I18N.corrError || "Terjadi kesalahan.";
        newLogError.style.display = "block";
        submitNewSpinner.style.display = "none";
        btnSubmitNew.disabled = false;
      }
    } catch {
      newLogError.textContent =
        I18N.corrSubmitFailed || "Gagal mengirim. Periksa koneksi Anda.";
      newLogError.style.display = "block";
      submitNewSpinner.style.display = "none";
      btnSubmitNew.disabled = false;
    }
  });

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

    corrCount.textContent = (I18N.corrEntries || "{n} entri").replace(
      "{n}",
      visible,
    );
    visible === 0 && rows.length > 0 ? show(noResults) : hide(noResults);
  }

  corrSearch.addEventListener("input", filterTable);
  corrStatusFilter.addEventListener("change", filterTable);

  const totalRows = corrBody.querySelectorAll("tr[data-name]").length;
  corrCount.textContent = (I18N.corrEntries || "{n} entri").replace(
    "{n}",
    totalRows,
  );
})();

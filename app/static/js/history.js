/**
 * history.js — Riwayat kehadiran karyawan
 *
 * I18N keys yang dibutuhkan (definisikan di template sebelum script ini):
 *   histMonths        : array 13 elemen, index 0 kosong, 1–12 = nama bulan
 *   histDays          : array 7 elemen, index 0 = Minggu … 6 = Sabtu
 *   histStatusPresent, histStatusLate, histStatusAbsent, histStatusDayOff,
 *   histStatusExtraOff, histStatusSick, histStatusRemote
 *   histNoDataTable   : "Tidak ada data untuk ditampilkan"
 *   histNoData        : "Tidak ada data"
 *   histNoAttendance  : "Belum ada catatan kehadiran untuk bulan ini"
 *   histSrcGps, histSrcManual, histSrcCorrection, histSrcSystem
 */

(function () {
  "use strict";

  const I18N = window.I18N || {};

  // ── State ─────────────────────────────────────────────────
  const state = {
    year: parseInt(
      document.getElementById("hist-year")?.value || new Date().getFullYear(),
    ),
    month: parseInt(
      document.getElementById("hist-month")?.value || new Date().getMonth() + 1,
    ),
    filter: "all",
    data: [],
    loading: false,
  };

  // ── Element refs ──────────────────────────────────────────
  const monthLabel = document.getElementById("hist-month-label");
  const listEl = document.getElementById("hist-list");
  const tableBody = document.getElementById("hist-table-body");
  const summaryEls = {
    present: document.getElementById("hist-sum-present"),
    late: document.getElementById("hist-sum-late"),
    absent: document.getElementById("hist-sum-absent"),
    off: document.getElementById("hist-sum-off"),
  };
  const filterBtns = document.querySelectorAll(".hsf-btn");

  // ── Month / Day names dari I18N ───────────────────────────
  const MONTHS = I18N.histMonths || [
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
  ];
  const DAYS = I18N.histDays || [
    "Minggu",
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
  ];

  // ── Status config ─────────────────────────────────────────
  const STATUS = {
    present: {
      label: I18N.histStatusPresent || "Hadir",
      cls: "hbadge-present",
      card: "s-present",
    },
    late: {
      label: I18N.histStatusLate || "Terlambat",
      cls: "hbadge-late",
      card: "s-late",
    },
    absent: {
      label: I18N.histStatusAbsent || "Alpa",
      cls: "hbadge-absent",
      card: "s-absent",
    },
    day_off: {
      label: I18N.histStatusDayOff || "Libur",
      cls: "hbadge-day-off",
      card: "s-day-off",
    },
    extra_off: {
      label: I18N.histStatusExtraOff || "Izin",
      cls: "hbadge-extra-off",
      card: "s-extra-off",
    },
    sick: {
      label: I18N.histStatusSick || "Sakit",
      cls: "hbadge-sick",
      card: "s-sick",
    },
    remote: {
      label: I18N.histStatusRemote || "Remote",
      cls: "hbadge-day-off",
      card: "s-day-off",
    },
  };

  // ── Format helpers ────────────────────────────────────────
  function fmtDate(dateStr) {
    const d = new Date(dateStr + "T00:00:00");
    return {
      day: d.getDate(),
      month: MONTHS[d.getMonth() + 1],
      dayName: DAYS[d.getDay()],
      full:
        DAYS[d.getDay()] + ", " + d.getDate() + " " + MONTHS[d.getMonth() + 1],
    };
  }

  function fmtDuration(minutes) {
    if (!minutes) return "—";
    return Math.floor(minutes / 60) + "j " + (minutes % 60) + "m";
  }

  // ── Update summary cards ──────────────────────────────────
  function updateSummary(data) {
    const counts = { present: 0, late: 0, absent: 0, off: 0 };
    data.forEach((r) => {
      if (r.status === "present") counts.present++;
      else if (r.status === "late") counts.late++;
      else if (r.status === "absent") counts.absent++;
      else if (["day_off", "extra_off", "sick", "remote"].includes(r.status))
        counts.off++;
    });
    if (summaryEls.present) summaryEls.present.textContent = counts.present;
    if (summaryEls.late) summaryEls.late.textContent = counts.late;
    if (summaryEls.absent) summaryEls.absent.textContent = counts.absent;
    if (summaryEls.off) summaryEls.off.textContent = counts.off;
  }

  // ── Filter data ───────────────────────────────────────────
  function filteredData() {
    if (state.filter === "all") return state.data;
    const map = {
      present: ["present"],
      late: ["late"],
      absent: ["absent"],
      off: ["day_off", "extra_off", "sick", "remote"],
    };
    const allowed = map[state.filter] || [];
    return state.data.filter((r) => allowed.includes(r.status));
  }

  // ── Render mobile card list ───────────────────────────────
  function renderCards(data) {
    if (!listEl) return;
    if (data.length === 0) {
      listEl.innerHTML = emptyHTML();
      return;
    }

    listEl.innerHTML = data
      .map((r) => {
        const s = STATUS[r.status] || STATUS.absent;
        const dt = fmtDate(r.work_date);
        const hasDetail = r.office || r.note || r.source;

        const lateHTML =
          r.late_minutes > 0
            ? '<span class="hist-late-badge">+' + r.late_minutes + " mnt</span>"
            : "";

        const detailHTML = hasDetail
          ? '<div class="hist-card-detail" id="det-' +
            r.id +
            '">' +
            (r.office
              ? '<div class="hcd-row"><span>Lokasi</span><span>' +
                r.office +
                "</span></div>"
              : "") +
            (r.source
              ? '<div class="hcd-row"><span>Sumber</span><span>' +
                fmtSource(r.source) +
                "</span></div>"
              : "") +
            (r.note ? '<div class="hcd-note">' + r.note + "</div>" : "") +
            "</div>"
          : "";

        return (
          '<div class="hist-card ' +
          s.card +
          '" onclick="toggleDetail(\'' +
          r.id +
          "')\">" +
          '<div class="hist-card-date">' +
          dt.day +
          " " +
          dt.month +
          ' <span class="hist-card-day">· ' +
          dt.dayName +
          "</span></div>" +
          '<div class="hist-card-badge"><span class="hbadge ' +
          s.cls +
          '">' +
          s.label +
          "</span></div>" +
          '<div class="hist-card-times">' +
          '<span class="hist-time-chip ' +
          (r.check_in_at ? "time-set" : "") +
          '">' +
          '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>' +
          (r.check_in_at || "—") +
          "</span>" +
          lateHTML +
          '<span class="hist-time-sep">→</span>' +
          '<span class="hist-time-chip ' +
          (r.check_out_at ? "time-set" : "") +
          '">' +
          '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>' +
          (r.check_out_at || "—") +
          "</span>" +
          '<span class="hist-duration ' +
          (r.working_minutes ? "dur-set" : "") +
          '">' +
          fmtDuration(r.working_minutes) +
          "</span>" +
          "</div>" +
          detailHTML +
          "</div>"
        );
      })
      .join("");
  }

  // ── Render desktop table ──────────────────────────────────
  function renderTable(data) {
    if (!tableBody) return;
    if (data.length === 0) {
      tableBody.innerHTML =
        '<tr><td colspan="6" style="text-align:center;padding:2rem;color:var(--text-faint);font-size:.85rem">' +
        (I18N.histNoDataTable || "Tidak ada data untuk ditampilkan") +
        "</td></tr>";
      return;
    }
    tableBody.innerHTML = data
      .map((r) => {
        const s = STATUS[r.status] || STATUS.absent;
        const dt = fmtDate(r.work_date);
        const lateHTML =
          r.late_minutes > 0
            ? ' <span class="hist-late-badge">+' +
              r.late_minutes +
              " mnt</span>"
            : "";
        return (
          "<tr>" +
          '<td class="htd-date">' +
          dt.day +
          " " +
          dt.month +
          '<span class="htd-day">' +
          dt.dayName +
          "</span></td>" +
          '<td><span class="hbadge ' +
          s.cls +
          '">' +
          s.label +
          "</span></td>" +
          '<td class="htd-mono ' +
          (r.check_in_at ? "" : "empty") +
          '">' +
          (r.check_in_at || "—") +
          lateHTML +
          "</td>" +
          '<td class="htd-mono ' +
          (r.check_out_at ? "" : "empty") +
          '">' +
          (r.check_out_at || "—") +
          "</td>" +
          '<td class="htd-dur">' +
          fmtDuration(r.working_minutes) +
          "</td>" +
          '<td class="htd-office">' +
          (r.office || "—") +
          "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  // ── Empty & skeleton HTML ─────────────────────────────────
  function emptyHTML() {
    return (
      '<div class="hist-empty">' +
      '<svg class="hist-empty-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>' +
      '<div class="hist-empty-title">' +
      (I18N.histNoData || "Tidak ada data") +
      "</div>" +
      '<div class="hist-empty-sub">' +
      (I18N.histNoAttendance || "Belum ada catatan kehadiran untuk bulan ini") +
      "</div>" +
      "</div>"
    );
  }

  function showSkeleton() {
    if (!listEl) return;
    listEl.innerHTML =
      '<div class="hist-skeleton">' +
      Array(5).fill('<div class="skel-row"></div>').join("") +
      "</div>";
    if (tableBody) {
      tableBody.innerHTML = Array(5)
        .fill(
          "<tr>" +
            Array(6)
              .fill(
                '<td><div class="skel-row" style="height:14px;border-radius:4px"></div></td>',
              )
              .join("") +
            "</tr>",
        )
        .join("");
    }
  }

  // ── Fetch data dari server ────────────────────────────────
  function loadData() {
    if (state.loading) return;
    state.loading = true;
    showSkeleton();

    fetch(
      "/employee/history/data?year=" + state.year + "&month=" + state.month,
      {
        headers: { "X-Requested-With": "XMLHttpRequest" },
      },
    )
      .then((r) => {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then((data) => {
        state.data = data.records || [];
        state.loading = false;
        updateSummary(state.data);
        renderView();
      })
      .catch((err) => {
        console.error("History fetch error:", err);
        state.loading = false;
        state.data = [];
        if (listEl) listEl.innerHTML = emptyHTML();
        if (tableBody) tableBody.innerHTML = "";
      });
  }

  function renderView() {
    const data = filteredData();
    renderCards(data);
    renderTable(data);
  }

  function updateMonthLabel() {
    if (monthLabel)
      monthLabel.textContent = MONTHS[state.month] + " " + state.year;
  }

  // ── Month navigation ──────────────────────────────────────
  window.prevMonth = function () {
    state.month--;
    if (state.month < 1) {
      state.month = 12;
      state.year--;
    }
    updateMonthLabel();
    loadData();
  };

  window.nextMonth = function () {
    const now = new Date();
    if (state.year === now.getFullYear() && state.month >= now.getMonth() + 1)
      return;
    state.month++;
    if (state.month > 12) {
      state.month = 1;
      state.year++;
    }
    updateMonthLabel();
    loadData();
  };

  window.setFilter = function (btn, filter) {
    filterBtns.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.filter = filter;
    renderView();
  };

  window.toggleDetail = function (id) {
    const el = document.getElementById("det-" + id);
    if (el) el.classList.toggle("open");
  };

  function fmtSource(src) {
    const map = {
      gps: I18N.histSrcGps || "GPS",
      manual: I18N.histSrcManual || "Manual",
      correction: I18N.histSrcCorrection || "Dikoreksi",
      system: I18N.histSrcSystem || "Sistem",
    };
    return map[src] || src;
  }

  updateMonthLabel();
  loadData();
})();

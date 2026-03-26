/**
 * reports.js — Laporan Kehadiran
 *
 * Fitur:
 *  1. Quick-range pills → date_from / date_to
 *  2. Validasi date_from ≤ date_to
 *  3. Log Per Karyawan — pagination 10 orang/hal, tabel detail tiap orang
 *  4. Search & filter status real-time (O(n) scan, tanpa DOM rebuild)
 *  5. Accordion per karyawan (buka/tutup tabel log)
 *  6. VIEW TOGGLE: Log (accordion per orang) ↔ Harian (tabel pivot tanggal × orang)
 *  7. EKSPOR CSV: pilihan format Log atau Harian
 */

(function () {
  "use strict";

  // ─── Konstanta ──────────────────────────────────────────────────────────────
  var PAGE_SIZE = 10;
  var DAY_FULL = [
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
    "Minggu",
  ];
  var STATUS_LABEL = {
    present: "Hadir",
    late: "Terlambat",
    absent: "Tidak Hadir",
    day_off: "Libur",
    extra_off: "Izin",
    sick: "Sakit",
    remote: "Remote",
  };
  var STATUS_CLS = {
    present: "s-present",
    late: "s-late",
    absent: "s-absent",
    day_off: "s-dayoff",
    extra_off: "s-extoff",
    sick: "s-sick",
    remote: "s-remote",
  };
  var SOURCE_LABEL = { gps: "GPS", correction: "Koreksi", manual: "Manual" };

  // ─── State ──────────────────────────────────────────────────────────────────
  var allData = []; // [{id,name,dept,initials,stats,logs:[…]}]
  var filtered = [];
  var currentPage = 0;
  var openCards = {};
  var searchQ = "";
  var filterSt = "";
  var viewMode = "log"; // "log" | "daily"

  // ─── DOM refs ───────────────────────────────────────────────────────────────
  var elRoot = document.getElementById("log-list-root");
  var elLoading = document.getElementById("log-loading");
  var elCount = document.getElementById("log-count");
  var elPagination = document.getElementById("log-pagination");
  var elPageInfo = document.getElementById("log-page-info");
  var elPrev = document.getElementById("log-prev");
  var elNext = document.getElementById("log-next");
  var elSearch = document.getElementById("log-search");
  var elFilterSt = document.getElementById("log-filter-status");
  var elSubtitle = document.getElementById("section-log-subtitle");
  var dateFrom = document.getElementById("dateFrom");
  var dateTo = document.getElementById("dateTo");

  // View toggle buttons
  var btnViewLog = document.getElementById("btn-view-log");
  var btnViewDaily = document.getElementById("btn-view-daily");

  // Export dropdown
  var btnExportTrigger = document.getElementById("btn-export-trigger");
  var elExportMenu = document.getElementById("export-menu");
  var btnExportLog = document.getElementById("btn-export-log");
  var btnExportDaily = document.getElementById("btn-export-daily");

  // ─── Load data ──────────────────────────────────────────────────────────────
  function loadData() {
    var tag = document.getElementById("rpt-log-data");
    if (!tag) {
      hideLoading();
      return;
    }
    try {
      allData = JSON.parse(tag.textContent);
    } catch (e) {
      allData = [];
      console.error("reports.js: gagal parse data log", e);
    }
    hideLoading();
    applyFilters();
  }

  function hideLoading() {
    if (elLoading) elLoading.hidden = true;
  }

  // ─── Filter & search ────────────────────────────────────────────────────────
  function applyFilters() {
    var q = searchQ.toLowerCase().trim();
    filtered = allData.filter(function (emp) {
      if (
        q &&
        !emp.name.toLowerCase().includes(q) &&
        !emp.dept.toLowerCase().includes(q)
      )
        return false;
      if (filterSt) {
        var hasStatus = emp.logs.some(function (lg) {
          return lg.status === filterSt;
        });
        if (!hasStatus) return false;
      }
      return true;
    });
    currentPage = 0;
    renderPage();
    updateCount();
  }

  function updateCount() {
    if (!elCount) return;
    var total = filtered.reduce(function (acc, emp) {
      if (filterSt)
        return (
          acc +
          emp.logs.filter(function (lg) {
            return lg.status === filterSt;
          }).length
        );
      return acc + emp.logs.length;
    }, 0);
    elCount.textContent = filtered.length + " karyawan · " + total + " log";
  }

  // ─── Render dispatcher ──────────────────────────────────────────────────────
  function renderPage() {
    if (!elRoot) return;
    // Hapus konten lama
    var oldCards = elRoot.querySelectorAll(".log-emp-card, .daily-view-wrap");
    oldCards.forEach(function (c) {
      c.parentNode.removeChild(c);
    });

    if (viewMode === "daily") {
      renderDailyView();
    } else {
      renderLogView();
    }
  }

  // ─── VIEW: Log (accordion per karyawan) ────────────────────────────────────
  function renderLogView() {
    var start = currentPage * PAGE_SIZE;
    var slice = filtered.slice(start, start + PAGE_SIZE);

    if (filtered.length === 0) {
      showEmpty(true);
      updatePagination();
      return;
    }
    showEmpty(false);

    var frag = document.createDocumentFragment();
    slice.forEach(function (emp) {
      frag.appendChild(buildCard(emp));
    });
    elRoot.appendChild(frag);
    updatePagination();
  }

  function buildCard(emp) {
    var isOpen = !!openCards[emp.id];
    var card = el("div", {
      className: "log-emp-card" + (isOpen ? " is-open" : ""),
    });

    var header = el("button", {
      type: "button",
      className: "log-emp-header",
      "aria-expanded": isOpen ? "true" : "false",
    });
    var avatar = el("div", { className: "log-avatar" });
    avatar.textContent = emp.initials;

    var info = el("div", { className: "log-emp-info" });
    var name = el("div", { className: "log-emp-name" });
    name.textContent = emp.name;
    var dept = el("div", { className: "log-emp-dept" });
    dept.textContent = emp.dept;
    info.appendChild(name);
    info.appendChild(dept);

    var badges = el("div", { className: "log-stat-badges" });
    [
      { key: "present", label: "H", cls: "sb-present" },
      { key: "late", label: "TL", cls: "sb-late" },
      { key: "absent", label: "AB", cls: "sb-absent" },
      { key: "sick", label: "SK", cls: "sb-sick" },
      { key: "day_off", label: "LB", cls: "sb-dayoff" },
      { key: "extra_off", label: "IZ", cls: "sb-extoff" },
      { key: "remote", label: "RM", cls: "sb-remote" },
    ].forEach(function (def) {
      var v = emp.stats[def.key] || 0;
      if (!v) return;
      var b = el("span", { className: "log-stat-badge " + def.cls });
      b.textContent = def.label + " " + v;
      badges.appendChild(b);
    });

    var logLen = filterSt
      ? emp.logs.filter(function (l) {
          return l.status === filterSt;
        }).length
      : emp.logs.length;
    var logCount = el("span", { className: "log-entry-count" });
    logCount.textContent = logLen + " log";

    var chevron = el("span", {
      className: "log-chevron",
      "aria-hidden": "true",
    });
    chevron.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="14" height="14"><path d="M6 9l6 6 6-6"/></svg>';

    header.appendChild(avatar);
    header.appendChild(info);
    header.appendChild(badges);
    header.appendChild(logCount);
    header.appendChild(chevron);

    var body = el("div", { className: "log-emp-body" });
    body.hidden = !isOpen;
    body.appendChild(buildLogTable(emp));

    header.addEventListener("click", function () {
      var nowOpen = !openCards[emp.id];
      openCards[emp.id] = nowOpen;
      card.classList.toggle("is-open", nowOpen);
      body.hidden = !nowOpen;
      header.setAttribute("aria-expanded", nowOpen ? "true" : "false");
    });

    card.appendChild(header);
    card.appendChild(body);
    return card;
  }

  function buildLogTable(emp) {
    var logs = filterSt
      ? emp.logs.filter(function (l) {
          return l.status === filterSt;
        })
      : emp.logs;
    var wrap = el("div", { className: "log-table-wrap" });
    var table = el("table", { className: "log-table" });
    var thead = el("thead");
    var htr = el("tr");
    [
      "Tanggal",
      "Hari",
      "Jam Masuk",
      "Status",
      "Jam Keluar",
      "Durasi",
      "Sumber",
    ].forEach(function (h) {
      var th = el("th", { scope: "col" });
      th.textContent = h;
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);

    var tbody = el("tbody");
    if (!logs.length) {
      var noRow = el("tr");
      var noTd = el("td", { colSpan: "7", className: "log-table-empty" });
      noTd.textContent = "Tidak ada log pada periode ini.";
      noRow.appendChild(noTd);
      tbody.appendChild(noRow);
    } else {
      logs.forEach(function (lg) {
        var tr = el("tr");
        var d = new Date(lg.date + "T00:00:00");
        var dd = td(
          zeroPad(d.getDate()) +
            "/" +
            zeroPad(d.getMonth() + 1) +
            "/" +
            d.getFullYear(),
          "log-td-date",
        );

        var dayTd = td(DAY_FULL[lg.dow] || "", "log-td-day");

        var ciTd = el("td", { className: "log-td-mono" });
        if (lg.check_in) {
          ciTd.textContent = lg.check_in;
          if (lg.late_min > 0) {
            var late = el("span", { className: "log-late-badge" });
            late.textContent = "+" + lg.late_min + "m";
            ciTd.appendChild(late);
          }
        } else {
          ciTd.textContent = "—";
          ciTd.className += " log-td-dash";
        }

        var stTd = el("td");
        var badge = el("span", {
          className: "log-status-badge " + (STATUS_CLS[lg.status] || ""),
        });
        badge.textContent = STATUS_LABEL[lg.status] || lg.status;
        stTd.appendChild(badge);

        var coTd = el("td", {
          className: lg.check_out ? "log-td-mono" : "log-td-dash",
        });
        coTd.textContent = lg.check_out || "—";

        var durTd = el("td", { className: "log-td-mono" });
        if (lg.duration > 0) {
          var h = Math.floor(lg.duration / 60),
            m = lg.duration % 60;
          durTd.textContent = h + "j " + zeroPad(m) + "m";
        } else {
          durTd.textContent = "—";
          durTd.className += " log-td-dash";
        }

        var srcTd = el("td", { className: "log-td-source" });
        if (lg.corrector) {
          var srcWrap = el("span", { className: "log-src-correction" });
          srcWrap.textContent = "Koreksi";
          var srcBy = el("span", { className: "log-src-by" });
          srcBy.textContent = lg.corrector;
          srcTd.appendChild(srcWrap);
          srcTd.appendChild(srcBy);
        } else {
          var srcSpan = el("span", {
            className: "log-src-" + (lg.source || "gps"),
          });
          srcSpan.textContent = SOURCE_LABEL[lg.source] || lg.source || "GPS";
          srcTd.appendChild(srcSpan);
        }

        tr.appendChild(dd);
        tr.appendChild(dayTd);
        tr.appendChild(ciTd);
        tr.appendChild(stTd);
        tr.appendChild(coTd);
        tr.appendChild(durTd);
        tr.appendChild(srcTd);
        tbody.appendChild(tr);
      });
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  // ─── VIEW: Harian (pivot tanggal × karyawan) ────────────────────────────────
  function renderDailyView() {
    if (filtered.length === 0) {
      showEmpty(true);
      updatePagination();
      return;
    }
    showEmpty(false);

    // Kumpulkan semua tanggal unik dari data yang terfilter, lalu urutkan
    var dateSet = {};
    filtered.forEach(function (emp) {
      var logs = filterSt
        ? emp.logs.filter(function (l) {
            return l.status === filterSt;
          })
        : emp.logs;
      logs.forEach(function (lg) {
        dateSet[lg.date] = lg.dow;
      });
    });
    var allDates = Object.keys(dateSet).sort(); // "YYYY-MM-DD"

    // Toggle mode: Jam Masuk vs Status
    var showTime = true; // default tampilkan jam masuk

    var wrap = el("div", { className: "daily-view-wrap" });

    // ── Header toggle Jam Masuk / Status ──
    var dHeader = el("div", { className: "daily-view-header" });
    var toggleWrap = el("div", { className: "daily-mode-toggle" });

    var btnTime = el("button", {
      type: "button",
      className: "dmt-btn dmt-active",
      "aria-pressed": "true",
    });
    btnTime.innerHTML =
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/></svg> Jam Masuk';

    var btnStatus = el("button", {
      type: "button",
      className: "dmt-btn",
      "aria-pressed": "false",
    });
    btnStatus.innerHTML =
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg> Status';

    toggleWrap.appendChild(btnTime);
    toggleWrap.appendChild(btnStatus);
    dHeader.appendChild(toggleWrap);
    wrap.appendChild(dHeader);

    // Pagination — potong karyawan per halaman
    var start = currentPage * PAGE_SIZE;
    var empSlice = filtered.slice(start, start + PAGE_SIZE);

    // ── Tabel pivot ──
    var tableWrap = el("div", { className: "daily-table-wrap" });
    var table = el("table", { className: "daily-table" });

    // thead — kolom: Tanggal, Hari, [emp1, emp2, ...]
    var thead = el("thead");
    var htr = el("tr");
    var thDate = el("th", { className: "dt-th-fixed", scope: "col" });
    thDate.textContent = "Tanggal";
    htr.appendChild(thDate);
    var thDay = el("th", { className: "dt-th-day", scope: "col" });
    thDay.textContent = "Hari";
    htr.appendChild(thDay);
    empSlice.forEach(function (emp) {
      var th = el("th", { className: "dt-th-emp", scope: "col" });
      var nameDiv = el("div", { className: "dt-emp-name" });
      nameDiv.textContent = emp.name;
      var deptDiv = el("div", { className: "dt-emp-dept" });
      deptDiv.textContent = emp.dept;
      th.appendChild(nameDiv);
      th.appendChild(deptDiv);
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);

    // tbody — satu baris per tanggal
    var tbody = el("tbody");
    allDates.forEach(function (dateStr) {
      var dow = dateSet[dateStr];
      var isWeekend = dow >= 5;
      var tr = el("tr", { className: isWeekend ? "dt-row-weekend" : "" });

      // Tanggal
      var d = new Date(dateStr + "T00:00:00");
      var dateTd = el("td", { className: "dt-td-date" });
      dateTd.textContent =
        zeroPad(d.getDate()) +
        "/" +
        zeroPad(d.getMonth() + 1) +
        "/" +
        d.getFullYear();
      tr.appendChild(dateTd);

      // Hari
      var dayTd = el("td", { className: "dt-td-day" });
      dayTd.textContent = DAY_FULL[dow] || "";
      tr.appendChild(dayTd);

      // Sel per karyawan
      empSlice.forEach(function (emp) {
        var tdCell = el("td", { className: "dt-td-emp" });
        var lg = null;
        for (var i = 0; i < emp.logs.length; i++) {
          if (emp.logs[i].date === dateStr) {
            lg = emp.logs[i];
            break;
          }
        }
        if (lg) {
          if (showTime) {
            renderDailyCellTime(tdCell, lg);
          } else {
            renderDailyCellStatus(tdCell, lg);
          }
        } else {
          if (!isWeekend) {
            var dash = el("span", { className: "dt-cell-none" });
            dash.textContent = "—";
            tdCell.appendChild(dash);
          }
        }
        tr.appendChild(tdCell);
      });
      tbody.appendChild(tr);
    });
    if (!allDates.length) {
      var noRow = el("tr");
      var noTd = el("td", {
        colSpan: String(empSlice.length + 2),
        className: "log-table-empty",
      });
      noTd.textContent = "Tidak ada data pada periode ini.";
      noRow.appendChild(noTd);
      tbody.appendChild(noRow);
    }
    table.appendChild(tbody);
    tableWrap.appendChild(table);
    wrap.appendChild(tableWrap);
    elRoot.appendChild(wrap);
    updatePagination();

    // Toggle event
    function switchMode(toTime) {
      showTime = toTime;
      btnTime.classList.toggle("dmt-active", toTime);
      btnStatus.classList.toggle("dmt-active", !toTime);
      btnTime.setAttribute("aria-pressed", toTime ? "true" : "false");
      btnStatus.setAttribute("aria-pressed", toTime ? "false" : "true");
      // Re-render semua sel
      var cells = table.querySelectorAll("td.dt-td-emp");
      var rowIndex = 0,
        colIndex = 0;
      cells.forEach(function (tdCell) {
        var dateStr2 = allDates[rowIndex];
        var emp2 = empSlice[colIndex];
        tdCell.innerHTML = "";
        var lg2 = null;
        if (emp2 && dateStr2) {
          for (var i = 0; i < emp2.logs.length; i++) {
            if (emp2.logs[i].date === dateStr2) {
              lg2 = emp2.logs[i];
              break;
            }
          }
        }
        if (lg2) {
          if (toTime) renderDailyCellTime(tdCell, lg2);
          else renderDailyCellStatus(tdCell, lg2);
        } else {
          var dow2 = dateSet[dateStr2];
          if (dow2 < 5) {
            var dash2 = el("span", { className: "dt-cell-none" });
            dash2.textContent = "—";
            tdCell.appendChild(dash2);
          }
        }
        colIndex++;
        if (colIndex >= empSlice.length) {
          colIndex = 0;
          rowIndex++;
        }
      });
    }
    btnTime.addEventListener("click", function () {
      if (!showTime) switchMode(true);
    });
    btnStatus.addEventListener("click", function () {
      if (showTime) switchMode(false);
    });
  }

  function renderDailyCellTime(tdCell, lg) {
    if (lg.check_in) {
      var timeSpan = el("span", { className: "dt-cell-time" });
      timeSpan.textContent = lg.check_in;
      tdCell.appendChild(timeSpan);
      if (lg.late_min > 0) {
        var late = el("span", { className: "dt-cell-late" });
        late.textContent = "+" + lg.late_min + "m";
        tdCell.appendChild(late);
      }
    } else if (lg.status === "day_off" || lg.status === "extra_off") {
      var badge = el("span", {
        className: "dt-cell-badge " + (STATUS_CLS[lg.status] || ""),
      });
      badge.textContent = lg.status === "day_off" ? "L" : "IZ";
      tdCell.appendChild(badge);
    } else if (lg.status === "sick") {
      var badgeS = el("span", { className: "dt-cell-badge s-sick" });
      badgeS.textContent = "SK";
      tdCell.appendChild(badgeS);
    } else if (lg.status === "absent") {
      var badgeA = el("span", { className: "dt-cell-badge s-absent" });
      badgeA.textContent = "AB";
      tdCell.appendChild(badgeA);
    } else {
      var dash = el("span", { className: "dt-cell-none" });
      dash.textContent = "—";
      tdCell.appendChild(dash);
    }
  }

  function renderDailyCellStatus(tdCell, lg) {
    var badge = el("span", {
      className: "dt-cell-badge " + (STATUS_CLS[lg.status] || ""),
    });
    badge.textContent = STATUS_LABEL[lg.status] || lg.status;
    tdCell.appendChild(badge);
  }

  // ─── Pagination ─────────────────────────────────────────────────────────────
  function updatePagination() {
    if (!elPagination) return;
    var total = filtered.length;
    var pages = Math.ceil(total / PAGE_SIZE);
    elPagination.hidden = pages <= 1;
    if (elPageInfo) {
      var start = currentPage * PAGE_SIZE + 1;
      var end = Math.min(start + PAGE_SIZE - 1, total);
      elPageInfo.textContent =
        start + "–" + end + " dari " + total + " karyawan";
    }
    if (elPrev) elPrev.disabled = currentPage === 0;
    if (elNext) elNext.disabled = currentPage >= pages - 1;
  }

  function showEmpty(show) {
    var existing = document.getElementById("log-empty-state");
    if (show) {
      if (!existing) {
        var e = el("p", {
          id: "log-empty-state",
          className: "log-empty-state",
        });
        e.textContent = "Tidak ada karyawan yang cocok dengan filter.";
        elRoot.appendChild(e);
      }
    } else {
      if (existing) existing.parentNode.removeChild(existing);
    }
  }

  // ─── Export CSV — Log format ─────────────────────────────────────────────────
  function exportCSVLog() {
    var headers = [
      "Nama",
      "Departemen",
      "Tanggal",
      "Hari",
      "Jam Masuk",
      "Menit Terlambat",
      "Status",
      "Jam Keluar",
      "Durasi (menit)",
      "Sumber",
      "Dikoreksi Oleh",
    ];
    var rows = [headers];
    filtered.forEach(function (emp) {
      var logs = filterSt
        ? emp.logs.filter(function (l) {
            return l.status === filterSt;
          })
        : emp.logs;
      logs.forEach(function (lg) {
        var d = new Date(lg.date + "T00:00:00");
        var date =
          zeroPad(d.getDate()) +
          "/" +
          zeroPad(d.getMonth() + 1) +
          "/" +
          d.getFullYear();
        rows.push([
          emp.name,
          emp.dept,
          date,
          DAY_FULL[lg.dow] || "",
          lg.check_in || "",
          lg.late_min || "",
          STATUS_LABEL[lg.status] || lg.status,
          lg.check_out || "",
          lg.duration || "",
          SOURCE_LABEL[lg.source] || lg.source || "GPS",
          lg.corrector || "",
        ]);
      });
    });
    downloadCSV(
      rows,
      "log_absensi_" + new Date().toISOString().slice(0, 10) + ".csv",
    );
  }

  // ─── Export CSV — Harian format (pivot) ─────────────────────────────────────
  function exportCSVDaily() {
    // Kumpulkan semua tanggal
    var dateSet = {};
    filtered.forEach(function (emp) {
      var logs = filterSt
        ? emp.logs.filter(function (l) {
            return l.status === filterSt;
          })
        : emp.logs;
      logs.forEach(function (lg) {
        dateSet[lg.date] = lg.dow;
      });
    });
    var allDates = Object.keys(dateSet).sort();

    // Header: Tanggal, Hari, [nama karyawan …]
    var headers = ["Tanggal", "Hari"].concat(
      filtered.map(function (e) {
        return e.name;
      }),
    );
    var rows = [headers];

    allDates.forEach(function (dateStr) {
      var d = new Date(dateStr + "T00:00:00");
      var dateLabel =
        zeroPad(d.getDate()) +
        "/" +
        zeroPad(d.getMonth() + 1) +
        "/" +
        d.getFullYear();
      var row = [dateLabel, DAY_FULL[dateSet[dateStr]] || ""];
      filtered.forEach(function (emp) {
        var lg = null;
        for (var i = 0; i < emp.logs.length; i++) {
          if (emp.logs[i].date === dateStr) {
            lg = emp.logs[i];
            break;
          }
        }
        if (lg) {
          // Tampilkan jam masuk jika ada, lalu status dalam kurung
          var cell = lg.check_in ? lg.check_in : "";
          if (lg.late_min > 0) cell += " (+" + lg.late_min + "m)";
          if (!lg.check_in) cell = STATUS_LABEL[lg.status] || lg.status;
          row.push(cell);
        } else {
          row.push("");
        }
      });
      rows.push(row);
    });

    // Baris summary per karyawan
    rows.push([]); // baris kosong
    var sumRow = ["RINGKASAN", ""];
    filtered.forEach(function (emp) {
      var stats = emp.stats;
      sumRow.push(
        "H:" +
          (stats.present || 0) +
          " TL:" +
          (stats.late || 0) +
          " AB:" +
          (stats.absent || 0),
      );
    });
    rows.push(sumRow);

    downloadCSV(
      rows,
      "absensi_harian_" + new Date().toISOString().slice(0, 10) + ".csv",
    );
  }

  function downloadCSV(rows, filename) {
    var csv = rows
      .map(function (r) {
        return r
          .map(function (v) {
            return '"' + String(v).replace(/"/g, '""') + '"';
          })
          .join(",");
      })
      .join("\n");
    var blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8;" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  // ─── Quick-range pills ──────────────────────────────────────────────────────
  function toISO(dt) {
    return dt.toISOString().slice(0, 10);
  }

  function calcRange(range) {
    var t = new Date(),
      y = t.getFullYear(),
      m = t.getMonth();
    var dow = (t.getDay() + 6) % 7;
    var from, to;
    switch (range) {
      case "thisweek":
        from = new Date(t);
        from.setDate(t.getDate() - dow);
        to = new Date(from);
        to.setDate(from.getDate() + 6);
        break;
      case "lastweek":
        from = new Date(t);
        from.setDate(t.getDate() - dow - 7);
        to = new Date(from);
        to.setDate(from.getDate() + 6);
        break;
      case "thismonth":
        from = new Date(y, m, 1);
        to = new Date(y, m + 1, 0);
        break;
      case "lastmonth":
        from = new Date(y, m - 1, 1);
        to = new Date(y, m, 0);
        break;
      default:
        return null;
    }
    return { from: from, to: to };
  }

  // ─── DOM helpers ────────────────────────────────────────────────────────────
  function el(tag, attrs) {
    var e = document.createElement(tag);
    if (attrs)
      Object.keys(attrs).forEach(function (k) {
        if (k === "className") e.className = attrs[k];
        else if (k === "colSpan") e.colSpan = attrs[k];
        else e.setAttribute(k, attrs[k]);
      });
    return e;
  }
  function td(text, cls) {
    var e = document.createElement("td");
    if (cls) e.className = cls;
    e.textContent = text;
    return e;
  }
  function zeroPad(n) {
    return n < 10 ? "0" + n : String(n);
  }

  // ─── Event listeners ────────────────────────────────────────────────────────
  if (elSearch) {
    var searchTimer;
    elSearch.addEventListener("input", function () {
      clearTimeout(searchTimer);
      var val = elSearch.value;
      searchTimer = setTimeout(function () {
        searchQ = val;
        applyFilters();
      }, 200);
    });
  }
  if (elFilterSt) {
    elFilterSt.addEventListener("change", function () {
      filterSt = elFilterSt.value;
      applyFilters();
    });
  }
  if (elPrev) {
    elPrev.addEventListener("click", function () {
      if (currentPage > 0) {
        currentPage--;
        renderPage();
        scrollToLog();
      }
    });
  }
  if (elNext) {
    elNext.addEventListener("click", function () {
      var pages = Math.ceil(filtered.length / PAGE_SIZE);
      if (currentPage < pages - 1) {
        currentPage++;
        renderPage();
        scrollToLog();
      }
    });
  }

  // View toggle
  if (btnViewLog) {
    btnViewLog.addEventListener("click", function () {
      if (viewMode === "log") return;
      viewMode = "log";
      btnViewLog.classList.add("vt-active");
      btnViewDaily.classList.remove("vt-active");
      btnViewLog.setAttribute("aria-pressed", "true");
      btnViewDaily.setAttribute("aria-pressed", "false");
      if (elSubtitle)
        elSubtitle.textContent =
          "Rincian harian: jam masuk, keluar, durasi, sumber data";
      currentPage = 0;
      renderPage();
      updateCount();
    });
  }
  if (btnViewDaily) {
    btnViewDaily.addEventListener("click", function () {
      if (viewMode === "daily") return;
      viewMode = "daily";
      btnViewDaily.classList.add("vt-active");
      btnViewLog.classList.remove("vt-active");
      btnViewDaily.setAttribute("aria-pressed", "true");
      btnViewLog.setAttribute("aria-pressed", "false");
      if (elSubtitle)
        elSubtitle.textContent =
          "Tampilan pivot: setiap kolom satu karyawan, setiap baris satu hari";
      currentPage = 0;
      renderPage();
      updateCount();
    });
  }

  // Export dropdown
  if (btnExportTrigger) {
    btnExportTrigger.addEventListener("click", function (e) {
      e.stopPropagation();
      var isOpen = !elExportMenu.hidden;
      elExportMenu.hidden = isOpen;
      btnExportTrigger.setAttribute("aria-expanded", isOpen ? "false" : "true");
    });
  }
  document.addEventListener("click", function () {
    if (elExportMenu && !elExportMenu.hidden) {
      elExportMenu.hidden = true;
      if (btnExportTrigger)
        btnExportTrigger.setAttribute("aria-expanded", "false");
    }
  });
  if (btnExportLog) {
    btnExportLog.addEventListener("click", function () {
      elExportMenu.hidden = true;
      exportCSVLog();
    });
  }
  if (btnExportDaily) {
    btnExportDaily.addEventListener("click", function () {
      elExportMenu.hidden = true;
      exportCSVDaily();
    });
  }

  function scrollToLog() {
    var sec = document.getElementById("section-log");
    if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // Quick-range pills
  document.querySelectorAll(".qr-pill").forEach(function (pill) {
    pill.addEventListener("click", function () {
      var r = calcRange(this.dataset.range);
      if (!r || !dateFrom || !dateTo) return;
      document.querySelectorAll(".qr-pill").forEach(function (p) {
        p.classList.remove("active");
      });
      this.classList.add("active");
      dateFrom.value = toISO(r.from);
      dateTo.value = toISO(r.to);
      dateTo.min = dateFrom.value;
    });
  });
  if (dateFrom) {
    dateFrom.addEventListener("change", function () {
      if (dateTo && dateTo.value && dateTo.value < dateFrom.value)
        dateTo.value = dateFrom.value;
      if (dateTo) dateTo.min = dateFrom.value;
    });
  }

  // ─── Init ───────────────────────────────────────────────────────────────────
  if (window.requestIdleCallback) requestIdleCallback(loadData);
  else setTimeout(loadData, 0);
})();

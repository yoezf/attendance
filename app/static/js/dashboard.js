/**
 * dashboard.js — Manager dashboard interactions
 * Depends on: window.APP (injected by dashboard.html)
 *
 * filterTable() mendukung 7 shift: shift_3, shift_1, management,
 * shift_4, shift_2, shift_5, shift_6 — filter status dan shift
 * diterapkan secara bersamaan (AND logic).
 */

"use strict";

/* ── Table filter ─────────────────────────────────────────────────────────── */

// State filter aktif — dipertahankan saat user berganti tab
const _activeFilter = { status: "all", shift: "all" };

/**
 * filterTable(btn, value, dimension)
 *
 * @param {HTMLElement} btn       - Tombol filter yang diklik
 * @param {string}      value     - Nilai filter: 'all' | status_value | shift_type
 * @param {string}      dimension - 'status' atau 'shift'
 *
 * Filter status dan shift diterapkan bersamaan (AND).
 * data-shift pada <tr> harus berisi shift_type (shift_3, shift_1, management,
 * shift_4, shift_2, shift_5, shift_6).
 */
function filterTable(btn, value, dimension) {
  const dim = dimension || "status";
  _activeFilter[dim] = value;

  // Update visual & aria state pada tab yang diklik
  const groupId = dim === "shift" ? "filter-tabs-shift" : "filter-tabs-status";
  const group = document.getElementById(groupId);
  if (group) {
    // Selector dibatasi ke dalam group agar tab status dan shift tidak saling reset
    const selector =
      dim === "shift"
        ? ".mgr-filter-tab--shift"
        : ".mgr-filter-tab:not(.mgr-filter-tab--shift)";
    group.querySelectorAll(selector).forEach((b) => {
      b.classList.remove("active");
      b.setAttribute("aria-pressed", "false");
    });
    btn.classList.add("active");
    btn.setAttribute("aria-pressed", "true");
  }

  // Terapkan filter kombinasi pada semua baris tabel
  document
    .querySelectorAll("#attendance-table tbody tr[data-status]")
    .forEach((row) => {
      const statusMatch =
        _activeFilter.status === "all" ||
        row.dataset.status === _activeFilter.status;

      // data-shift berisi shift_type (mis. "shift_2", "management", "shift_6")
      const shiftMatch =
        _activeFilter.shift === "all" ||
        row.dataset.shift === _activeFilter.shift;

      row.style.display = statusMatch && shiftMatch ? "" : "none";
    });

  // Update counter "Menampilkan X baris" jika ada elemen tersebut
  _updateVisibleCount();
}

/** Perbarui label jumlah baris yang tampil (jika ada elemen #table-visible-count) */
function _updateVisibleCount() {
  const counter = document.getElementById("table-visible-count");
  if (!counter) return;
  const visible = document.querySelectorAll(
    "#attendance-table tbody tr[data-status]:not([style*='display: none'])",
  ).length;
  counter.textContent = visible;
}

/* ── Leave review ─────────────────────────────────────────────────────────── */
function reviewLeave(id, action) {
  const I18N = window.APP.I18N;
  const msg = action === "approved" ? I18N.confirmApprove : I18N.confirmReject;
  if (!confirm(msg)) return;

  fetch("/manager/leaves/" + id + "/review", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": window.APP.CSRF_TOKEN,
    },
    body: JSON.stringify({ action }),
  })
    .then((r) => r.json())
    .then((d) => {
      if (d.status !== "ok") return;
      const el = document.getElementById("leave-" + id);
      if (!el) return;
      el.style.transition = "opacity .3s";
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 320);
    })
    .catch(() => alert(window.APP.I18N.requestError));
}

/* ── Notifications ────────────────────────────────────────────────────────── */

/**
 * Tandai satu notifikasi sebagai dibaca dan hapus dari panel.
 * @param {string} id - ID notifikasi
 */
function markNotifRead(id) {
  fetch("/manager/notifications/read", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": window.APP.CSRF_TOKEN,
    },
    body: JSON.stringify({ id }),
  }).catch(() => {
    // Silent fail: notifikasi tetap dihapus dari UI bahkan jika request gagal
  });

  const el = document.getElementById("notif-" + id);
  if (!el) return;
  el.style.transition = "opacity .25s";
  el.style.opacity = "0";
  setTimeout(() => {
    el.remove();
    _syncNotifBadge();
  }, 270);
}

/** Tandai semua notifikasi sebagai dibaca dan hapus panel. */
function markAllNotifRead() {
  fetch("/manager/notifications/read", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": window.APP.CSRF_TOKEN,
    },
    body: JSON.stringify({}),
  }).catch(() => {});

  const panel = document.getElementById("notif-panel");
  if (!panel) return;
  panel.style.transition = "opacity .3s";
  panel.style.opacity = "0";
  setTimeout(() => panel.remove(), 320);
}

/**
 * Sinkronisasi badge jumlah notifikasi setelah satu item dihapus.
 * Jika tidak ada sisa item, hapus seluruh panel.
 */
function _syncNotifBadge() {
  const remaining = document.querySelectorAll(".dash-notif-item").length;

  // Update semua badge yang ada (mungkin ada di header + panel)
  document.querySelectorAll(".dash-notif-badge").forEach((badge) => {
    badge.textContent = remaining;
  });

  if (remaining === 0) {
    // Hapus panel notifikasi
    ["dash-notif-panel", "notif-panel"].forEach((panelId) => {
      const panel = document.getElementById(panelId);
      if (panel) {
        panel.style.transition = "opacity .25s";
        panel.style.opacity = "0";
        setTimeout(() => panel.remove(), 270);
      }
    });
  }
}

/* eof */

/**
 * dashboard.js — Manager dashboard interactions
 * Depends on: window.APP (injected by dashboard.html)
 * Depends on: Chart.js (loaded before this file)
 */

/* ── Table filter ─────────────────────────────────────────── */
// Active filters state
const _activeFilter = { status: "all", shift: "all" };

function filterTable(btn, value, dimension) {
  // Default dimension = 'status' for backward-compat
  const dim = dimension || "status";
  _activeFilter[dim] = value;

  // Highlight active tab within its group
  const groupId = dim === "shift" ? "filter-tabs-shift" : "filter-tabs-status";
  const group = document.getElementById(groupId);
  if (group) {
    group
      .querySelectorAll(".mgr-filter-tab")
      .forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
  }

  // Apply combined filter
  // NOTE: data-shift now holds shift_label (string), not shift_type
  document
    .querySelectorAll("#attendance-table tbody tr[data-status]")
    .forEach((row) => {
      const statusMatch =
        _activeFilter.status === "all" ||
        row.dataset.status === _activeFilter.status;
      const shiftMatch =
        _activeFilter.shift === "all" ||
        row.dataset.shift === _activeFilter.shift;
      row.style.display = statusMatch && shiftMatch ? "" : "none";
    });
}

/* ── Leave review ─────────────────────────────────────────── */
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

/* ── Notifications ────────────────────────────────────────── */
function markNotifRead(id) {
  fetch("/manager/notifications/read", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": window.APP.CSRF_TOKEN,
    },
    body: JSON.stringify({ id }),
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

function markAllNotifRead() {
  fetch("/manager/notifications/read", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": window.APP.CSRF_TOKEN,
    },
    body: JSON.stringify({}),
  });

  const panel = document.getElementById("notif-panel");
  if (!panel) return;
  panel.style.transition = "opacity .3s";
  panel.style.opacity = "0";
  setTimeout(() => panel.remove(), 320);
}

function _syncNotifBadge() {
  const remaining = document.querySelectorAll(".dash-notif-item").length;
  const badge = document.querySelector(".dash-notif-badge");
  if (badge) badge.textContent = remaining;
  if (remaining === 0) {
    const panel = document.getElementById("dash-notif-panel");
    if (panel) panel.remove();
  }
}

/* eof */

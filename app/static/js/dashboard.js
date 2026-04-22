/**
 * dashboard.js — Manager dashboard interactions
 * Depends on: window.APP (injected by dashboard.html)
 * Depends on: Chart.js (loaded before this file)
 */

/* ── Table filter ─────────────────────────────────────────── */
function filterTable(btn, status) {
  document
    .querySelectorAll(".mgr-filter-tab")
    .forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");

  document
    .querySelectorAll("#attendance-table tbody tr[data-status]")
    .forEach((row) => {
      row.style.display =
        status === "all" || row.dataset.status === status ? "" : "none";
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

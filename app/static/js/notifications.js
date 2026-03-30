/**
 * notifications.js — In-app notification bell
 *
 * Cara pakai: include script ini di base.html, lalu tambahkan elemen:
 *   <div id="notif-bell-wrap"></div>
 * di dalam sidebar atau header.
 *
 * Script ini membuat bell icon dengan badge unread count, dropdown list notifikasi,
 * dan polling tiap 60 detik untuk memeriksa notifikasi baru.
 */

(function () {
  "use strict";

  // Tentukan base path sesuai role (employee atau manager)
  const IS_MANAGER =
    window.location.pathname.startsWith("/manager") ||
    window.location.pathname.startsWith("/executive");
  const BASE = IS_MANAGER ? "/manager" : "/employee";

  const POLL_INTERVAL = 60_000; // 60 detik

  // ── Inject HTML bell ke dalam #notif-bell-wrap ────────────────────────────
  const wrap = document.getElementById("notif-bell-wrap");
  if (!wrap) return;

  wrap.innerHTML = `
    <div class="notif-bell-container" id="notifContainer">
      <button class="notif-bell-btn" id="notifBellBtn" aria-label="Notifikasi" aria-expanded="false">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none"
             stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/>
          <path d="M13.73 21a2 2 0 0 1-3.46 0"/>
        </svg>
        <span class="notif-badge" id="notifBadge" style="display:none">0</span>
      </button>

      <div class="notif-dropdown" id="notifDropdown" style="display:none" role="dialog" aria-label="Notifikasi">
        <div class="notif-dropdown-header">
          <span class="notif-dropdown-title">Notifikasi</span>
          <button class="notif-read-all" id="notifReadAll">Tandai semua dibaca</button>
        </div>
        <ul class="notif-list" id="notifList">
          <li class="notif-empty">Memuat…</li>
        </ul>
      </div>
    </div>
  `;

  // Inject CSS jika belum ada
  if (!document.getElementById("notif-bell-style")) {
    const style = document.createElement("style");
    style.id = "notif-bell-style";
    style.textContent = `
      .notif-bell-container { position: relative; display: inline-block; }

      .notif-bell-btn {
        background: none; border: none; cursor: pointer; padding: 6px;
        border-radius: 8px; color: var(--color-text-secondary);
        display: flex; align-items: center; justify-content: center;
        position: relative; transition: background .15s;
      }
      .notif-bell-btn:hover { background: var(--color-background-secondary); }

      .notif-badge {
        position: absolute; top: 2px; right: 2px;
        background: var(--color-background-danger);
        color: var(--color-text-danger);
        font-size: 10px; font-weight: 500; line-height: 1;
        min-width: 16px; height: 16px; border-radius: 8px;
        padding: 0 4px; display: flex; align-items: center; justify-content: center;
      }

      .notif-dropdown {
        position: absolute; right: 0; top: calc(100% + 6px);
        width: 320px; max-height: 420px;
        background: var(--color-background-primary);
        border: 1px solid var(--color-border-secondary);
        border-radius: 12px; box-shadow: 0 4px 24px rgba(0,0,0,.12);
        z-index: 1000; overflow: hidden;
        display: flex; flex-direction: column;
      }

      .notif-dropdown-header {
        display: flex; align-items: center; justify-content: space-between;
        padding: 12px 16px 10px; border-bottom: 1px solid var(--color-border-tertiary);
        flex-shrink: 0;
      }
      .notif-dropdown-title { font-size: 13px; font-weight: 500; color: var(--color-text-primary); }
      .notif-read-all {
        background: none; border: none; cursor: pointer; font-size: 12px;
        color: var(--color-text-info); padding: 2px 6px; border-radius: 6px;
      }
      .notif-read-all:hover { background: var(--color-background-info); }

      .notif-list {
        list-style: none; margin: 0; padding: 6px 0;
        overflow-y: auto; flex: 1;
      }

      .notif-item {
        padding: 10px 16px; cursor: pointer; transition: background .12s;
        border-left: 3px solid transparent;
      }
      .notif-item:hover { background: var(--color-background-secondary); }
      .notif-item.unread {
        border-left-color: var(--color-background-info);
        background: var(--color-background-info);
      }
      .notif-item.unread:hover { filter: brightness(.97); }

      .notif-item-title {
        font-size: 13px; font-weight: 500; color: var(--color-text-primary);
        margin-bottom: 2px; line-height: 1.4;
      }
      .notif-item-body { font-size: 12px; color: var(--color-text-secondary); line-height: 1.4; }
      .notif-item-time { font-size: 11px; color: var(--color-text-tertiary); margin-top: 4px; }

      .notif-empty {
        padding: 24px 16px; text-align: center;
        font-size: 13px; color: var(--color-text-tertiary);
      }

      @media (max-width: 480px) {
        .notif-dropdown {
          position: fixed; left: 12px; right: 12px; width: auto; top: auto;
          bottom: 80px;
        }
      }
    `;
    document.head.appendChild(style);
  }

  // ── Refs ──────────────────────────────────────────────────────────────────
  const bellBtn = document.getElementById("notifBellBtn");
  const badge = document.getElementById("notifBadge");
  const dropdown = document.getElementById("notifDropdown");
  const list = document.getElementById("notifList");
  const readAllBtn = document.getElementById("notifReadAll");

  let isOpen = false;
  let notifData = [];

  // ── Toggle dropdown ────────────────────────────────────────────────────────
  bellBtn.addEventListener("click", function (e) {
    e.stopPropagation();
    isOpen = !isOpen;
    dropdown.style.display = isOpen ? "flex" : "none";
    bellBtn.setAttribute("aria-expanded", isOpen);
    if (isOpen) fetchNotifications();
  });

  document.addEventListener("click", function (e) {
    if (!document.getElementById("notifContainer").contains(e.target)) {
      isOpen = false;
      dropdown.style.display = "none";
      bellBtn.setAttribute("aria-expanded", "false");
    }
  });

  // ── Fetch dari server ─────────────────────────────────────────────────────
  function fetchNotifications() {
    fetch(BASE + "/notifications", { credentials: "same-origin" })
      .then((r) => r.json())
      .then((data) => {
        notifData = data.notifications || [];
        updateBadge(data.unread || 0);
        renderList();
      })
      .catch(() => {
        list.innerHTML =
          '<li class="notif-empty">Gagal memuat notifikasi.</li>';
      });
  }

  function updateBadge(count) {
    if (count > 0) {
      badge.textContent = count > 99 ? "99+" : count;
      badge.style.display = "flex";
    } else {
      badge.style.display = "none";
    }
  }

  function renderList() {
    if (!notifData.length) {
      list.innerHTML = '<li class="notif-empty">Tidak ada notifikasi.</li>';
      return;
    }
    list.innerHTML = notifData
      .map(
        (n) => `
      <li class="notif-item ${n.is_read ? "" : "unread"}"
          data-id="${n.id}" data-read="${n.is_read}">
        <div class="notif-item-title">${escHtml(n.title)}</div>
        ${n.body ? `<div class="notif-item-body">${escHtml(n.body)}</div>` : ""}
        <div class="notif-item-time">${escHtml(n.created_at)}</div>
      </li>
    `,
      )
      .join("");

    list.querySelectorAll(".notif-item").forEach((item) => {
      item.addEventListener("click", function () {
        const id = this.dataset.id;
        const read = this.dataset.read === "true";
        if (!read) markRead(id, this);
      });
    });
  }

  function markRead(id, el) {
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const csrf = csrfMeta ? csrfMeta.content : "";
    fetch(`${BASE}/notifications/${id}/read`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf },
    }).then(() => {
      el.classList.remove("unread");
      el.dataset.read = "true";
      const n = notifData.find((x) => x.id === id);
      if (n) n.is_read = true;
      updateBadge(notifData.filter((x) => !x.is_read).length);
    });
  }

  // ── Tandai semua dibaca ───────────────────────────────────────────────────
  readAllBtn.addEventListener("click", function () {
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const csrf = csrfMeta ? csrfMeta.content : "";
    fetch(`${BASE}/notifications/read-all`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf },
    }).then(() => {
      notifData.forEach((n) => (n.is_read = true));
      renderList();
      updateBadge(0);
    });
  });

  // ── Helper ────────────────────────────────────────────────────────────────
  function escHtml(str) {
    return (str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ── Polling tiap 60 detik ─────────────────────────────────────────────────
  fetchNotifications();
  setInterval(fetchNotifications, POLL_INTERVAL);
})();

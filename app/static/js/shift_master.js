/* =============================================================================
   shift_master.js — Dipecah dari shift_master.html
   Tempatkan di:  static/js/shift_master.js

   Catatan: SHIFT_DATA, SCHEDULER_INFO, CSRF_TOKEN dideklarasikan inline
   di shift_master.html (sebelum tag <script src="..."> ini) agar tersedia
   sebagai global variable.
============================================================================= */

let _editShiftId = null;
let _editShiftType = null;

// ── Buka modal edit ─────────────────────────────────────────────────────────
function openEditModal(shiftId, shiftData) {
  _editShiftId = shiftId;
  _editShiftType = shiftData.shift_type;

  document.getElementById("modal-edit-title").textContent =
    "Edit: " + shiftData.name;

  document.getElementById("edit-name").value = shiftData.name || "";
  document.getElementById("edit-work-start").value = shiftData.work_start || "";
  document.getElementById("edit-work-end").value = shiftData.work_end || "";
  document.getElementById("edit-cutoff").value = shiftData.cutoff_time || "";
  document.getElementById("edit-tolerance").value =
    shiftData.late_tolerance_minutes ?? 15;
  document.getElementById("edit-checkin-open-before").value =
    shiftData.checkin_open_before_minutes ?? 120;
  document.getElementById("edit-checkout-grace").value =
    shiftData.checkout_grace_minutes ?? 120;
  document.getElementById("edit-color").value =
    shiftData.color_hex || "#4f6ef7";
  document.getElementById("edit-color-hex").value =
    shiftData.color_hex || "#4f6ef7";
  document.getElementById("edit-crosses-midnight").checked =
    !!shiftData.crosses_midnight;
  document.getElementById("edit-error").style.display = "none";

  document.getElementById("modal-edit-shift").style.display = "flex";
}

// ── Tutup modal ─────────────────────────────────────────────────────────────
function closeEditModal() {
  document.getElementById("modal-edit-shift").style.display = "none";
  _editShiftId = null;
}

// ── Sinkron color picker ↔ text input ──────────────────────────────────────
document.getElementById("edit-color").addEventListener("input", (e) => {
  document.getElementById("edit-color-hex").value = e.target.value;
});
document.getElementById("edit-color-hex").addEventListener("input", (e) => {
  const v = e.target.value;
  if (/^#[0-9a-fA-F]{6}$/.test(v))
    document.getElementById("edit-color").value = v;
});

// ── Submit edit ─────────────────────────────────────────────────────────────
async function submitEdit() {
  if (!_editShiftId) return;

  const errEl = document.getElementById("edit-error");
  const spinEl = document.getElementById("edit-spin");
  const btnEl = document.getElementById("btn-edit-submit");

  errEl.style.display = "none";
  spinEl.style.display = "inline";
  btnEl.disabled = true;

  const body = {
    name: document.getElementById("edit-name").value.trim(),
    work_start: document.getElementById("edit-work-start").value,
    work_end: document.getElementById("edit-work-end").value,
    cutoff_time: document.getElementById("edit-cutoff").value,
    late_tolerance_minutes:
      parseInt(document.getElementById("edit-tolerance").value) || 15,
    checkin_open_before_minutes:
      parseInt(document.getElementById("edit-checkin-open-before").value) ||
      120,
    checkout_grace_minutes:
      parseInt(document.getElementById("edit-checkout-grace").value) || 120,
    color_hex:
      document.getElementById("edit-color-hex").value.trim() || "#4f6ef7",
    crosses_midnight: document.getElementById("edit-crosses-midnight").checked,
  };

  try {
    const res = await fetch(`/manager/shifts/${_editShiftId}`, {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": CSRF_TOKEN,
      },
      body: JSON.stringify(body),
    });
    const data = await res.json();

    if (!res.ok) {
      errEl.textContent = data.message || "Terjadi kesalahan.";
      errEl.style.display = "block";
      return;
    }

    // ── Update UI kartu tanpa reload halaman ──────────────────────────────
    const sid = _editShiftId;
    const el = (id) => document.getElementById(`${id}-${sid}`);

    if (el("val-range"))
      el("val-range").textContent =
        body.work_start +
        " – " +
        body.work_end +
        (body.crosses_midnight ? " +1" : "");

    if (el("val-cutoff")) el("val-cutoff").textContent = body.cutoff_time;

    if (el("val-tol"))
      el("val-tol").textContent = body.late_tolerance_minutes + " mnt";

    // Perbarui window check-in
    if (el("val-checkin-window")) {
      const openBefore = body.checkin_open_before_minutes || 120;
      const [wsh, wsm] = body.work_start.split(":").map(Number);
      const openMin = wsh * 60 + wsm - openBefore;
      const oh = Math.floor((((openMin % 1440) + 1440) % 1440) / 60);
      const om = (((openMin % 1440) + 1440) % 1440) % 60;
      el("val-checkin-window").textContent =
        String(oh).padStart(2, "0") +
        ":" +
        String(om).padStart(2, "0") +
        " – " +
        body.cutoff_time;
    }

    // Perbarui window check-out
    if (el("val-checkout-window")) {
      const grace = body.checkout_grace_minutes || 120;
      const [weh, wem] = body.work_end.split(":").map(Number);
      const closeMin = weh * 60 + wem + grace;
      const normalizedMin = ((closeMin % 1440) + 1440) % 1440;
      const ch = Math.floor(normalizedMin / 60);
      const cm = normalizedMin % 60;
      const closeStr =
        (body.crosses_midnight ? "+" : "") +
        String(ch).padStart(2, "0") +
        ":" +
        String(cm).padStart(2, "0");
      el("val-checkout-window").textContent =
        body.work_start + " – " + closeStr;
    }

    // Update aksen warna kartu
    const card = document.getElementById(`card-${sid}`);
    if (card) {
      const accent = card.querySelector(".sm-shift-card-accent");
      if (accent) accent.style.background = body.color_hex;
    }

    // Update chip scheduler di banner
    if (data.rescheduled && _editShiftType) {
      const chip = document.getElementById(
        `chip-auto_absent_${_editShiftType}`,
      );
      if (chip) chip.querySelector("strong").textContent = data.new_cutoff;
    }

    showToast("✓ " + (data.message || "Shift berhasil diperbarui."), "success");
    closeEditModal();
  } catch (err) {
    errEl.textContent = "Koneksi gagal. Coba lagi.";
    errEl.style.display = "block";
  } finally {
    spinEl.style.display = "none";
    btnEl.disabled = false;
  }
}

// ── Toast ───────────────────────────────────────────────────────────────────
function showToast(msg, type = "") {
  const t = document.getElementById("sm-toast");
  t.textContent = msg;
  t.className = "sm-toast " + type;
  t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 3500);
}

// ── Tutup modal saat klik luar ──────────────────────────────────────────────
document.getElementById("modal-edit-shift").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeEditModal();
});

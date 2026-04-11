/**
 * company_dayoffs.js — Halaman Libur Perusahaan (Manajer)
 */
(function () {
  "use strict";

  var I18N = window.DAYOFF_I18N || {};

  /* ── CSRF ──────────────────────────────────────────────────── */
  function csrfToken() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute("content") : "";
  }

  /* ── Fetch JSON helper ─────────────────────────────────────── */
  function fetchJSON(url, options) {
    var ctrl =
      typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer;
    if (ctrl) {
      options = Object.assign({}, options, { signal: ctrl.signal });
      timer = setTimeout(function () {
        ctrl.abort();
      }, 15000);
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

  /* ── Scroll lock ───────────────────────────────────────────── */
  var _locks = 0;
  function lockScroll() {
    _locks++;
    document.body.style.overflow = "hidden";
  }
  function unlockScroll() {
    _locks = Math.max(0, _locks - 1);
    if (!_locks) document.body.style.overflow = "";
  }
  window.addEventListener("pageshow", function () {
    _locks = 0;
    document.body.style.overflow = "";
  });

  /* ── Modal helpers ─────────────────────────────────────────── */
  function openModal(overlay, focusEl) {
    overlay.classList.add("is-open");
    overlay.removeAttribute("aria-hidden");
    lockScroll();
    setTimeout(function () {
      var el =
        focusEl ||
        overlay.querySelector(
          "button:not([disabled]), input, select, textarea",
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

  /* ── Toast ─────────────────────────────────────────────────── */
  function showToast(message, type) {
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
    var el = document.createElement("div");
    el.className = "flash flash-" + (type || "info");
    el.setAttribute("role", "alert");
    el.setAttribute("aria-live", "polite");
    var msg = document.createElement("span");
    msg.textContent = message;
    var close = document.createElement("button");
    close.className = "flash-close";
    close.setAttribute("aria-label", I18N.closeLabel || "Tutup");
    close.textContent = "×";
    close.addEventListener("click", function () {
      el.remove();
    });
    el.appendChild(msg);
    el.appendChild(close);
    wrap.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) el.remove();
    }, 5000);
  }

  /* ════════════════════════════════════════════════════════════
     MODAL TAMBAH — multi-date tag input
     ════════════════════════════════════════════════════════════ */
  var selectedDates = []; // array string ISO

  var btnOpen = document.getElementById("btnOpenDayoffModal");
  var modalOverlay = document.getElementById("dayoffModalOverlay");
  var btnClose = document.getElementById("btnCloseDayoffModal");
  var btnCancel = document.getElementById("btnCancelDayoffModal");
  var nameInput = document.getElementById("dayoffName");
  var nameError = document.getElementById("dayoffNameError");
  var dateInput = document.getElementById("dayoffDateInput");
  var btnAddDate = document.getElementById("btnAddDate");
  var tagsWrap = document.getElementById("dayoffTags");
  var dateError = document.getElementById("dayoffDateError");
  var scopeRadios = document.querySelectorAll('input[name="dayoff_scope"]');
  var officeWrap = document.getElementById("dayoffOfficeWrap");
  var officeSelect = document.getElementById("dayoffOffice");
  var officeError = document.getElementById("dayoffOfficeError");
  var noteArea = document.getElementById("dayoffNote");
  var btnSubmit = document.getElementById("btnSubmitDayoff");
  var submitText = document.getElementById("dayoffSubmitText");
  var submitSpinner = document.getElementById("dayoffSubmitSpinner");

  function getScope() {
    var checked = document.querySelector('input[name="dayoff_scope"]:checked');
    return checked ? checked.value : "all";
  }

  scopeRadios.forEach(function (r) {
    r.addEventListener("change", function () {
      if (officeWrap) officeWrap.hidden = this.value !== "office";
      if (officeError) officeError.hidden = true;
    });
  });

  function renderTags() {
    if (!tagsWrap) return;
    tagsWrap.innerHTML = "";
    selectedDates.forEach(function (ds) {
      var tag = document.createElement("span");
      tag.className = "dayoff-tag";
      // Format sederhana: ds adalah "YYYY-MM-DD"
      var parts = ds.split("-");
      tag.textContent = parts[2] + "/" + parts[1] + "/" + parts[0];
      var rm = document.createElement("button");
      rm.type = "button";
      rm.className = "dayoff-tag-remove";
      rm.setAttribute("aria-label", "Hapus " + ds);
      rm.textContent = "×";
      rm.addEventListener("click", function () {
        selectedDates = selectedDates.filter(function (d) {
          return d !== ds;
        });
        renderTags();
      });
      tag.appendChild(rm);
      tagsWrap.appendChild(tag);
    });
  }

  if (btnAddDate) {
    btnAddDate.addEventListener("click", function () {
      var val = dateInput ? dateInput.value : "";
      if (!val) return;
      if (selectedDates.indexOf(val) !== -1) {
        showToast(
          I18N.duplicateDate || "Tanggal sudah ditambahkan.",
          "warning",
        );
        return;
      }
      selectedDates.push(val);
      selectedDates.sort();
      if (dateError) dateError.hidden = true;
      renderTags();
      if (dateInput) dateInput.value = "";
    });
  }

  // Tekan Enter di date input = tambah tanggal
  if (dateInput) {
    dateInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        if (btnAddDate) btnAddDate.click();
      }
    });
  }

  function resetAddForm() {
    if (nameInput) nameInput.value = "";
    if (noteArea) noteArea.value = "";
    if (dateInput) dateInput.value = "";
    if (officeSelect) officeSelect.value = "";
    if (officeWrap) officeWrap.hidden = true;
    scopeRadios.forEach(function (r) {
      r.checked = r.value === "all";
    });
    selectedDates = [];
    renderTags();
    [nameError, dateError, officeError].forEach(function (el) {
      if (el) el.hidden = true;
    });
    setSubmitLoading(false);
  }

  function setSubmitLoading(on) {
    if (!btnSubmit) return;
    btnSubmit.disabled = on;
    if (submitText) submitText.hidden = on;
    if (submitSpinner) submitSpinner.hidden = !on;
  }

  function validateAddForm() {
    var ok = true;
    if (!nameInput || !nameInput.value.trim()) {
      if (nameError) nameError.hidden = false;
      ok = false;
    } else {
      if (nameError) nameError.hidden = true;
    }

    if (selectedDates.length === 0) {
      if (dateError) dateError.hidden = false;
      ok = false;
    } else {
      if (dateError) dateError.hidden = true;
    }

    if (getScope() === "office") {
      if (!officeSelect || !officeSelect.value) {
        if (officeError) officeError.hidden = false;
        ok = false;
      } else {
        if (officeError) officeError.hidden = true;
      }
    }
    return ok;
  }

  if (btnOpen)
    btnOpen.addEventListener("click", function () {
      resetAddForm();
      openModal(modalOverlay, nameInput);
    });
  if (btnClose)
    btnClose.addEventListener("click", function () {
      closeModal(modalOverlay, btnOpen);
    });
  if (btnCancel)
    btnCancel.addEventListener("click", function () {
      closeModal(modalOverlay, btnOpen);
    });
  if (modalOverlay) {
    modalOverlay.addEventListener("click", function (e) {
      if (e.target === modalOverlay) closeModal(modalOverlay, btnOpen);
    });
  }

  if (btnSubmit) {
    btnSubmit.addEventListener("click", function () {
      if (!validateAddForm()) return;
      setSubmitLoading(true);
      fetchJSON("/manager/company-dayoffs", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken(),
        },
        body: JSON.stringify({
          name: nameInput ? nameInput.value.trim() : "",
          dates: selectedDates,
          applies_to: getScope(),
          office_id:
            getScope() === "office" && officeSelect ? officeSelect.value : null,
          note: noteArea ? noteArea.value.trim() : "",
        }),
      })
        .then(function (res) {
          return res.json().then(function (d) {
            return { ok: res.ok, d: d };
          });
        })
        .then(function (r) {
          if (r.ok) {
            closeModal(modalOverlay, btnOpen);
            showToast(r.d.message || "Libur berhasil ditambahkan.", "success");
            setTimeout(function () {
              location.reload();
            }, 900);
          } else {
            showToast(r.d.message || "Terjadi kesalahan.", "danger");
            setSubmitLoading(false);
          }
        })
        .catch(function () {
          showToast("Gagal terhubung.", "danger");
          setSubmitLoading(false);
        });
    });
  }

  /* ════════════════════════════════════════════════════════════
     MODAL EDIT
     ════════════════════════════════════════════════════════════ */
  var editOverlay = document.getElementById("editDayoffOverlay");
  var btnCloseEdit = document.getElementById("btnCloseEditDayoff");
  var btnCancelEdit = document.getElementById("btnCancelEditDayoff");
  var editNameInput = document.getElementById("editDayoffName");
  var editNameError = document.getElementById("editDayoffNameError");
  var editNoteArea = document.getElementById("editDayoffNote");
  var btnConfirmEdit = document.getElementById("btnConfirmEditDayoff");
  var editText = document.getElementById("editDayoffText");
  var editSpinner = document.getElementById("editDayoffSpinner");
  var editTargetId = null;

  function setEditLoading(on) {
    if (!btnConfirmEdit) return;
    btnConfirmEdit.disabled = on;
    if (editText) editText.hidden = on;
    if (editSpinner) editSpinner.hidden = !on;
  }

  function doOpenEdit(id, name, note) {
    editTargetId = id;
    if (editNameInput) editNameInput.value = name || "";
    if (editNoteArea) editNoteArea.value = note || "";
    if (editNameError) editNameError.hidden = true;
    setEditLoading(false);
    openModal(editOverlay, editNameInput);
  }
  function doCloseEdit() {
    editTargetId = null;
    closeModal(editOverlay);
  }

  if (btnCloseEdit) btnCloseEdit.addEventListener("click", doCloseEdit);
  if (btnCancelEdit) btnCancelEdit.addEventListener("click", doCloseEdit);
  if (editOverlay)
    editOverlay.addEventListener("click", function (e) {
      if (e.target === editOverlay) doCloseEdit();
    });

  if (btnConfirmEdit) {
    btnConfirmEdit.addEventListener("click", function () {
      if (!editTargetId) return;
      var name = editNameInput ? editNameInput.value.trim() : "";
      if (!name) {
        if (editNameError) editNameError.hidden = false;
        return;
      }
      if (editNameError) editNameError.hidden = true;
      setEditLoading(true);
      fetchJSON("/manager/company-dayoffs/" + editTargetId, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken(),
        },
        body: JSON.stringify({
          name: name,
          note: editNoteArea ? editNoteArea.value.trim() : "",
        }),
      })
        .then(function (res) {
          return res.json().then(function (d) {
            return { ok: res.ok, d: d };
          });
        })
        .then(function (r) {
          if (r.ok) {
            doCloseEdit();
            showToast(r.d.message || "Libur diperbarui.", "success");
            setTimeout(function () {
              location.reload();
            }, 900);
          } else {
            showToast(r.d.message || "Gagal memperbarui.", "danger");
            setEditLoading(false);
          }
        })
        .catch(function () {
          showToast("Gagal terhubung.", "danger");
          setEditLoading(false);
        });
    });
  }

  /* ════════════════════════════════════════════════════════════
     MODAL HAPUS
     ════════════════════════════════════════════════════════════ */
  var deleteOverlay = document.getElementById("deleteDayoffOverlay");
  var btnCloseDelete = document.getElementById("btnCloseDeleteDayoff");
  var btnCancelDelete = document.getElementById("btnCancelDeleteDayoff");
  var btnConfirmDelete = document.getElementById("btnConfirmDeleteDayoff");
  var deleteNameEl = document.getElementById("deleteDayoffName");
  var deleteDateEl = document.getElementById("deleteDayoffDate");
  var deleteText = document.getElementById("deleteDayoffText");
  var deleteSpinner = document.getElementById("deleteDayoffSpinner");
  var deleteTargetId = null;

  function setDeleteLoading(on) {
    if (!btnConfirmDelete) return;
    btnConfirmDelete.disabled = on;
    if (deleteText) deleteText.hidden = on;
    if (deleteSpinner) deleteSpinner.hidden = !on;
  }

  function doOpenDelete(id, name, dateLabel) {
    deleteTargetId = id;
    if (deleteNameEl) deleteNameEl.textContent = name || "";
    if (deleteDateEl) deleteDateEl.textContent = dateLabel || "";
    setDeleteLoading(false);
    openModal(deleteOverlay, btnConfirmDelete);
  }
  function doCloseDelete() {
    deleteTargetId = null;
    closeModal(deleteOverlay);
  }

  if (btnCloseDelete) btnCloseDelete.addEventListener("click", doCloseDelete);
  if (btnCancelDelete) btnCancelDelete.addEventListener("click", doCloseDelete);
  if (deleteOverlay)
    deleteOverlay.addEventListener("click", function (e) {
      if (e.target === deleteOverlay) doCloseDelete();
    });

  if (btnConfirmDelete) {
    btnConfirmDelete.addEventListener("click", function () {
      if (!deleteTargetId) return;
      setDeleteLoading(true);
      fetchJSON("/manager/company-dayoffs/" + deleteTargetId, {
        method: "DELETE",
        headers: { "X-CSRFToken": csrfToken() },
      })
        .then(function (res) {
          return res.json().then(function (d) {
            return { ok: res.ok, d: d };
          });
        })
        .then(function (r) {
          if (r.ok) {
            doCloseDelete();
            showToast(r.d.message || "Libur dihapus.", "success");
            setTimeout(function () {
              location.reload();
            }, 900);
          } else {
            showToast(r.d.message || "Gagal menghapus.", "danger");
            setDeleteLoading(false);
          }
        })
        .catch(function () {
          showToast("Gagal terhubung.", "danger");
          setDeleteLoading(false);
        });
    });
  }

  /* ── Delegasi klik tombol edit / hapus di tabel ──────────────── */
  document.addEventListener("click", function (e) {
    var editBtn = e.target.closest(".btn-edit-dayoff");
    if (editBtn) {
      doOpenEdit(
        editBtn.dataset.id,
        editBtn.dataset.name,
        editBtn.dataset.note,
      );
      return;
    }
    var delBtn = e.target.closest(".btn-delete-dayoff");
    if (delBtn) {
      doOpenDelete(delBtn.dataset.id, delBtn.dataset.name, delBtn.dataset.date);
    }
  });

  /* ── Escape key ───────────────────────────────────────────────── */
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if (deleteOverlay && deleteOverlay.classList.contains("is-open"))
      doCloseDelete();
    else if (editOverlay && editOverlay.classList.contains("is-open"))
      doCloseEdit();
    else if (modalOverlay && modalOverlay.classList.contains("is-open"))
      closeModal(modalOverlay, btnOpen);
  });
})();

/* =============================================================================
   profile.js — Halaman Profil Karyawan
   CC Indonesia
   Handles: edit field modal, password change modal, AJAX save
   ============================================================================= */

(function () {
  "use strict";

  /* ── Helpers ──────────────────────────────────────────────────────────────── */

  function getCsrf() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  async function apiFetch(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrf(),
      },
      body: JSON.stringify(body),
    });
    return res.json();
  }

  function showError(el, msg) {
    if (el) {
      el.textContent = msg;
    }
  }

  function clearError(el) {
    if (el) {
      el.textContent = "";
    }
  }

  function setInputError(input, errEl, msg) {
    input.classList.add("is-error");
    showError(errEl, msg);
  }

  function clearInputError(input, errEl) {
    input.classList.remove("is-error");
    clearError(errEl);
  }

  function setSpinner(btn, spinner, active) {
    btn.disabled = active;
    if (spinner) spinner.classList.toggle("is-visible", active);
  }

  /* ── Eye icon SVG ─────────────────────────────────────────────────────────── */
  const EYE_OPEN = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>`;
  const EYE_CLOSED = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17.94 17.94A10.07 10.07 0 0112 20c-7 0-11-8-11-8a18.45 18.45 0 015.06-5.94M9.9 4.24A9.12 9.12 0 0112 4c7 0 11 8 11 8a18.5 18.5 0 01-2.16 3.19m-6.72-1.07a3 3 0 11-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>`;

  /* ── Fill eye icons on password toggles ──────────────────────────────────── */
  document.querySelectorAll(".profile-pwd-toggle").forEach((btn) => {
    btn.innerHTML = EYE_OPEN;
    btn.addEventListener("click", () => {
      const targetId = btn.dataset.target;
      const input = document.getElementById(targetId);
      if (!input) return;
      const isPass = input.type === "password";
      input.type = isPass ? "text" : "password";
      btn.innerHTML = isPass ? EYE_CLOSED : EYE_OPEN;
    });
  });

  /* ══════════════════════════════════════════════════════════════════════════
     MODAL — Edit field (nama, telepon, rekening, bank, kota)
  ══════════════════════════════════════════════════════════════════════════ */

  const editModal = document.getElementById("edit-modal");
  const modalTitle = document.getElementById("modal-title");
  const modalDesc = document.getElementById("modal-desc");
  const modalLabel = document.getElementById("modal-input-label");
  const modalInput = document.getElementById("modal-input");
  const modalError = document.getElementById("modal-error");
  const modalClose = document.getElementById("modal-close");
  const modalCancel = document.getElementById("modal-cancel");
  const modalSave = document.getElementById("modal-save");
  const modalSpinner = document.getElementById("modal-spinner");

  let activeField = null;

  const FIELD_META = {
    fullname: {
      label: "Nama Lengkap",
      desc: "Masukkan nama lengkap Anda.",
      type: "text",
      min: 2,
    },
    phone: {
      label: "No. Telepon",
      desc: "Format: 08xx atau +628xx.",
      type: "tel",
      min: 0,
    },
    account_number: {
      label: "No. Rekening",
      desc: "Nomor rekening bank Anda.",
      type: "text",
      min: 0,
    },
    bank_name: {
      label: "Nama Bank",
      desc: "Contoh: BCA, Mandiri, BNI.",
      type: "text",
      min: 0,
    },
    bank_branch: {
      label: "Kota Pembukaan Rekening",
      desc: "Kota/cabang tempat rekening dibuka.",
      type: "text",
      min: 0,
    },
  };

  function openEditModal(btn) {
    const field = btn.dataset.field;
    const current = btn.dataset.current || "";
    const meta = FIELD_META[field] || {
      label: field,
      desc: "",
      type: "text",
      min: 0,
    };

    activeField = field;

    modalTitle.textContent = "Edit " + meta.label;
    modalDesc.textContent = meta.desc;
    modalLabel.textContent = meta.label;
    modalInput.type = meta.type;
    modalInput.value = current;
    clearInputError(modalInput, modalError);
    modalSave.disabled = false;

    editModal.classList.add("is-open");
    setTimeout(() => modalInput.focus(), 80);
  }

  /* ── Smooth close helper — animasikan sebelum benar-benar ditutup ─────────── */
  function smoothClose(overlayEl, afterFn) {
    overlayEl.classList.add("is-closing");
    setTimeout(() => {
      overlayEl.classList.remove("is-open", "is-closing");
      if (afterFn) afterFn();
    }, 200);
  }

  function closeEditModal() {
    smoothClose(editModal, () => {
      activeField = null;
      clearInputError(modalInput, modalError);
    });
  }

  /* Buka modal dari semua tombol edit (kecuali password DAN tombol bank terintegrasi) */
  document
    .querySelectorAll(
      ".profile-edit-btn:not(#btn-change-password):not(#btn-edit-bank)",
    )
    .forEach((btn) => {
      btn.addEventListener("click", () => openEditModal(btn));
    });

  modalClose.addEventListener("click", closeEditModal);
  modalCancel.addEventListener("click", closeEditModal);
  editModal.addEventListener("click", (e) => {
    if (e.target === editModal) closeEditModal();
  });

  /* Simpan field */
  modalSave.addEventListener("click", async () => {
    const value = modalInput.value.trim();
    const meta = FIELD_META[activeField] || {};

    clearInputError(modalInput, modalError);

    if (meta.min && value.length < meta.min) {
      setInputError(modalInput, modalError, `Minimal ${meta.min} karakter.`);
      return;
    }

    /* Validasi format nomor telepon */
    if (activeField === "phone" && value) {
      if (!/^(\+62|08)[0-9]{8,12}$/.test(value)) {
        setInputError(
          modalInput,
          modalError,
          "Format tidak valid. Gunakan 08xx atau +628xx (10–15 digit).",
        );
        return;
      }
    }

    setSpinner(modalSave, modalSpinner, true);

    try {
      const data = await apiFetch("/employee/profile/update", {
        field: activeField,
        value: value,
      });

      if (data.ok) {
        /* Update tampilan nilai di halaman tanpa reload */
        const valEl = document.getElementById("val-" + activeField);
        if (valEl) {
          if (value) {
            valEl.textContent = value;
          } else {
            valEl.innerHTML = '<span class="text-faint">—</span>';
          }
        }
        /* Update data-current pada semua tombol edit field ini */
        document
          .querySelectorAll(`.profile-edit-btn[data-field="${activeField}"]`)
          .forEach((b) => {
            b.dataset.current = value;
          });
        closeEditModal();
      } else {
        setInputError(modalInput, modalError, data.error || "Gagal menyimpan.");
      }
    } catch (err) {
      setInputError(modalInput, modalError, "Terjadi kesalahan jaringan.");
    } finally {
      setSpinner(modalSave, modalSpinner, false);
    }
  });

  /* Enter di input → klik simpan */
  modalInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !modalSave.disabled) modalSave.click();
  });

  /* ── Validasi real-time: tolak karakter non-angka untuk field numerik ── */
  const NUMERIC_FIELDS = new Set(["account_number"]);
  const PHONE_REGEX = /^(\+62|08)[0-9]{8,12}$/;

  modalInput.addEventListener("input", () => {
    if (!activeField) return;

    /* No. Telepon: hanya izinkan + dan angka, block karakter lain live */
    if (activeField === "phone") {
      const cleaned = modalInput.value.replace(/[^0-9+]/g, "");
      if (cleaned !== modalInput.value) {
        modalInput.value = cleaned;
        setInputError(
          modalInput,
          modalError,
          "Nomor telepon hanya boleh berisi angka (atau +62).",
        );
      } else {
        clearInputError(modalInput, modalError);
      }
      return;
    }

    /* No. Rekening (jika masih via modal generik): hanya angka */
    if (NUMERIC_FIELDS.has(activeField)) {
      const cleaned = modalInput.value.replace(/[^0-9]/g, "");
      if (cleaned !== modalInput.value) {
        modalInput.value = cleaned;
        setInputError(
          modalInput,
          modalError,
          "Nomor rekening hanya boleh berisi angka.",
        );
      } else {
        clearInputError(modalInput, modalError);
      }
    }
  });

  /* ══════════════════════════════════════════════════════════════════════════
     MODAL — Ganti Kata Sandi
  ══════════════════════════════════════════════════════════════════════════ */

  const pwdModal = document.getElementById("password-modal");
  const pwdClose = document.getElementById("pwd-modal-close");
  const pwdCancel = document.getElementById("pwd-modal-cancel");
  const pwdSave = document.getElementById("pwd-modal-save");
  const pwdSpinner = document.getElementById("pwd-spinner");
  const pwdError = document.getElementById("pwd-error");
  const pwdCurrent = document.getElementById("pwd-current");
  const pwdNew = document.getElementById("pwd-new");
  const pwdConfirm = document.getElementById("pwd-confirm");
  const pwdStrength = document.getElementById("pwd-strength");
  const btnChangePwd = document.getElementById("btn-change-password");

  function openPwdModal() {
    [pwdCurrent, pwdNew, pwdConfirm].forEach((i) => {
      i.value = "";
      i.classList.remove("is-error");
    });
    clearError(pwdError);
    if (pwdStrength) {
      pwdStrength.textContent = "";
      pwdStrength.className = "profile-pwd-strength";
    }
    pwdSave.disabled = false;
    pwdModal.classList.add("is-open");
    setTimeout(() => pwdCurrent.focus(), 80);
  }

  function closePwdModal() {
    smoothClose(pwdModal);
  }

  if (btnChangePwd) btnChangePwd.addEventListener("click", openPwdModal);
  if (pwdClose) pwdClose.addEventListener("click", closePwdModal);
  if (pwdCancel) pwdCancel.addEventListener("click", closePwdModal);
  pwdModal.addEventListener("click", (e) => {
    if (e.target === pwdModal) closePwdModal();
  });

  /* Password strength meter */
  const STRENGTH_LEVELS = [
    { label: "Sangat Lemah", cls: "strength-very-weak", min: 0 },
    { label: "Lemah", cls: "strength-weak", min: 6 },
    { label: "Cukup", cls: "strength-fair", min: 8 },
    { label: "Kuat", cls: "strength-strong", min: 10 },
    { label: "Sangat Kuat", cls: "strength-very-strong", min: 12 },
  ];

  function measureStrength(pwd) {
    let score = 0;
    if (pwd.length >= 8) score++;
    if (pwd.length >= 12) score++;
    if (/[A-Z]/.test(pwd)) score++;
    if (/[a-z]/.test(pwd)) score++;
    if (/[0-9]/.test(pwd)) score++;
    if (/[^A-Za-z0-9]/.test(pwd)) score++;
    return Math.min(score, STRENGTH_LEVELS.length - 1);
  }

  if (pwdNew && pwdStrength) {
    pwdNew.addEventListener("input", () => {
      const val = pwdNew.value;
      if (!val) {
        pwdStrength.textContent = "";
        pwdStrength.className = "profile-pwd-strength";
        return;
      }
      const idx = measureStrength(val);
      const level = STRENGTH_LEVELS[idx];
      pwdStrength.textContent = level.label;
      pwdStrength.className = "profile-pwd-strength " + level.cls;
      /* Jika confirm sudah diisi, re-validate live agar state sinkron */
      if (pwdConfirm.value.trim()) {
        if (pwdNew.value.trim() === pwdConfirm.value.trim()) {
          pwdConfirm.classList.remove("is-error");
          clearError(pwdError);
        } else {
          pwdConfirm.classList.add("is-error");
          showError(pwdError, "Konfirmasi kata sandi tidak cocok.");
        }
      }
    });
  }

  /* Live validation: hapus/tampilkan error confirm saat user sedang mengetik ulang */
  if (pwdConfirm) {
    pwdConfirm.addEventListener("input", () => {
      if (pwdConfirm.value.trim() === pwdNew.value.trim()) {
        pwdConfirm.classList.remove("is-error");
        clearError(pwdError);
      } else {
        /* Hanya tampilkan error kalau field sudah pernah punya isi */
        if (pwdConfirm.value.trim().length > 0) {
          pwdConfirm.classList.add("is-error");
        }
      }
    });
  }

  /* Simpan password */
  if (pwdSave) {
    pwdSave.addEventListener("click", async () => {
      /* Trim spasi tak kasat mata yang kadang diinject browser/autofill */
      const cur = pwdCurrent.value.trim();
      const nw = pwdNew.value.trim();
      const conf = pwdConfirm.value.trim();

      [pwdCurrent, pwdNew, pwdConfirm].forEach((i) =>
        i.classList.remove("is-error"),
      );
      clearError(pwdError);

      if (!cur) {
        setInputError(pwdCurrent, pwdError, "Masukkan kata sandi saat ini.");
        return;
      }
      if (nw.length < 8) {
        setInputError(pwdNew, pwdError, "Kata sandi baru minimal 8 karakter.");
        return;
      }
      if (nw !== conf) {
        setInputError(
          pwdConfirm,
          pwdError,
          "Konfirmasi kata sandi tidak cocok.",
        );
        return;
      }

      setSpinner(pwdSave, pwdSpinner, true);

      try {
        const data = await apiFetch("/employee/profile/change-password", {
          current_password: cur,
          new_password: nw,
          confirm_password: conf /* FIX: backend memvalidasi field ini */,
        });

        if (data.ok) {
          closePwdModal();
          /* Update tanggal terakhir ubah di UI */
          const changedEl = document.querySelector(
            ".profile-password-changed-at",
          );
          if (changedEl) {
            const now = new Date();
            const fmt = now.toLocaleDateString("id-ID", {
              day: "numeric",
              month: "short",
              year: "numeric",
            });
            changedEl.textContent = "Diubah " + fmt;
          }
        } else {
          showError(pwdError, data.error || "Gagal menyimpan kata sandi.");
          if (data.error && data.error.toLowerCase().includes("saat ini")) {
            pwdCurrent.classList.add("is-error");
          }
        }
      } catch (err) {
        showError(pwdError, "Terjadi kesalahan jaringan.");
      } finally {
        setSpinner(pwdSave, pwdSpinner, false);
      }
    });
  }

  /* ══════════════════════════════════════════════════════════════════════════
     MODAL — Edit Rekening Bank (Terintegrasi)
     Semua field (bank, nomor rekening, konfirmasi, kota) dalam satu modal.
  ══════════════════════════════════════════════════════════════════════════ */

  const bankModal = document.getElementById("bank-modal");
  const bankModalClose = document.getElementById("bank-modal-close");
  const bankModalCancel = document.getElementById("bank-modal-cancel");
  const bankModalSave = document.getElementById("bank-modal-save");
  const bankSpinner = document.getElementById("bank-spinner");
  const bankGeneralError = document.getElementById("bank-general-error");

  const bankSelect = document.getElementById("bank-select");
  const bankNameCustom = document.getElementById("bank-name-custom");
  const bankSelectError = document.getElementById("bank-select-error");
  const bankDigitHint = document.getElementById("bank-digit-hint");

  const bankAccountInput = document.getElementById("bank-account-number");
  const bankAccountError = document.getElementById("bank-account-error");
  const bankConfirmInput = document.getElementById("bank-account-confirm");
  const bankConfirmError = document.getElementById("bank-confirm-error");
  const bankAccountNameInput = document.getElementById("bank-account-name");
  const bankAccountNameError = document.getElementById(
    "bank-account-name-error",
  );
  const bankBranchInput = document.getElementById("bank-branch");
  const bankBranchError = document.getElementById("bank-branch-error");
  const bankBranchGroup = document.getElementById("bank-branch-group");
  const bankBranchLabel = document.getElementById("bank-branch-label");
  const bankKcpInput = document.getElementById("bank-kcp");
  const bankKcpGroup = document.getElementById("bank-kcp-group");
  const btnEditBank = document.getElementById("btn-edit-bank");

  /* ── Konfigurasi digit per bank ──────────────────────────────────────── */
  const BANK_DIGITS = {
    BCA: 10,
    BNI: 10,
    BRI: 15,
    Mandiri: 13,
    BSI: 10,
    "CIMB Niaga": 13,
    Danamon: 10,
    Permata: 10,
    BTN: 13,
    Maybank: 12,
    Panin: 15,
    OCBC: 10,
    UOB: 13,
    SeaBank: 12,
    BNC: 10,
    "Jenius/SMBC": 10,
    "Allo Bank": 10,
    Jago: 10,
    "Blu BCA Digital": 16,
    "Motion Banking": 10,
    Superbank: 10,
  };
  const EWALLET_BANKS = new Set([
    "GoPay",
    "OVO",
    "DANA",
    "ShopeePay",
    "LinkAja",
  ]);
  const EWALLET_REGEX = /^(\+62|08)[0-9]{8,11}$/;

  /* Resolve config dari pilihan select yang aktif */
  function getSelectedBankConfig() {
    const opt = bankSelect.options[bankSelect.selectedIndex];
    if (!opt || !opt.value) return null;
    return {
      value: opt.value,
      digits: opt.dataset.digits, // "10" | "ewallet" | "other"
      type: opt.dataset.type || "bank",
    };
  }

  /* Tampilkan/sembunyikan input bank lainnya & update hint + label dinamis */
  function onBankSelectChange() {
    const cfg = getSelectedBankConfig();
    clearInputError(bankSelect, bankSelectError);
    clearInputError(bankAccountInput, bankAccountError);
    clearInputError(bankConfirmInput, bankConfirmError);

    if (!cfg) {
      bankNameCustom.style.display = "none";
      bankDigitHint.textContent = "";
      validateBankForm();
      return;
    }

    const isEwallet = cfg.type === "ewallet";

    if (cfg.value === "__other__") {
      bankNameCustom.style.display = "block";
      bankDigitHint.textContent = "6–20 digit";
    } else {
      bankNameCustom.style.display = "none";
      if (isEwallet) {
        bankDigitHint.textContent = "Format no. HP";
      } else if (cfg.digits && cfg.digits !== "other") {
        bankDigitHint.textContent = `${cfg.digits} digit`;
      } else {
        bankDigitHint.textContent = "6–20 digit";
      }
    }

    /* ── Label dinamis berdasarkan tipe e-wallet / bank ── */
    const lblAccNumber = document.querySelector(
      'label[for="bank-account-number"]',
    );
    const lblAccConfirm = document.querySelector(
      'label[for="bank-account-confirm"]',
    );

    if (isEwallet) {
      if (lblAccNumber) lblAccNumber.firstChild.textContent = "No. HP / Akun";
      if (lblAccConfirm) lblAccConfirm.textContent = "Konfirmasi No. HP / Akun";
      if (bankAccountInput)
        bankAccountInput.placeholder = "Contoh: 08xxxxxxxxxx";
      if (bankConfirmInput)
        bankConfirmInput.placeholder = "Ulangi no. HP / akun";
      /* Sembunyikan kota pembukaan & KCP */
      if (bankBranchGroup) bankBranchGroup.style.display = "none";
      if (bankKcpGroup) bankKcpGroup.style.display = "none";
    } else {
      if (lblAccNumber) lblAccNumber.firstChild.textContent = "No. Rekening";
      if (lblAccConfirm) lblAccConfirm.textContent = "Konfirmasi No. Rekening";
      if (bankAccountInput)
        bankAccountInput.placeholder = "Masukkan nomor rekening";
      if (bankConfirmInput)
        bankConfirmInput.placeholder = "Ulangi nomor rekening";
      /* Tampilkan kembali kota & KCP */
      if (bankBranchGroup) bankBranchGroup.style.display = "";
      if (bankKcpGroup) bankKcpGroup.style.display = "";
    }

    validateBankForm();
  }

  /* Validasi nomor rekening sesuai bank — return error string atau "" */
  function validateAccountNumber(value, cfg) {
    if (!value) return "Nomor rekening tidak boleh kosong.";

    if (!cfg) return "";

    if (cfg.digits === "ewallet") {
      if (!EWALLET_REGEX.test(value)) {
        return "Format nomor e-wallet tidak valid (08xx atau +628xx, 10–13 digit).";
      }
      return "";
    }

    if (!/^[0-9]+$/.test(value)) {
      return "Nomor rekening hanya boleh berisi angka.";
    }

    if (cfg.digits === "other" || cfg.value === "__other__") {
      if (value.length < 6 || value.length > 20) {
        return "Nomor rekening harus 6–20 digit.";
      }
      return "";
    }

    const expected = parseInt(cfg.digits, 10);
    if (!isNaN(expected) && value.length !== expected) {
      return `Nomor rekening ${cfg.value} harus tepat ${expected} digit.`;
    }

    return "";
  }

  /* Validasi keseluruhan form bank; enable/disable submit */
  function validateBankForm() {
    const cfg = getSelectedBankConfig();
    const accVal = (bankAccountInput.value || "").trim();
    const confVal = (bankConfirmInput.value || "").trim();
    const accNameVal = bankAccountNameInput
      ? (bankAccountNameInput.value || "").trim()
      : "";

    /* Kondisi minimal untuk enable tombol simpan */
    const bankChosen = cfg && cfg.value && cfg.value !== "";
    const customFilled =
      cfg && cfg.value === "__other__"
        ? (bankNameCustom.value || "").trim().length >= 2
        : true;
    const accOk =
      bankChosen && validateAccountNumber(accVal, cfg) === "" && accVal !== "";
    const confirmMatch = accOk && confVal === accVal && confVal !== "";
    const accNameOk = accNameVal.length >= 2;

    bankModalSave.disabled = !(
      bankChosen &&
      customFilled &&
      accOk &&
      confirmMatch &&
      accNameOk
    );

    /* Visual match indicator pada confirm field */
    if (confVal && accVal) {
      if (confVal === accVal) {
        bankConfirmInput.classList.add("is-match");
        bankConfirmInput.classList.remove("is-error");
        clearError(bankConfirmError);
      } else {
        bankConfirmInput.classList.remove("is-match");
      }
    } else {
      bankConfirmInput.classList.remove("is-match");
    }
  }

  /* ── Buka modal bank ─────────────────────────────────────────────────── */
  function openBankModal() {
    if (!btnEditBank) return;

    /* Pre-fill dari data atribut tombol */
    const currentAccount = btnEditBank.dataset.account || "";
    const currentAccountName = btnEditBank.dataset.accountName || "";
    const currentBank = btnEditBank.dataset.bank || "";
    const currentBranch = btnEditBank.dataset.branch || "";
    const currentKcp = btnEditBank.dataset.kcp || "";

    /* Reset semua field */
    bankAccountInput.value = currentAccount;
    bankConfirmInput.value = "";
    if (bankAccountNameInput) bankAccountNameInput.value = currentAccountName;
    bankBranchInput.value = currentBranch;
    if (bankKcpInput) bankKcpInput.value = currentKcp;
    bankNameCustom.value = "";
    bankNameCustom.style.display = "none";
    bankDigitHint.textContent = "";

    /* Reset errors */
    [bankSelect, bankAccountInput, bankConfirmInput, bankBranchInput]
      .filter(Boolean)
      .forEach((el) => {
        el.classList.remove("is-error", "is-match");
      });
    if (bankKcpInput) bankKcpInput.classList.remove("is-error");
    if (bankAccountNameInput) bankAccountNameInput.classList.remove("is-error");
    [
      bankSelectError,
      bankAccountError,
      bankConfirmError,
      bankBranchError,
      bankGeneralError,
    ]
      .filter(Boolean)
      .forEach(clearError);
    const bankKcpError = document.getElementById("bank-kcp-error");
    if (bankKcpError) clearError(bankKcpError);
    if (bankAccountNameError) clearError(bankAccountNameError);

    /* Pilih bank di dropdown */
    let found = false;
    for (let i = 0; i < bankSelect.options.length; i++) {
      if (bankSelect.options[i].value === currentBank) {
        bankSelect.selectedIndex = i;
        found = true;
        break;
      }
    }
    if (!found && currentBank) {
      /* Bank ada tapi tidak di list — pilih "Bank Lainnya" dan isi manual */
      for (let i = 0; i < bankSelect.options.length; i++) {
        if (bankSelect.options[i].value === "__other__") {
          bankSelect.selectedIndex = i;
          break;
        }
      }
      bankNameCustom.value = currentBank;
      bankNameCustom.style.display = "block";
    } else if (!found) {
      bankSelect.selectedIndex = 0;
    }

    onBankSelectChange(); /* update hint & button state */
    bankModalSave.disabled = true; /* selalu require konfirmasi ulang */

    bankModal.classList.add("is-open");
    setTimeout(() => bankSelect.focus(), 80);
  }

  function closeBankModal() {
    smoothClose(bankModal);
  }

  if (btnEditBank) btnEditBank.addEventListener("click", openBankModal);
  if (bankModalClose) bankModalClose.addEventListener("click", closeBankModal);
  if (bankModalCancel)
    bankModalCancel.addEventListener("click", closeBankModal);
  if (bankModal)
    bankModal.addEventListener("click", (e) => {
      if (e.target === bankModal) closeBankModal();
    });

  /* ── Event listeners untuk validasi live ─────────────────────────────── */
  if (bankSelect) bankSelect.addEventListener("change", onBankSelectChange);
  if (bankNameCustom)
    bankNameCustom.addEventListener("input", validateBankForm);

  if (bankAccountInput) {
    bankAccountInput.addEventListener("input", () => {
      const cfg = getSelectedBankConfig();
      /* E-wallet: biarkan + dan angka. Bank biasa: angka only */
      if (cfg && cfg.digits === "ewallet") {
        const cleaned = bankAccountInput.value.replace(/[^0-9+]/g, "");
        if (cleaned !== bankAccountInput.value)
          bankAccountInput.value = cleaned;
      } else {
        const cleaned = bankAccountInput.value.replace(/[^0-9]/g, "");
        if (cleaned !== bankAccountInput.value) {
          bankAccountInput.value = cleaned;
          setInputError(
            bankAccountInput,
            bankAccountError,
            "Nomor rekening hanya boleh berisi angka.",
          );
        } else {
          clearInputError(bankAccountInput, bankAccountError);
        }
      }
      bankConfirmInput.classList.remove("is-match", "is-error");
      clearError(bankConfirmError);
      validateBankForm();
    });
  }

  if (bankConfirmInput) {
    bankConfirmInput.addEventListener("input", () => {
      const cfg = getSelectedBankConfig();
      /* Sama enforcement dengan input utama */
      if (!cfg || cfg.digits !== "ewallet") {
        const cleaned = bankConfirmInput.value.replace(/[^0-9]/g, "");
        if (cleaned !== bankConfirmInput.value)
          bankConfirmInput.value = cleaned;
      }
      clearInputError(bankConfirmInput, bankConfirmError);
      validateBankForm();
    });
  }

  if (bankBranchInput) {
    bankBranchInput.addEventListener("input", () => {
      clearInputError(bankBranchInput, bankBranchError);
    });
  }

  if (bankAccountNameInput) {
    bankAccountNameInput.addEventListener("input", () => {
      if (bankAccountNameError) clearError(bankAccountNameError);
      bankAccountNameInput.classList.remove("is-error");
      validateBankForm();
    });
  }

  /* ── Simpan rekening bank ────────────────────────────────────────────── */
  if (bankModalSave) {
    bankModalSave.addEventListener("click", async () => {
      /* Ambil nilai */
      const cfg = getSelectedBankConfig();
      const accVal = (bankAccountInput.value || "").trim();
      const confVal = (bankConfirmInput.value || "").trim();
      const branchVal = (bankBranchInput.value || "").trim();
      const kcpVal = bankKcpInput ? (bankKcpInput.value || "").trim() : "";
      const accNameVal = bankAccountNameInput
        ? (bankAccountNameInput.value || "").trim()
        : "";

      let bankName = "";
      if (cfg && cfg.value === "__other__") {
        bankName = (bankNameCustom.value || "").trim();
      } else if (cfg) {
        bankName = cfg.value;
      }

      /* Reset errors */
      [bankSelect, bankAccountInput, bankConfirmInput, bankBranchInput].forEach(
        (el) => {
          el.classList.remove("is-error");
        },
      );
      if (bankAccountNameInput)
        bankAccountNameInput.classList.remove("is-error");
      [
        bankSelectError,
        bankAccountError,
        bankConfirmError,
        bankBranchError,
        bankGeneralError,
      ].forEach(clearError);
      if (bankAccountNameError) clearError(bankAccountNameError);

      /* Validasi frontend */
      let hasError = false;

      if (!cfg || !cfg.value) {
        setInputError(bankSelect, bankSelectError, "Pilih bank atau e-wallet.");
        hasError = true;
      } else if (cfg.value === "__other__" && bankName.length < 2) {
        setInputError(
          bankNameCustom,
          bankSelectError,
          "Masukkan nama bank (min 2 karakter).",
        );
        hasError = true;
      }

      if (!hasError) {
        const accErr = validateAccountNumber(accVal, cfg);
        if (accErr) {
          setInputError(bankAccountInput, bankAccountError, accErr);
          hasError = true;
        }
      }

      if (!hasError && accVal !== confVal) {
        setInputError(
          bankConfirmInput,
          bankConfirmError,
          "Konfirmasi nomor rekening tidak cocok.",
        );
        hasError = true;
      }

      if (!hasError && accNameVal.length < 2) {
        if (bankAccountNameInput) {
          setInputError(
            bankAccountNameInput,
            bankAccountNameError,
            "Nama pemilik rekening minimal 2 karakter.",
          );
        }
        hasError = true;
      }

      if (hasError) return;

      /* Kirim ke endpoint baru */
      setSpinner(bankModalSave, bankSpinner, true);
      try {
        const data = await apiFetch("/employee/profile/update-bank", {
          account_number: accVal,
          account_name: accNameVal,
          bank_name: bankName,
          bank_branch: branchVal,
          bank_kcp: kcpVal,
        });

        if (data.ok) {
          /* Update tampilan di halaman tanpa reload */
          const valAcc = document.getElementById("val-account_number");
          const valAccName = document.getElementById("val-account_name");
          const valBank = document.getElementById("val-bank_name");
          const valBranch = document.getElementById("val-bank_branch");

          if (valAcc) {
            valAcc.innerHTML = `<span class="emp-code">${accVal}</span>
              <span class="profile-unverified-badge">Belum diverifikasi</span>`;
          }
          if (valAccName) {
            valAccName.textContent = accNameVal || "";
            if (!accNameVal)
              valAccName.innerHTML = '<span class="text-faint">—</span>';
          }
          if (valBank) {
            valBank.textContent = bankName || "";
            if (!bankName)
              valBank.innerHTML = '<span class="text-faint">—</span>';
          }
          if (valBranch) {
            valBranch.textContent = branchVal || "";
            if (!branchVal)
              valBranch.innerHTML = '<span class="text-faint">—</span>';
          }
          const valKcp = document.getElementById("val-bank_kcp");
          if (valKcp) {
            valKcp.textContent = kcpVal || "";
            if (!kcpVal) valKcp.innerHTML = '<span class="text-faint">—</span>';
          }

          /* Update data atribut tombol edit untuk next open */
          if (btnEditBank) {
            btnEditBank.dataset.account = accVal;
            btnEditBank.dataset.accountName = accNameVal;
            btnEditBank.dataset.bank = bankName;
            btnEditBank.dataset.branch = branchVal;
            btnEditBank.dataset.kcp = kcpVal;
          }

          closeBankModal();
        } else {
          /* Highlight field yang salah jika backend memberikan field info */
          const errField = data.field || "";
          if (errField === "account_number") {
            setInputError(
              bankAccountInput,
              bankAccountError,
              data.error || "Nomor rekening tidak valid.",
            );
          } else if (errField === "account_name") {
            if (bankAccountNameInput) {
              setInputError(
                bankAccountNameInput,
                bankAccountNameError,
                data.error || "Nama pemilik tidak valid.",
              );
            }
          } else if (errField === "bank_name") {
            setInputError(
              bankNameCustom || bankSelect,
              bankSelectError,
              data.error || "Nama bank tidak valid.",
            );
          } else {
            showError(
              bankGeneralError,
              data.error || "Gagal menyimpan. Coba lagi.",
            );
          }
        }
      } catch (err) {
        showError(bankGeneralError, "Terjadi kesalahan jaringan.");
      } finally {
        setSpinner(bankModalSave, bankSpinner, false);
      }
    });
  }

  /* Escape key sudah ditangani di event listener sebelumnya —
     tambahkan bank-modal ke pengecekan yang sama */
  document.addEventListener(
    "keydown",
    (e) => {
      if (e.key !== "Escape") return;
      if (bankModal && bankModal.classList.contains("is-open"))
        closeBankModal();
    },
    { capture: false },
  );
})();

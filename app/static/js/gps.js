/**
 * GPS Check-in/out Handler
 * Dipakai di: employee/dashboard.html dan manager/dashboard.html
 *
 * Alur:
 * 1. Halaman load → mulai deteksi GPS otomatis
 * 2. GPS dapat → cek jarak ke SEMUA kantor user → update UI
 * 3. User klik tombol → kirim koordinat ke server → tampilkan hasil
 *
 * Backend endpoints:
 *   POST /employee/checkin   { lat, lng, accuracy }
 *   POST /employee/checkout  { lat, lng, accuracy }
 *   POST /manager/checkin    { lat, lng, accuracy }
 *   POST /manager/checkout   { lat, lng, accuracy }
 *
 * window.OFFICES = array semua kantor user:
 *   [{ lat, lng, radius, name }, ...]
 */

(function () {
  "use strict";

  const GPS_TIMEOUT = 12000;
  const GPS_MAX_AGE = 8000;

  const btnMain = document.getElementById("btn-main");
  const statusEl = document.getElementById("gps-status");
  const statusText = statusEl?.querySelector(".gps-status-text");
  const accuracyEl = document.getElementById("gps-accuracy");
  const noteEl = document.getElementById("checkin-note");

  // Support OFFICES (array) dan fallback ke OFFICE (singular, legacy)
  const OFFICES =
    window.OFFICES && window.OFFICES.length
      ? window.OFFICES
      : window.OFFICE && window.OFFICE.lat
        ? [window.OFFICE]
        : [];

  const STATE = window.CHECKIN_STATE || "out";
  const IS_MANAGER = window.location.pathname.startsWith("/manager");
  const BASE_PATH = IS_MANAGER ? "/manager" : "/employee";

  if (STATE === "done" || !btnMain) return;

  let userLat = null,
    userLng = null,
    userAccuracy = null;
  let gpsReady = false;

  function setStatus(type, text) {
    if (!statusEl) return;
    statusEl.className = "gps-status gps-" + type;
    if (statusText) statusText.textContent = text;
  }

  function setNote(text) {
    if (noteEl) noteEl.textContent = text;
  }

  function enableButton() {
    if (btnMain) {
      btnMain.disabled = false;
      setNote(STATE === "in" ? "Tap untuk check-out" : "Tap untuk check-in");
    }
  }

  function disableButton(reason) {
    if (btnMain) {
      btnMain.disabled = true;
      setNote(reason);
    }
  }

  function haversine(lat1, lng1, lat2, lng2) {
    const R = 6371000;
    const toRad = (d) => (d * Math.PI) / 180;
    const dLat = toRad(lat2 - lat1);
    const dLng = toRad(lng2 - lng1);
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
    return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  // Cek posisi terhadap semua kantor — return kantor pertama yang dalam radius,
  // atau kantor terdekat jika semua di luar radius
  function checkAllOffices(lat, lng) {
    if (!OFFICES.length) return { inside: false, office: null, distance: null };

    let nearestOffice = null;
    let nearestDistance = null;

    for (const office of OFFICES) {
      if (!office.lat || !office.lng) continue;
      const d = haversine(lat, lng, office.lat, office.lng);

      if (nearestDistance === null || d < nearestDistance) {
        nearestDistance = d;
        nearestOffice = office;
      }

      if (d <= office.radius) {
        return { inside: true, office: office, distance: d };
      }
    }

    return { inside: false, office: nearestOffice, distance: nearestDistance };
  }

  function onPosition(pos) {
    userLat = pos.coords.latitude;
    userLng = pos.coords.longitude;
    userAccuracy = pos.coords.accuracy;

    if (accuracyEl) {
      accuracyEl.textContent = "±" + Math.round(userAccuracy) + " m";
    }

    if (!OFFICES.length) {
      setStatus("error", "Kantor belum dikonfigurasi. Hubungi manajer.");
      disableButton("Kantor tidak ditemukan");
      return;
    }

    const result = checkAllOffices(userLat, userLng);

    if (result.inside) {
      setStatus("ok", "Dalam area " + (result.office.name || "kantor"));
      gpsReady = true;
      enableButton();
    } else {
      gpsReady = false;
      const dist = result.distance;
      const distText =
        dist === null
          ? "jarak tidak diketahui"
          : dist < 1000
            ? Math.round(dist) + " m dari kantor"
            : (dist / 1000).toFixed(1) + " km dari kantor";
      setStatus("outside", "Di luar area · " + distText);
      disableButton("Anda di luar area kantor");
    }
  }

  function onError(err) {
    const msgs = {
      1: "Izin GPS ditolak. Aktifkan di pengaturan browser.",
      2: "Sinyal GPS tidak tersedia. Coba di luar ruangan.",
      3: "Waktu deteksi GPS habis. Coba lagi.",
    };
    setStatus("error", msgs[err.code] || "GPS tidak tersedia.");
    disableButton(msgs[err.code] || "GPS error");
  }

  if ("geolocation" in navigator) {
    setStatus("detecting", "Mendeteksi lokasi...");
    disableButton("Menunggu sinyal GPS...");

    navigator.geolocation.getCurrentPosition(onPosition, onError, {
      enableHighAccuracy: true,
      timeout: GPS_TIMEOUT,
      maximumAge: GPS_MAX_AGE,
    });
  } else {
    setStatus("error", "Browser tidak mendukung GPS.");
    disableButton("GPS tidak didukung");
  }

  window.doCheckin = function (action) {
    if (!gpsReady || !userLat) {
      setNote("GPS belum siap. Tunggu sebentar.");
      return;
    }

    if (btnMain) btnMain.disabled = true;
    setNote("Memproses...");

    var endpoint = BASE_PATH + "/" + action;

    fetch(endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": window.CSRF_TOKEN || "",
      },
      body: JSON.stringify({
        lat: userLat,
        lng: userLng,
        accuracy: userAccuracy,
      }),
    })
      .then(function (res) {
        return res.json();
      })
      .then(function (data) {
        if (data.status === "ok") {
          setStatus("ok", data.message || "Berhasil");
          setNote("Memperbarui halaman...");
          setTimeout(function () {
            location.reload();
          }, 1100);
        } else if (data.status === "outside") {
          setStatus("outside", data.message || "Di luar area kantor");
          setNote(data.message || "Di luar area kantor");
          if (btnMain && gpsReady) btnMain.disabled = false;
        } else {
          setNote(data.message || "Gagal. Coba lagi.");
          if (btnMain && gpsReady) btnMain.disabled = false;
        }
      })
      .catch(function () {
        setNote("Koneksi bermasalah. Periksa internet Anda.");
        if (btnMain && gpsReady) btnMain.disabled = false;
      });
  };
})();

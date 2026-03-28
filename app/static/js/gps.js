/**
 * GPS Check-in/out Handler
 * Dipakai di: employee/dashboard.html dan manager/dashboard.html
 *
 * I18N keys yang dibutuhkan (definisikan di template sebelum script ini):
 *   gpsOfficeNotConfigured, gpsOfficeNotFound, gpsTapCheckOut, gpsTapCheckIn,
 *   gpsWaiting, gpsDetecting, gpsInsideArea, gpsOutsideArea, gpsDistanceUnknown,
 *   gpsMetersFromOffice, gpsKmFromOffice, gpsPermissionDenied, gpsSignalUnavailable,
 *   gpsTimedOut, gpsError, gpsOutsideOffice, gpsBrowserNoSupport, gpsNotSupported,
 *   gpsNotReady, gpsProcessing, gpsUpdatingPage, gpsConnectionError
 */

(function () {
  "use strict";

  const I18N = window.I18N || {};

  const GPS_TIMEOUT = 12000;
  const GPS_MAX_AGE = 8000;

  const btnMain = document.getElementById("btn-main");
  const statusEl = document.getElementById("gps-status");
  const statusText = statusEl?.querySelector(".gps-status-text");
  const accuracyEl = document.getElementById("gps-accuracy");
  const noteEl = document.getElementById("checkin-note");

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
      setNote(STATE === "in" ? I18N.gpsTapCheckOut : I18N.gpsTapCheckIn);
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
      setStatus("error", I18N.gpsOfficeNotConfigured);
      disableButton(I18N.gpsOfficeNotFound);
      return;
    }

    const result = checkAllOffices(userLat, userLng);

    if (result.inside) {
      setStatus("ok", I18N.gpsInsideArea + " " + (result.office.name || ""));
      gpsReady = true;
      enableButton();
    } else {
      gpsReady = false;
      const dist = result.distance;
      const distText =
        dist === null
          ? I18N.gpsDistanceUnknown
          : dist < 1000
            ? Math.round(dist) + " " + I18N.gpsMetersFromOffice
            : (dist / 1000).toFixed(1) + " " + I18N.gpsKmFromOffice;
      setStatus("outside", I18N.gpsOutsideArea + " · " + distText);
      disableButton(I18N.gpsOutsideOffice);
    }
  }

  function onError(err) {
    const msgs = {
      1: I18N.gpsPermissionDenied,
      2: I18N.gpsSignalUnavailable,
      3: I18N.gpsTimedOut,
    };
    const msg = msgs[err.code] || I18N.gpsError;
    setStatus("error", msg);
    disableButton(msg);
  }

  if ("geolocation" in navigator) {
    setStatus("detecting", I18N.gpsDetecting);
    disableButton(I18N.gpsWaiting);

    navigator.geolocation.getCurrentPosition(onPosition, onError, {
      enableHighAccuracy: true,
      timeout: GPS_TIMEOUT,
      maximumAge: GPS_MAX_AGE,
    });
  } else {
    setStatus("error", I18N.gpsBrowserNoSupport);
    disableButton(I18N.gpsNotSupported);
  }

  window.doCheckin = function (action) {
    if (!gpsReady || !userLat) {
      setNote(I18N.gpsNotReady);
      return;
    }

    if (btnMain) btnMain.disabled = true;
    setNote(I18N.gpsProcessing);

    fetch(BASE_PATH + "/" + action, {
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
      .then((res) => res.json())
      .then((data) => {
        if (data.status === "ok") {
          setStatus("ok", data.message || "OK");
          setNote(I18N.gpsUpdatingPage);
          setTimeout(() => location.reload(), 1100);
        } else if (data.status === "outside") {
          setStatus("outside", data.message || I18N.gpsOutsideOffice);
          setNote(data.message || I18N.gpsOutsideOffice);
          if (btnMain && gpsReady) btnMain.disabled = false;
        } else {
          setNote(data.message || I18N.gpsError);
          if (btnMain && gpsReady) btnMain.disabled = false;
        }
      })
      .catch(() => {
        setNote(I18N.gpsConnectionError);
        if (btnMain && gpsReady) btnMain.disabled = false;
      });
  };
})();

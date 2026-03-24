/**
 * GPS Check-in/out Handler
 * Dipakai di: employee/dashboard.html
 *
 * Alur:
 * 1. Halaman load → mulai deteksi GPS otomatis
 * 2. GPS dapat → cek jarak ke kantor → update UI
 * 3. User klik tombol → kirim koordinat ke server → tampilkan hasil
 */

(function () {
    'use strict';

    const GPS_TIMEOUT    = 12000;   // 12 detik maksimal tunggu GPS
    const GPS_MAX_AGE    = 8000;    // cache GPS maksimal 8 detik
    const FLAG_ACCURACY  = 500;     // > 500m akan di-flag server

    const btnMain    = document.getElementById('btn-main');
    const statusEl   = document.getElementById('gps-status');
    const statusText = statusEl?.querySelector('.gps-status-text');
    const statusDot  = statusEl?.querySelector('.gps-status-dot');
    const accuracyEl = document.getElementById('gps-accuracy');
    const noteEl     = document.getElementById('checkin-note');

    const OFFICE = window.OFFICE || {};
    const STATE  = window.CHECKIN_STATE || 'out';  // 'out' | 'in' | 'done'

    // Jika sudah selesai hari ini, tidak perlu deteksi GPS
    if (STATE === 'done' || !btnMain) return;

    // ── GPS state ─────────────────────────────────────────────
    let userLat = null, userLng = null, userAccuracy = null;
    let gpsReady = false;

    function setStatus(type, text) {
        if (!statusEl) return;
        statusEl.className = 'gps-status gps-' + type;
        if (statusText) statusText.textContent = text;
    }

    function setNote(text) {
        if (noteEl) noteEl.textContent = text;
    }

    function enableButton() {
        if (btnMain) {
            btnMain.disabled = false;
            setNote(STATE === 'in' ? 'Tap untuk check-out' : 'Tap untuk check-in');
        }
    }

    function disableButton(reason) {
        if (btnMain) {
            btnMain.disabled = true;
            setNote(reason);
        }
    }

    // ── Haversine (duplikat di client untuk UX realtime) ──────
    function haversine(lat1, lng1, lat2, lng2) {
        const R = 6371000;
        const toRad = d => d * Math.PI / 180;
        const dLat = toRad(lat2 - lat1);
        const dLng = toRad(lng2 - lng1);
        const a = Math.sin(dLat/2)**2
                + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng/2)**2;
        return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1-a));
    }

    // ── Handle GPS position ───────────────────────────────────
    function onPosition(pos) {
        userLat      = pos.coords.latitude;
        userLng      = pos.coords.longitude;
        userAccuracy = pos.coords.accuracy;

        if (accuracyEl) {
            accuracyEl.textContent = '±' + Math.round(userAccuracy) + ' m';
        }

        if (!OFFICE.lat || !OFFICE.lng) {
            setStatus('error', 'Kantor belum dikonfigurasi. Hubungi manajer.');
            disableButton('Kantor tidak ditemukan');
            return;
        }

        const dist = haversine(userLat, userLng, OFFICE.lat, OFFICE.lng);

        if (dist <= OFFICE.radius) {
            setStatus('ok', 'Dalam area ' + (OFFICE.name || 'kantor'));
            gpsReady = true;
            enableButton();
        } else {
            const distText = dist < 1000
                ? Math.round(dist) + ' m dari kantor'
                : (dist / 1000).toFixed(1) + ' km dari kantor';
            setStatus('outside', 'Di luar area · ' + distText);
            disableButton('Anda di luar area kantor');
            gpsReady = false;
        }
    }

    function onError(err) {
        const msgs = {
            1: 'Izin GPS ditolak. Aktifkan di pengaturan browser.',
            2: 'Sinyal GPS tidak tersedia. Coba di luar ruangan.',
            3: 'Waktu deteksi GPS habis. Coba lagi.',
        };
        setStatus('error', msgs[err.code] || 'GPS tidak tersedia.');
        disableButton(msgs[err.code] || 'GPS error');
    }

    // ── Start GPS watch ───────────────────────────────────────
    if ('geolocation' in navigator) {
        setStatus('detecting', 'Mendeteksi lokasi...');
        disableButton('Menunggu sinyal GPS...');

        // watchPosition: update terus selama halaman terbuka
        navigator.geolocation.watchPosition(onPosition, onError, {
            enableHighAccuracy: true,
            timeout:    GPS_TIMEOUT,
            maximumAge: GPS_MAX_AGE,
        });
    } else {
        setStatus('error', 'Browser tidak mendukung GPS.');
        disableButton('GPS tidak didukung');
    }

    // ── Submit check-in/out ───────────────────────────────────
    window.doCheckin = function (action) {
        if (!gpsReady || !userLat) {
            setNote('GPS belum siap. Tunggu sebentar.');
            return;
        }

        if (btnMain) btnMain.disabled = true;
        setNote('Memproses...');

        fetch('/employee/checkin', {
            method:  'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken':  window.CSRF_TOKEN || '',
            },
            body: JSON.stringify({
                action:    action,
                latitude:  userLat,
                longitude: userLng,
                accuracy:  userAccuracy,
            }),
        })
        .then(function (res) { return res.json(); })
        .then(function (data) {
            if (data.status === 'ok') {
                setStatus('ok', data.message || 'Berhasil');
                setNote('Memperbarui halaman...');
                // Reload setelah 1 detik supaya user sempat baca pesan
                setTimeout(function () { location.reload(); }, 1100);
            } else {
                setNote(data.message || 'Gagal. Coba lagi.');
                if (btnMain && gpsReady) btnMain.disabled = false;
            }
        })
        .catch(function () {
            setNote('Koneksi bermasalah. Periksa internet Anda.');
            if (btnMain && gpsReady) btnMain.disabled = false;
        });
    };

}());

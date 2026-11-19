(function () {
  function getWsUrl() {
    return (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/ftd-bonus/";
  }

  function rowHtml(columns, row) {
    return "<tr>" + columns.map(function (col) {
      return "<td>" + (row[col.key] == null ? "-" : row[col.key]) + "</td>";
    }).join("") + "</tr>";
  }

  function tableHtml(columns, rows) {
    return [
      '<table class="ftd-table">',
      '<thead><tr>' + columns.map(function (c) { return "<th>" + c.label + "</th>"; }).join("") + '</tr></thead>',
      '<tbody>' + (rows.length ? rows.map(function (row) { return rowHtml(columns, row); }).join("") : '<tr><td colspan="' + columns.length + '" class="ftd-empty">No records</td></tr>') + '</tbody>',
      "</table>",
    ].join("");
  }

  function renderSection(targetId, rows, columns) {
    var el = document.getElementById(targetId);
    if (!el) return;
    el.innerHTML = tableHtml(columns, rows);
  }

  var DAILY_COLUMNS = [
    { key: "agent_name", label: "Agent Name" },
    { key: "total_ftd", label: "Total FTD" },
    { key: "average_ftd_amount", label: "Avg. FTD Amount" },
    { key: "incentive", label: "Incentive" },
  ];
  var WEEKLY_COLUMNS = [
    { key: "agent_name", label: "Agent Name" },
    { key: "incentive", label: "Incentive" },
  ];
  var MONTHLY_COLUMNS = [
    { key: "agent_name", label: "Agent Name" },
    { key: "incentive", label: "Incentive" },
  ];

  function renderPayload(payload) {
    if (!payload) return;
    renderSection("ftd-daily-table", payload.daily || [], DAILY_COLUMNS);
    renderSection("ftd-weekly-table", payload.weekly || [], WEEKLY_COLUMNS);
    renderSection("ftd-monthly-table", payload.monthly || [], MONTHLY_COLUMNS);
  }

  function load() {
    return fetch("/admin/ftd-bonus/api/leaderboard/")
      .then(function (r) { return r.json(); })
      .then(function (payload) {
        if (payload && payload.ok) renderPayload(payload);
      });
  }

  var soundEnabled = true;
  var audioCtx = null;

  function initAudioContext() {
    if (audioCtx) return;
    try {
      var AudioContext = window.AudioContext || window.webkitAudioContext;
      if (AudioContext) {
        audioCtx = new AudioContext();
      }
    } catch (e) {
      console.warn("AudioContext initialization failed", e);
    }
  }

  function playChimeSound() {
    if (!soundEnabled) return;
    initAudioContext();
    if (!audioCtx) return;

    try {
      if (audioCtx.state === "suspended") {
        audioCtx.resume();
      }
      
      var now = audioCtx.currentTime;
      
      // Dual tone chime: C5 followed by G5
      // Tone 1 (C5, 523.25Hz)
      var osc1 = audioCtx.createOscillator();
      var gain1 = audioCtx.createGain();
      osc1.type = "sine";
      osc1.frequency.setValueAtTime(523.25, now);
      gain1.gain.setValueAtTime(0.12, now);
      gain1.gain.exponentialRampToValueAtTime(0.001, now + 0.35);
      osc1.connect(gain1);
      gain1.connect(audioCtx.destination);
      osc1.start(now);
      osc1.stop(now + 0.35);
      
      // Tone 2 (G5, 783.99Hz, starting 120ms later)
      var osc2 = audioCtx.createOscillator();
      var gain2 = audioCtx.createGain();
      osc2.type = "sine";
      osc2.frequency.setValueAtTime(783.99, now + 0.12);
      gain2.gain.setValueAtTime(0.12, now + 0.12);
      gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.55);
      osc2.connect(gain2);
      gain2.connect(audioCtx.destination);
      osc2.start(now + 0.12);
      osc2.stop(now + 0.55);
    } catch (e) {
      console.warn("Chime playback failed", e);
    }
  }

  function updateSoundButton() {
    var btn = document.getElementById("ftd-leaderboard-sound");
    if (!btn) return;
    var iconSpan = btn.querySelector(".sound-icon");
    var textSpan = btn.querySelector(".sound-text");
    if (soundEnabled) {
      if (iconSpan) iconSpan.textContent = "🔊";
      if (textSpan) textSpan.textContent = "Sound: On";
      btn.classList.remove("ftd-btn-secondary");
    } else {
      if (iconSpan) iconSpan.textContent = "🔇";
      if (textSpan) textSpan.textContent = "Sound: Off";
      btn.classList.add("ftd-btn-secondary");
    }
  }

  function toggleSound() {
    soundEnabled = !soundEnabled;
    try {
      localStorage.setItem("ftd_leaderboard_sound_enabled", soundEnabled ? "true" : "false");
    } catch (e) {}
    updateSoundButton();
    initAudioContext();
    if (audioCtx && audioCtx.state === "suspended") {
      audioCtx.resume();
    }
    if (soundEnabled) {
      playChimeSound();
    }
  }

  function handleWsMessage(payload) {
    if (payload && payload.type === "leaderboard_update") {
      renderPayload(payload);
    } else {
      if (payload && payload.type === "refresh" && payload.reason === "ftd_saved") {
        playChimeSound();
      }
      load();
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    try {
      var saved = localStorage.getItem("ftd_leaderboard_sound_enabled");
      if (saved !== null) {
        soundEnabled = saved === "true";
      }
    } catch (e) {}

    var soundBtn = document.getElementById("ftd-leaderboard-sound");
    if (soundBtn) {
      updateSoundButton();
      soundBtn.addEventListener("click", toggleSound);
    }

    var fullscreen = document.getElementById("ftd-leaderboard-fullscreen");
    if (fullscreen && document.documentElement.requestFullscreen) {
      fullscreen.addEventListener("click", function () {
        initAudioContext();
        if (audioCtx && audioCtx.state === "suspended") {
          audioCtx.resume();
        }
        document.documentElement.requestFullscreen().catch(function () {});
      });
    }

    document.addEventListener("click", function () {
      initAudioContext();
      if (audioCtx && audioCtx.state === "suspended") {
        audioCtx.resume();
      }
    }, { once: true });

    load();
    var ws = new WebSocket(getWsUrl());
    ws.onmessage = function (ev) {
      try {
        handleWsMessage(JSON.parse(ev.data));
      } catch (e) {
        load();
      }
    };
  });
})();

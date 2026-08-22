/* ESXi Manager front-end: a small canvas line chart plus page helpers.
   Deliberately dependency-free so the console works on an isolated network. */
(function () {
  "use strict";

  var PALETTE = ["#4f9cf9", "#3ecf8e", "#f2b544", "#a67cf0", "#f2685f", "#5ad2e0"];

  function css(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (v || "").trim() || fallback;
  }

  /* ------------------------------------------------------------ LineChart */

  function LineChart(canvas, options) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.opts = options || {};
    this.series = [];
    this.labels = [];
    this._resize = this.resize.bind(this);
    window.addEventListener("resize", this._resize);
    this.resize();
  }

  LineChart.prototype.resize = function () {
    var ratio = window.devicePixelRatio || 1;
    var rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    this.canvas.width = Math.floor(rect.width * ratio);
    this.canvas.height = Math.floor(rect.height * ratio);
    this.ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    this.w = rect.width;
    this.h = rect.height;
    this.draw();
  };

  LineChart.prototype.setData = function (labels, series) {
    this.labels = labels || [];
    this.series = series || [];
    this.draw();
  };

  LineChart.prototype.draw = function () {
    var ctx = this.ctx;
    if (!ctx || !this.w) return;

    var padL = 56, padR = 12, padT = 12, padB = 24;
    var W = this.w, H = this.h;
    var plotW = W - padL - padR, plotH = H - padT - padB;

    ctx.clearRect(0, 0, W, H);
    if (plotW <= 0 || plotH <= 0) return;

    var grid = css("--border", "#262d38");
    var faint = css("--text-faint", "#6b7684");

    // Scale to the largest value across every visible series.
    var max = 0;
    this.series.forEach(function (s) {
      (s.values || []).forEach(function (v) { if (v > max) max = v; });
    });
    if (max <= 0) max = 1;
    max = niceCeil(max);

    // Horizontal grid + y labels
    ctx.strokeStyle = grid;
    ctx.fillStyle = faint;
    ctx.lineWidth = 1;
    ctx.font = "11px " + css("--mono", "monospace");
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";

    var steps = 4;
    for (var i = 0; i <= steps; i++) {
      var y = padT + (plotH * i) / steps;
      ctx.beginPath();
      ctx.moveTo(padL, Math.round(y) + 0.5);
      ctx.lineTo(padL + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      var value = max * (1 - i / steps);
      ctx.fillText(this.fmt(value), padL - 8, y);
    }

    var count = 0;
    this.series.forEach(function (s) { count = Math.max(count, (s.values || []).length); });
    if (count < 1) {
      ctx.fillStyle = faint;
      ctx.textAlign = "center";
      ctx.fillText("No samples yet", padL + plotW / 2, padT + plotH / 2);
      return;
    }

    var stepX = count > 1 ? plotW / (count - 1) : 0;

    // X labels: first, middle, last
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    var self = this;
    [0, Math.floor((count - 1) / 2), count - 1].forEach(function (idx) {
      var label = self.labels[idx];
      if (!label) return;
      ctx.fillStyle = faint;
      ctx.fillText(shortTime(label), padL + idx * stepX, padT + plotH + 6);
    });

    // Series
    this.series.forEach(function (s, si) {
      var values = s.values || [];
      if (!values.length) return;
      var color = s.color || PALETTE[si % PALETTE.length];

      var points = values.map(function (v, i) {
        return [padL + i * stepX, padT + plotH - (Math.max(0, v) / max) * plotH];
      });

      // Soft fill under the line
      var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, hexA(color, 0.22));
      grad.addColorStop(1, hexA(color, 0.0));
      ctx.beginPath();
      ctx.moveTo(points[0][0], padT + plotH);
      points.forEach(function (p) { ctx.lineTo(p[0], p[1]); });
      ctx.lineTo(points[points.length - 1][0], padT + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      ctx.beginPath();
      points.forEach(function (p, i) { i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1]); });
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.lineJoin = "round";
      ctx.stroke();

      // Highlight the newest sample
      var last = points[points.length - 1];
      ctx.beginPath();
      ctx.arc(last[0], last[1], 3, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    });
  };

  LineChart.prototype.fmt = function (v) {
    if (this.opts.format) return this.opts.format(v);
    return formatNumber(v);
  };

  function niceCeil(value) {
    var exp = Math.floor(Math.log10(value));
    var base = Math.pow(10, exp);
    var n = value / base;
    var step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
    return step * base;
  }

  function formatNumber(v) {
    if (v >= 1e9) return (v / 1e9).toFixed(1) + "G";
    if (v >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "k";
    if (v >= 10) return Math.round(v).toString();
    return (Math.round(v * 10) / 10).toString();
  }

  /* KBps (what ESXi reports) -> the bit-rate units admins read in. */
  function formatRate(kbps) {
    var mbit = (kbps * 8) / 1000;
    if (mbit >= 1000) return (mbit / 1000).toFixed(2) + " Gb/s";
    if (mbit >= 1) return mbit.toFixed(2) + " Mb/s";
    return Math.round(kbps * 8) + " kb/s";
  }

  function hexA(hex, alpha) {
    var h = hex.replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
  }

  function shortTime(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0") +
           ":" + String(d.getSeconds()).padStart(2, "0");
  }

  /* --------------------------------------------------------- live polling */

  function poll(url, intervalMs, onData) {
    var stopped = false;
    var timer = null;

    function tick() {
      if (stopped) return;
      fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" }, credentials: "same-origin" })
        .then(function (r) {
          if (r.status === 401) { window.location.href = "/login"; return null; }
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        })
        .then(function (data) { if (data) onData(data); })
        .catch(function (err) { console.warn("poll failed:", url, err); })
        .finally(function () {
          if (!stopped) timer = setTimeout(tick, intervalMs);
        });
    }

    tick();
    // Pause polling while the tab is hidden so we do not hammer the host.
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        stopped = true;
        clearTimeout(timer);
      } else if (stopped) {
        stopped = false;
        tick();
      }
    });
    return { stop: function () { stopped = true; clearTimeout(timer); } };
  }

  /* ------------------------------------------------------------- helpers */

  function initTabs() {
    document.querySelectorAll("[data-tabs]").forEach(function (group) {
      var buttons = group.querySelectorAll("[data-tab]");
      buttons.forEach(function (btn) {
        btn.addEventListener("click", function () {
          var target = btn.getAttribute("data-tab");
          buttons.forEach(function (b) { b.classList.toggle("active", b === btn); });
          document.querySelectorAll("[data-panel]").forEach(function (panel) {
            if (panel.closest("[data-tabs-scope]") !== group.closest("[data-tabs-scope]")) return;
            panel.classList.toggle("active", panel.getAttribute("data-panel") === target);
          });
        });
      });
    });
  }

  function initModals() {
    document.querySelectorAll("[data-modal-open]").forEach(function (trigger) {
      trigger.addEventListener("click", function (e) {
        e.preventDefault();
        var modal = document.getElementById(trigger.getAttribute("data-modal-open"));
        if (!modal) return;
        modal.classList.add("open");
        // Let a trigger prefill fields, e.g. data-fill='{"name":"VM Network"}'
        var fill = trigger.getAttribute("data-fill");
        if (fill) {
          try {
            var values = JSON.parse(fill);
            Object.keys(values).forEach(function (key) {
              var field = modal.querySelector("[name='" + key + "']");
              if (!field) return;
              if (field.type === "checkbox") field.checked = !!values[key];
              else field.value = values[key];
            });
          } catch (err) { console.warn("bad data-fill", err); }
        }
      });
    });

    document.querySelectorAll("[data-modal-close]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        var modal = btn.closest(".modal-backdrop");
        if (modal) modal.classList.remove("open");
      });
    });

    document.querySelectorAll(".modal-backdrop").forEach(function (backdrop) {
      backdrop.addEventListener("click", function (e) {
        if (e.target === backdrop) backdrop.classList.remove("open");
      });
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-backdrop.open").forEach(function (m) {
          m.classList.remove("open");
        });
      }
    });
  }

  function initFilters() {
    document.querySelectorAll("[data-filter]").forEach(function (input) {
      input.addEventListener("input", function () {
        var needle = input.value.trim().toLowerCase();
        var table = document.querySelector(input.getAttribute("data-filter"));
        if (!table) return;
        table.querySelectorAll("tbody tr").forEach(function (row) {
          row.style.display = !needle || row.textContent.toLowerCase().indexOf(needle) !== -1
            ? "" : "none";
        });
      });
    });
  }

  function initConfirms() {
    document.querySelectorAll("form[data-confirm]").forEach(function (form) {
      form.addEventListener("submit", function (e) {
        if (!window.confirm(form.getAttribute("data-confirm"))) e.preventDefault();
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTabs();
    initModals();
    initFilters();
    initConfirms();
  });

  window.ESXi = {
    LineChart: LineChart,
    poll: poll,
    formatRate: formatRate,
    formatNumber: formatNumber,
    PALETTE: PALETTE
  };
})();

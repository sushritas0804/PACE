/* PACE dashboard - dependency free SVG charts.
   No CDN, no build step: the dashboard has to work on a laptop that is
   offline during the review. */

const Charts = (function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const PALETTE = ["#38bdf8", "#34d399", "#f59e0b", "#a78bfa", "#f87171", "#22d3ee"];

  function el(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        if (attrs[key] !== null && attrs[key] !== undefined) {
          node.setAttribute(key, String(attrs[key]));
        }
      });
    }
    if (parent) { parent.appendChild(node); }
    return node;
  }

  function clear(container) {
    while (container.firstChild) { container.removeChild(container.firstChild); }
  }

  function niceMax(value) {
    if (!isFinite(value) || value <= 0) { return 1; }
    const exponent = Math.floor(Math.log10(value));
    const base = Math.pow(10, exponent);
    const fraction = value / base;
    let step = 10;
    if (fraction <= 1) { step = 1; }
    else if (fraction <= 2) { step = 2; }
    else if (fraction <= 2.5) { step = 2.5; }
    else if (fraction <= 5) { step = 5; }
    return step * base;
  }

  function colorFor(index) { return PALETTE[index % PALETTE.length]; }

  function timeLabel(timestamp) {
    const date = new Date(timestamp * 1000);
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function legend(container, series) {
    const box = document.createElement("div");
    box.className = "legend";
    series.forEach(function (item) {
      const span = document.createElement("span");
      const swatch = document.createElement("i");
      swatch.style.background = item.color;
      span.appendChild(swatch);
      span.appendChild(document.createTextNode(item.name));
      box.appendChild(span);
    });
    container.appendChild(box);
  }

  /* ------------------------------------------------------------- line --- */
  function line(container, options) {
    clear(container);
    const opts = options || {};
    const series = (opts.series || []).filter(function (item) {
      return item.points && item.points.length;
    });
    if (!series.length) {
      const empty = document.createElement("p");
      empty.className = "section-lead";
      empty.textContent = opts.emptyText || "No data for this window yet.";
      container.appendChild(empty);
      return;
    }

    const width = Math.max(container.clientWidth || 640, 320);
    const height = opts.height || 250;
    const margin = { top: 12, right: 16, bottom: 26, left: 56 };
    const innerW = width - margin.left - margin.right;
    const innerH = height - margin.top - margin.bottom;

    let minTs = Infinity, maxTs = -Infinity, maxValue = 0;
    series.forEach(function (item) {
      item.points.forEach(function (point) {
        minTs = Math.min(minTs, point[0]);
        maxTs = Math.max(maxTs, point[0]);
        maxValue = Math.max(maxValue, point[1]);
      });
    });
    if (!isFinite(minTs)) { return; }
    if (maxTs === minTs) { maxTs = minTs + 1; }

    const yMax = opts.yMax !== undefined && opts.yMax !== null ? opts.yMax : niceMax(maxValue * 1.12);
    const yMin = opts.yMin !== undefined && opts.yMin !== null ? opts.yMin : 0;
    const format = opts.yFormat || function (v) { return String(Math.round(v * 100) / 100); };

    function xScale(ts) { return margin.left + ((ts - minTs) / (maxTs - minTs)) * innerW; }
    function yScale(value) { return margin.top + innerH - ((value - yMin) / (yMax - yMin || 1)) * innerH; }

    const svg = el("svg", { viewBox: `0 0 ${width} ${height}`, height: height, role: "img" }, container);

    // horizontal grid + y labels
    const ticks = 4;
    for (let index = 0; index <= ticks; index += 1) {
      const value = yMin + ((yMax - yMin) * index) / ticks;
      const y = yScale(value);
      el("line", {
        x1: margin.left, x2: width - margin.right, y1: y, y2: y,
        stroke: "#1e2c45", "stroke-width": 1
      }, svg);
      const label = el("text", {
        x: margin.left - 9, y: y + 4, "text-anchor": "end",
        fill: "#64748b", "font-size": 11
      }, svg);
      label.textContent = format(value);
    }

    // x labels
    const xTicks = Math.max(2, Math.min(6, Math.floor(innerW / 120)));
    for (let index = 0; index <= xTicks; index += 1) {
      const ts = minTs + ((maxTs - minTs) * index) / xTicks;
      const x = xScale(ts);
      const label = el("text", {
        x: x, y: height - 8, "text-anchor": index === 0 ? "start" : (index === xTicks ? "end" : "middle"),
        fill: "#64748b", "font-size": 11
      }, svg);
      label.textContent = timeLabel(ts);
    }

    // threshold line
    if (opts.threshold && opts.threshold.value !== null && opts.threshold.value !== undefined) {
      const y = yScale(opts.threshold.value);
      el("line", {
        x1: margin.left, x2: width - margin.right, y1: y, y2: y,
        stroke: opts.threshold.color || "#f87171", "stroke-width": 1.5,
        "stroke-dasharray": "6 5", opacity: 0.9
      }, svg);
      const note = el("text", {
        x: width - margin.right - 2, y: y - 6, "text-anchor": "end",
        fill: opts.threshold.color || "#f87171", "font-size": 11
      }, svg);
      note.textContent = opts.threshold.label || ("SLO " + format(opts.threshold.value));
    }

    // series
    series.forEach(function (item, index) {
      const color = item.color || colorFor(index);
      const path = item.points.map(function (point, position) {
        const command = position === 0 ? "M" : "L";
        return `${command}${xScale(point[0]).toFixed(2)},${yScale(point[1]).toFixed(2)}`;
      }).join(" ");

      if (opts.area) {
        const base = yScale(Math.max(yMin, 0));
        const areaPath = `${path} L${xScale(item.points[item.points.length - 1][0]).toFixed(2)},${base} L${xScale(item.points[0][0]).toFixed(2)},${base} Z`;
        el("path", { d: areaPath, fill: color, opacity: 0.13 }, svg);
      }
      el("path", {
        d: path, fill: "none", stroke: color, "stroke-width": 2,
        "stroke-linejoin": "round", "stroke-linecap": "round"
      }, svg);
    });

    // hover
    const crosshair = el("line", {
      y1: margin.top, y2: margin.top + innerH, stroke: "#475569",
      "stroke-width": 1, "stroke-dasharray": "3 3", opacity: 0
    }, svg);
    const markers = series.map(function (item, index) {
      return el("circle", { r: 3.5, fill: item.color || colorFor(index), opacity: 0 }, svg);
    });

    const tooltip = document.createElement("div");
    tooltip.className = "tooltip";
    tooltip.style.display = "none";
    container.appendChild(tooltip);

    const overlay = el("rect", {
      x: margin.left, y: margin.top, width: innerW, height: innerH,
      fill: "transparent", style: "cursor:crosshair"
    }, svg);

    overlay.addEventListener("mousemove", function (event) {
      const box = svg.getBoundingClientRect();
      const scale = width / box.width;
      const localX = (event.clientX - box.left) * scale;
      const ratio = (localX - margin.left) / (innerW || 1);
      const ts = minTs + ratio * (maxTs - minTs);

      const rows = [];
      series.forEach(function (item, index) {
        let best = null;
        item.points.forEach(function (point) {
          if (!best || Math.abs(point[0] - ts) < Math.abs(best[0] - ts)) { best = point; }
        });
        if (best) {
          markers[index].setAttribute("cx", xScale(best[0]));
          markers[index].setAttribute("cy", yScale(best[1]));
          markers[index].setAttribute("opacity", 1);
          rows.push({ name: item.name, color: item.color || colorFor(index), value: best[1], ts: best[0] });
        }
      });
      if (!rows.length) { return; }

      crosshair.setAttribute("x1", xScale(rows[0].ts));
      crosshair.setAttribute("x2", xScale(rows[0].ts));
      crosshair.setAttribute("opacity", 0.6);

      tooltip.innerHTML = "";
      const head = document.createElement("div");
      head.innerHTML = `<b>${timeLabel(rows[0].ts)}</b>`;
      tooltip.appendChild(head);
      rows.forEach(function (row) {
        const line = document.createElement("div");
        line.className = "row";
        const name = document.createElement("span");
        const swatch = document.createElement("i");
        swatch.style.background = row.color;
        name.appendChild(swatch);
        name.appendChild(document.createTextNode(" " + row.name));
        const value = document.createElement("b");
        value.textContent = format(row.value);
        line.appendChild(name);
        line.appendChild(value);
        tooltip.appendChild(line);
      });

      tooltip.style.display = "block";
      const left = (event.clientX - box.left) + 14;
      const top = (event.clientY - box.top) - 10;
      tooltip.style.left = Math.min(left, box.width - 160) + "px";
      tooltip.style.top = Math.max(0, top) + "px";
    });

    overlay.addEventListener("mouseleave", function () {
      crosshair.setAttribute("opacity", 0);
      markers.forEach(function (marker) { marker.setAttribute("opacity", 0); });
      tooltip.style.display = "none";
    });

    if (opts.legend !== false) { legend(container, series); }
  }

  /* ------------------------------------------------------------- bars --- */
  function bars(container, options) {
    clear(container);
    const opts = options || {};
    const items = opts.items || [];
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "section-lead";
      empty.textContent = opts.emptyText || "No data for this window yet.";
      container.appendChild(empty);
      return;
    }

    const width = Math.max(container.clientWidth || 640, 320);
    const height = opts.height || 240;
    const margin = { top: 20, right: 12, bottom: 40, left: 56 };
    const innerW = width - margin.left - margin.right;
    const innerH = height - margin.top - margin.bottom;
    const format = opts.format || function (v) { return String(Math.round(v * 100) / 100); };
    const maxValue = niceMax(Math.max.apply(null, items.map(function (item) { return item.value || 0; })) * 1.12);

    const svg = el("svg", { viewBox: `0 0 ${width} ${height}`, height: height, role: "img" }, container);

    for (let index = 0; index <= 4; index += 1) {
      const value = (maxValue * index) / 4;
      const y = margin.top + innerH - (value / maxValue) * innerH;
      el("line", { x1: margin.left, x2: width - margin.right, y1: y, y2: y, stroke: "#1e2c45" }, svg);
      const label = el("text", { x: margin.left - 9, y: y + 4, "text-anchor": "end", fill: "#64748b", "font-size": 11 }, svg);
      label.textContent = format(value);
    }

    const slot = innerW / items.length;
    const barWidth = Math.min(slot * 0.52, 74);
    items.forEach(function (item, index) {
      const value = item.value || 0;
      const barHeight = maxValue ? (value / maxValue) * innerH : 0;
      const x = margin.left + slot * index + (slot - barWidth) / 2;
      const y = margin.top + innerH - barHeight;
      const color = item.color || colorFor(index);
      el("rect", { x: x, y: y, width: barWidth, height: Math.max(barHeight, 1), rx: 6, fill: color, opacity: 0.9 }, svg);

      const valueLabel = el("text", {
        x: x + barWidth / 2, y: y - 7, "text-anchor": "middle", fill: "#e8eefb", "font-size": 12, "font-weight": 600
      }, svg);
      valueLabel.textContent = format(value);

      const nameLabel = el("text", {
        x: x + barWidth / 2, y: margin.top + innerH + 18, "text-anchor": "middle", fill: "#8a9bb8", "font-size": 11
      }, svg);
      nameLabel.textContent = item.label;

      const subLabel = el("text", {
        x: x + barWidth / 2, y: margin.top + innerH + 32, "text-anchor": "middle", fill: "#64748b", "font-size": 10
      }, svg);
      subLabel.textContent = item.sub || "";
    });
  }

  /* ------------------------------------------------------------ gauge --- */
  function gauge(container, options) {
    clear(container);
    const opts = options || {};
    const value = opts.value;
    const max = opts.max || 100;
    const size = opts.size || 150;
    const radius = size / 2 - 12;
    const stroke = 13;
    const circumference = Math.PI * radius; // half circle
    const ratio = value === null || value === undefined ? 0 : Math.max(0, Math.min(1, value / max));
    const color = opts.color || (ratio > 0.85 ? "#f87171" : (ratio > 0.6 ? "#f59e0b" : "#34d399"));

    const svg = el("svg", { viewBox: `0 0 ${size} ${size * 0.62}`, height: size * 0.62 }, container);
    const cx = size / 2;
    const cy = size / 2 - 4;

    el("path", {
      d: `M ${cx - radius} ${cy} A ${radius} ${radius} 0 0 1 ${cx + radius} ${cy}`,
      fill: "none", stroke: "#1e2c45", "stroke-width": stroke, "stroke-linecap": "round"
    }, svg);
    if (value !== null && value !== undefined) {
      el("path", {
        d: `M ${cx - radius} ${cy} A ${radius} ${radius} 0 0 1 ${cx + radius} ${cy}`,
        fill: "none", stroke: color, "stroke-width": stroke, "stroke-linecap": "round",
        "stroke-dasharray": `${(ratio * circumference).toFixed(2)} ${circumference.toFixed(2)}`
      }, svg);
    }
    const text = el("text", {
      x: cx, y: cy - 4, "text-anchor": "middle", fill: "#e8eefb", "font-size": 24, "font-weight": 650
    }, svg);
    text.textContent = (value === null || value === undefined) ? "--" : (opts.format ? opts.format(value) : Math.round(value) + "%");
    const sub = el("text", { x: cx, y: cy + 14, "text-anchor": "middle", fill: "#64748b", "font-size": 11 }, svg);
    sub.textContent = opts.label || "";
  }

  /* --------------------------------------------------------- sparkline -- */
  function sparkline(container, options) {
    clear(container);
    const opts = options || {};
    const points = opts.points || [];
    if (!points.length) { return; }
    const width = Math.max(container.clientWidth || 200, 80);
    const height = opts.height || 40;
    const maxValue = Math.max.apply(null, points.map(function (point) { return point[1]; }));
    const minValue = Math.min.apply(null, points.map(function (point) { return point[1]; }));
    const span = (maxValue - minValue) || 1;
    const svg = el("svg", { viewBox: `0 0 ${width} ${height}`, height: height }, container);
    const path = points.map(function (point, index) {
      const x = (index / Math.max(points.length - 1, 1)) * width;
      const y = height - 3 - ((point[1] - minValue) / span) * (height - 8);
      return `${index === 0 ? "M" : "L"}${x.toFixed(2)},${y.toFixed(2)}`;
    }).join(" ");
    el("path", { d: path, fill: "none", stroke: opts.color || "#38bdf8", "stroke-width": 2 }, svg);
  }

  return { line: line, bars: bars, gauge: gauge, sparkline: sparkline, colorFor: colorFor };
})();

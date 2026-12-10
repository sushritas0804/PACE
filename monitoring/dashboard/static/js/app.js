/* PACE dashboard - application logic.
   Renders every panel from the JSON API. No number is invented here: the
   cards and charts show what Prometheus returns, and when Prometheus is not
   reachable the dashboard says so instead of drawing empty charts. */

(function () {
  "use strict";

  const state = {
    config: null,
    summary: null,
    series: null,
    evaluations: null,
    window: "30m",
    timer: null,
    colors: {},
  };

  const VIEW_TITLES = {
    overview: ["Overview", "Cost-Aware Predictive Autoscaling for Kubernetes"],
    traffic: ["Traffic Monitoring", "Incoming request rate, spikes and response latency"],
    cluster: ["Cluster & Resources", "Pod count, CPU and memory from the Kubernetes cluster"],
    cost: ["Cost & SLO", "Estimated infrastructure cost and SLO violations"],
    comparison: ["Strategy Comparison", "Default HPA vs ML predictive vs cost-aware predictive"],
    evaluation: ["Evaluation Results", "Pod-hours, SLO violations and cost per exported run"],
    status: ["System Status", "Data sources and what the dashboard needs"],
  };

  /* ------------------------------------------------------------ helpers -- */
  function $(id) { return document.getElementById(id); }

  function isNumber(value) { return typeof value === "number" && isFinite(value); }

  function fmt(value, digits) {
    if (!isNumber(value)) { return "n/a"; }
    const places = digits === undefined ? 1 : digits;
    return value.toFixed(places);
  }

  function fmtInt(value) {
    if (!isNumber(value)) { return "n/a"; }
    return String(Math.round(value));
  }

  function fmtBytes(value) {
    if (!isNumber(value)) { return "n/a"; }
    const units = ["B", "KiB", "MiB", "GiB"];
    let size = value;
    let index = 0;
    while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1; }
    return size.toFixed(size >= 100 || index === 0 ? 0 : 1) + " " + units[index];
  }

  function fmtDuration(seconds) {
    if (!isNumber(seconds)) { return "n/a"; }
    if (seconds < 60) { return seconds.toFixed(0) + " s"; }
    const minutes = Math.floor(seconds / 60);
    const rest = Math.round(seconds % 60);
    if (minutes < 60) { return minutes + " m " + String(rest).padStart(2, "0") + " s"; }
    const hours = Math.floor(minutes / 60);
    return hours + " h " + String(minutes % 60).padStart(2, "0") + " m";
  }

  function fmtCurrency(value) {
    if (!isNumber(value)) { return "n/a"; }
    const currency = (state.config && state.config.cost && state.config.cost.currency) || "$";
    return currency + value.toFixed(value < 1 ? 3 : 2);
  }

  function fmtPercent(value, digits) {
    if (!isNumber(value)) { return "n/a"; }
    return value.toFixed(digits === undefined ? 1 : digits) + "%";
  }

  function strategyColor(key) {
    if (state.colors[key]) { return state.colors[key]; }
    return Charts.colorFor(Object.keys(state.colors).length);
  }

  function strategyLabel(key) {
    const list = (state.config && state.config.strategies) || [];
    const found = list.find(function (item) { return item.key === key; });
    return found ? found.label : key;
  }

  function seriesList(signal) {
    if (!state.series || !state.series.signals) { return []; }
    const data = state.series.signals[signal] || {};
    return Object.keys(data).map(function (key) {
      return {
        name: strategyLabel(key),
        color: strategyColor(key),
        points: data[key].map(function (point) { return [point[0], point[1]]; }),
      };
    }).filter(function (item) { return item.points.length; });
  }

  function strategyRows() {
    if (!state.summary || !state.summary.strategies) { return []; }
    return Object.keys(state.summary.strategies).map(function (key) {
      return state.summary.strategies[key];
    });
  }

  function deriveCostSeries() {
    const pods = seriesList("pods");
    const costPerHour = (state.config && state.config.cost && state.config.cost.cost_per_pod_hour) || 0;
    return pods.map(function (item) {
      return {
        name: item.name,
        color: item.color,
        points: item.points.map(function (point) { return [point[0], point[1] * costPerHour]; }),
      };
    });
  }

  function perPodSeries(coresSignal, podsSignal) {
    const cores = seriesList(coresSignal);
    const pods = seriesList(podsSignal);
    const byName = {};
    pods.forEach(function (item) { byName[item.name] = item.points; });
    return cores.map(function (item) {
      const base = byName[item.name] || [];
      const points = [];
      item.points.forEach(function (point) {
        let podsAt = 0;
        let best = null;
        base.forEach(function (candidate) {
          if (!best || Math.abs(candidate[0] - point[0]) < Math.abs(best[0] - point[0])) { best = candidate; }
        });
        if (best) { podsAt = best[1]; }
        if (podsAt > 0) { points.push([point[0], point[1] / podsAt]); }
      });
      return { name: item.name, color: item.color, points: points };
    }).filter(function (item) { return item.points.length; });
  }

  /* -------------------------------------------------------------- cards -- */
  function card(label, value, unit, sub, tone) {
    const box = document.createElement("div");
    box.className = "card";

    const title = document.createElement("div");
    title.className = "card-label";
    title.textContent = label;
    box.appendChild(title);

    const valueBox = document.createElement("div");
    valueBox.className = "card-value";
    valueBox.textContent = value;
    if (unit) {
      const small = document.createElement("small");
      small.textContent = unit;
      valueBox.appendChild(small);
    }
    box.appendChild(valueBox);

    if (sub) {
      const subBox = document.createElement("div");
      subBox.className = "card-sub" + (tone ? " is-" + tone : "");
      subBox.textContent = sub;
      box.appendChild(subBox);
    }
    return box;
  }

  function renderCards(containerId, cards) {
    const container = $(containerId);
    if (!container) { return; }
    container.innerHTML = "";
    cards.forEach(function (item) { container.appendChild(card(item[0], item[1], item[2], item[3], item[4])); });
  }

  /* ------------------------------------------------------------- tables -- */
  function fillTable(tableId, rows, columns) {
    const table = $(tableId);
    if (!table) { return; }
    const body = table.querySelector("tbody");
    body.innerHTML = "";
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = columns.length;
      td.className = "empty";
      td.textContent = "No data yet.";
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    rows.forEach(function (row) {
      const tr = document.createElement("tr");
      row.forEach(function (cell) {
        const td = document.createElement("td");
        if (cell && cell.nodeType === 1) {
          td.appendChild(cell);
        } else if (cell && typeof cell === "object" && "html" in cell) {
          td.innerHTML = cell.html;
          if (cell.numeric) { td.className = "num"; }
        } else {
          td.textContent = cell === null || cell === undefined ? "n/a" : String(cell);
          if (cell && typeof cell === "object" && cell.numeric) { td.className = "num"; }
        }
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
  }

  function strategyPill(row) {
    const span = document.createElement("span");
    span.className = "pill";
    const dot = document.createElement("i");
    dot.style.background = row.color || strategyColor(row.strategy);
    span.appendChild(dot);
    span.appendChild(document.createTextNode(row.label || row.strategy));
    return span;
  }

  /* ----------------------------------------------------------- rendering -- */
  function renderStatus() {
    const summary = state.summary || {};
    const indicator = $("conn-indicator");
    if (indicator) {
      indicator.classList.remove("is-ok", "is-down");
      const text = indicator.querySelector(".conn-text");
      if (summary.demo) {
        indicator.classList.add("is-down");
        text.textContent = "Demo data (no Prometheus)";
      } else if (summary.available) {
        indicator.classList.add("is-ok");
        text.textContent = "Prometheus connected";
      } else {
        indicator.classList.add("is-down");
        text.textContent = "Prometheus not connected";
      }
    }

    const banner = $("banner");
    if (banner) {
      if (summary.demo) {
        banner.classList.remove("is-hidden");
        banner.classList.remove("is-ok");
        banner.innerHTML = "";
        const strong = document.createElement("strong");
        strong.textContent = "DEMO DATA - not a measurement. ";
        banner.appendChild(strong);
        banner.appendChild(document.createTextNode(
          "Prometheus at " + (summary.prometheus_url || "http://localhost:9090") +
          " is not answering (" + (summary.error || "unknown error") + "), " +
          "so the dashboard is showing synthetic sample values that follow the " +
          "exam-portal traffic shape. Start Prometheus to see real metrics."
        ));
      } else if (!summary.available) {
        banner.classList.remove("is-hidden");
        banner.classList.remove("is-ok");
        banner.innerHTML = "";
        const strong = document.createElement("strong");
        strong.textContent = "Metrics backend not connected. ";
        banner.appendChild(strong);
        banner.appendChild(document.createTextNode(
          "Prometheus at " + (summary.prometheus_url || "http://localhost:9090") +
          " did not answer (" + (summary.error || "unknown error") + "). " +
          "Press Refresh once Prometheus is up."
        ));
      } else {
        banner.classList.add("is-hidden");
        banner.innerHTML = "";
      }
    }

    const updated = $("updated-at");
    if (updated) {
      updated.textContent = summary.generated_at
        ? "updated " + new Date(summary.generated_at).toLocaleTimeString()
        : "never updated";
    }

    fillTable("table-status", [
      ["Prometheus URL", summary.prometheus_url || "n/a"],
      ["Connection", summary.available ? "connected" : "not connected (" + (summary.error || "") + ")"],
      ["Window", summary.window || state.window],
      ["Query step", summary.step_s ? summary.step_s + " s" : "n/a"],
      ["Refresh interval", (state.config && state.config.refresh_seconds) + " s"],
      ["Cost per pod-hour", fmtCurrency((state.config && state.config.cost && state.config.cost.cost_per_pod_hour) || 0)],
      ["SLO latency", fmt(state.config && state.config.slo && state.config.slo.latency_ms, 0) + " ms"],
      ["Exported runs", (state.evaluations && state.evaluations.results_dir) || "n/a"],
    ], 2);

    const sources = (state.series && state.series.sources) || {};
    const rows = Object.keys(sources).map(function (signal) {
      return [signal, sources[signal] || "no data"];
    });
    fillTable("table-sources", rows, 2);

    const checklist = $("checklist");
    if (checklist) {
      checklist.innerHTML = "";
      [
        "Prometheus reachable at <code>" + ((state.config && state.config.prometheus_url) || "") + "</code> (port-forward from the cluster: <code>kubectl port-forward -n monitoring svc/prometheus-server 9090:9090</code>)",
        "Recording rules loaded from <code>monitoring/prometheus/rules/pace-recording-rules.yml</code> - the dashboard falls back to the raw queries when they are missing",
        "kube-state-metrics exposes the pod <code>strategy</code> label, so pod count and CPU can be grouped per run: <code>kubectl label deployment pace-exam-portal strategy=pace-hpa --overwrite</code>",
        "The application exposes <code>/metrics</code> with the <code>pace_app_*</code> names and a <code>strategy</code> label (from the <code>PACE_STRATEGY</code> environment variable)",
        "Exported runs for the evaluation table: <code>python monitoring/evaluation/export_metrics.py</code> then <code>python monitoring/evaluation/compute_results.py</code>",
      ].forEach(function (text) {
        const item = document.createElement("li");
        item.innerHTML = text;
        checklist.appendChild(item);
      });
    }
  }

  function renderOverview() {
    const totals = (state.summary && state.summary.totals) || {};
    const rows = strategyRows();
    const peak = rows.reduce(function (max, row) {
      return Math.max(max, (row.request_rate && row.request_rate.peak) || 0);
    }, 0);
    const sloMs = (state.config && state.config.slo && state.config.slo.latency_ms) || 200;
    const latency = totals.latency_p95_max_ms;
    const tone = !isNumber(latency) ? null : (latency > sloMs ? "bad" : (latency > sloMs * 0.8 ? "warn" : "good"));

    renderCards("overview-cards", [
      ["Total requests", fmtInt(totals.requests_total), "", "counter since start"],
      ["Request rate", fmt(totals.request_rate, 1), "rps", "peak " + fmt(peak, 1) + " rps"],
      ["Average latency", fmt(totals.latency_avg_ms, 0), "ms", "p95 " + fmt(latency, 0) + " ms", tone],
      ["Running pods", fmtInt(totals.pods), "", rows.length + " strategies"],
      ["CPU / memory", fmt(totals.cpu_utilisation_pct, 0) + " / " + fmt(totals.memory_utilisation_pct, 0), "%", "of the container limits"],
      ["Estimated cost", fmtCurrency(totals.cost_per_hour), "/h", fmt(totals.pod_hours, 2) + " pod-hours in window"],
    ]);

    Charts.line($("chart-overview-rate"), {
      series: seriesList("request_rate"),
      area: true, height: 250, yFormat: function (v) { return fmt(v, 0); },
    });
    Charts.line($("chart-overview-pods"), {
      series: seriesList("pods"), height: 250, yFormat: function (v) { return fmt(v, 0); },
    });
    Charts.line($("chart-overview-latency"), {
      series: seriesList("latency_p95"), height: 250,
      yFormat: function (v) { return fmt(v, 0); },
      threshold: { value: sloMs, label: "SLO " + sloMs + " ms" },
    });
    Charts.line($("chart-overview-cost"), {
      series: deriveCostSeries(), height: 250, area: true,
      yFormat: function (v) { return fmtCurrency(v); },
    });
  }

  function renderTraffic() {
    const rows = strategyRows();
    let current = 0, peak = 0, mean = 0, latency = 0, p99 = 0, errors = 0, latencyAvg = 0;
    rows.forEach(function (row) {
      current += (row.request_rate && row.request_rate.current) || 0;
      peak = Math.max(peak, (row.request_rate && row.request_rate.peak) || 0);
      mean += (row.request_rate && row.request_rate.mean) || 0;
      latency = Math.max(latency, (row.latency && row.latency.p95_current_ms) || 0);
      latencyAvg = Math.max(latencyAvg, (row.latency && row.latency.avg_current_ms) || 0);
      p99 = Math.max(p99, (row.latency && row.latency.p95_max_ms) || 0);
      errors = Math.max(errors, (row.error_ratio && row.error_ratio.current) || 0);
    });
    const totals = (state.summary && state.summary.totals) || {};
    const sloMs = (state.config && state.config.slo && state.config.slo.latency_ms) || 200;

    renderCards("traffic-cards", [
      ["Total requests", fmtInt(totals.requests_total), "", "counter since start"],
      ["Current rate", fmt(current, 1), "rps", "across all strategies"],
      ["Peak rate", fmt(peak, 1), "rps", "spike peak"],
      ["Average rate", fmt(mean, 1), "rps", "window average"],
      ["Latency average", fmt(latencyAvg, 0), "ms", "SLO " + sloMs + " ms", latencyAvg > sloMs ? "bad" : "good"],
      ["Latency p95", fmt(latency, 0), "ms", "SLO " + sloMs + " ms", latency > sloMs ? "bad" : "good"],
      ["Latency p99 max", fmt(p99, 0), "ms", "worst sample"],
      ["Error ratio", fmtPercent(errors * 100, 2), "", "SLO 1%"],
    ]);

    Charts.line($("chart-traffic-rate"), {
      series: seriesList("request_rate"), area: true, height: 330,
      yFormat: function (v) { return fmt(v, 0); },
    });
    const latencySeries = seriesList("latency_p95").concat(seriesList("latency_p99").map(function (item) {
      return { name: item.name + " p99", color: item.color, points: item.points };
    })).concat(seriesList("latency_avg").map(function (item) {
      return { name: item.name + " avg", color: item.color, points: item.points };
    }));
    Charts.line($("chart-traffic-latency"), {
      series: latencySeries, height: 250,
      yFormat: function (v) { return fmt(v, 0); },
      threshold: { value: sloMs, label: "SLO " + sloMs + " ms" },
    });
    Charts.line($("chart-traffic-errors"), {
      series: seriesList("error_ratio"), height: 250,
      yFormat: function (v) { return fmtPercent(v * 100, 2); },
    });
  }

  function renderCluster() {
    const totals = (state.summary && state.summary.totals) || {};
    const rows = strategyRows();
    renderCards("cluster-cards", [
      ["Pods running", fmtInt(totals.pods), "", rows.length + " strategies"],
      ["CPU utilisation", fmt(totals.cpu_utilisation_pct, 1), "%", "weighted by pods"],
      ["Memory utilisation", fmt(totals.memory_utilisation_pct, 1), "%", "weighted by pods"],
      ["Memory per pod", fmtBytes((rows[0] && rows[0].memory && rows[0].memory.bytes_per_pod) || null), "", "limit 512 MiB"],
      ["CPU per pod", fmt((rows[0] && rows[0].cpu && rows[0].cpu.cores_per_pod) || null, 2), "cores", "limit 0.5"],
      ["Strategies reporting", fmtInt(rows.length), "", "from the strategy label"],
    ]);

    Charts.line($("chart-cluster-pods"), {
      series: seriesList("pods"), height: 250, yFormat: function (v) { return fmt(v, 0); },
    });
    Charts.line($("chart-cluster-cpu"), {
      series: perPodSeries("cpu_cores", "pods"), height: 250,
      yFormat: function (v) { return fmt(v, 2); },
    });

    const tableRows = rows.map(function (row) {
      return [
        strategyPill(row),
        { numeric: true, html: fmtInt(row.pods && row.pods.current) },
        { numeric: true, html: fmt(row.cpu && row.cpu.cores_per_pod, 2) + " cores" },
        { numeric: true, html: fmtPercent(row.cpu && row.cpu.utilisation_pct) },
        { numeric: true, html: fmtBytes(row.memory && row.memory.bytes_per_pod) },
        { numeric: true, html: fmtPercent(row.memory && row.memory.utilisation_pct) },
        { numeric: true, html: fmt(row.request_rate && row.request_rate.current, 1) + " rps" },
      ];
    });
    fillTable("table-resources", tableRows, 7);
  }

  function renderCost() {
    const totals = (state.summary && state.summary.totals) || {};
    const rows = strategyRows();
    const violationRatio = totals.slo_violation_ratio;
    renderCards("cost-cards", [
      ["Estimated cost", fmtCurrency(totals.cost_per_hour), "/h", "running cost right now"],
      ["Pod-hours", fmt(totals.pod_hours, 3), "", "in the selected window"],
      ["SLO violation time", fmtDuration(totals.slo_violation_seconds), "", "above 200 ms or 1% errors"],
      ["SLO violation share", fmtPercent(violationRatio * 100, 2), "", "of the window", violationRatio > 0 ? "warn" : "good"],
    ]);

    Charts.line($("chart-cost-hour"), {
      series: deriveCostSeries(), area: true, height: 250,
      yFormat: function (v) { return fmtCurrency(v); },
    });
    Charts.line($("chart-cost-slo"), {
      series: seriesList("slo_violation"), height: 250,
      yFormat: function (v) { return fmt(v, 0); },
    });

    const tableRows = rows.map(function (row) {
      return [
        strategyPill(row),
        { numeric: true, html: fmt(row.slo && row.slo.pod_hours, 3) },
        { numeric: true, html: fmtCurrency(row.cost && row.cost.total) },
        { numeric: true, html: fmtDuration(row.slo && row.slo.violation_seconds) },
        { numeric: true, html: fmtPercent((row.slo && row.slo.violation_ratio ? row.slo.violation_ratio * 100 : null), 2) },
        { numeric: true, html: fmt(row.scaling_lag_seconds, 1) },
      ];
    });
    fillTable("table-cost", tableRows, 6);
  }

  function renderComparison() {
    const rows = strategyRows();
    Charts.line($("chart-cmp-pods"), {
      series: seriesList("pods"), height: 250, yFormat: function (v) { return fmt(v, 0); },
    });
    Charts.line($("chart-cmp-latency"), {
      series: seriesList("latency_p95"), height: 250,
      yFormat: function (v) { return fmt(v, 0); },
      threshold: { value: (state.config && state.config.slo && state.config.slo.latency_ms) || 200, label: "SLO" },
    });
    Charts.line($("chart-cmp-cost"), {
      series: deriveCostSeries(), area: true, height: 250,
      yFormat: function (v) { return fmtCurrency(v); },
    });
    Charts.line($("chart-cmp-rate"), {
      series: seriesList("request_rate"), area: true, height: 250,
      yFormat: function (v) { return fmt(v, 0); },
    });

    const tableRows = rows.map(function (row) {
      return [
        strategyPill(row),
        { numeric: true, html: fmt(row.pods && row.pods.mean, 2) },
        { numeric: true, html: fmt(row.slo && row.slo.pod_hours, 3) },
        { numeric: true, html: fmt(row.request_rate && row.request_rate.peak, 1) },
        { numeric: true, html: fmt(row.latency && row.latency.p95_max_ms, 0) },
        { numeric: true, html: fmtDuration(row.slo && row.slo.violation_seconds) },
        { numeric: true, html: fmtCurrency(row.cost && row.cost.total) },
      ];
    });
    fillTable("table-comparison", tableRows, 7);
  }

  function renderEvaluation() {
    const data = state.evaluations || {};
    const source = $("evaluation-source");
    if (source) {
      source.textContent = data.available
        ? ("run " + data.source + (data.window && data.window.start ? " (" + data.window.start + ")" : ""))
        : "no exported run yet";
    }
    const rows = (data.rows || []).map(function (row) {
      return [
        { html: '<span class="pill"><i style="background:' + strategyColor(row.strategy) + '"></i>' + (strategyLabel(row.strategy)) + "</span>" },
        { numeric: true, html: fmt(row.pod_hours, 3) },
        { numeric: true, html: fmt(row.mean_pods, 2) },
        { numeric: true, html: fmtInt(row.max_pods) },
        { numeric: true, html: fmt(row.slo_violation_seconds, 1) },
        { numeric: true, html: fmtPercent(row.slo_violation_ratio === null ? null : row.slo_violation_ratio * 100, 2) },
        { numeric: true, html: fmtCurrency(row.estimated_cost) },
        { numeric: true, html: fmt(row.peak_request_rate, 1) },
        { numeric: true, html: fmt(row.latency_p95_max_ms, 0) },
        { numeric: true, html: fmt(row.scaling_lag_seconds, 1) },
      ];
    });
    if (!rows.length) {
      rows.push([{ html: '<span class="empty">No exported run yet - run monitoring/evaluation/export_metrics.py to fill this table.</span>' }, "", "", "", "", "", "", "", "", ""]);
    }
    fillTable("table-evaluation", rows, 10);

    const runRows = (data.runs || []).map(function (run) {
      return [
        run.label,
        run.window && run.window.start ? run.window.start : "n/a",
        run.window && run.window.end ? run.window.end : "n/a",
        (run.strategies || []).map(strategyLabel).join(", "),
      ];
    });
    fillTable("table-runs", runRows, 4);
  }

  function renderAll() {
    renderStatus();
    renderOverview();
    renderTraffic();
    renderCluster();
    renderCost();
    renderComparison();
    renderEvaluation();
  }

  /* ------------------------------------------------------------- wiring -- */
  function setView(view) {
    const buttons = document.querySelectorAll(".nav-item");
    buttons.forEach(function (button) {
      button.classList.toggle("is-active", button.dataset.view === view);
    });
    const sections = document.querySelectorAll(".view");
    sections.forEach(function (section) {
      section.classList.toggle("is-active", section.id === "view-" + view);
    });
    const title = VIEW_TITLES[view] || ["PACE", ""];
    $("view-title").textContent = title[0];
    $("view-subtitle").textContent = title[1];
    if (window.location.hash !== "#" + view) {
      window.history.replaceState(null, "", "#" + view);
    }
    // charts need the container to have its final width
    window.setTimeout(renderAll, 30);
  }

  async function refresh() {
    try {
      const results = await Promise.all([
        Api.summary(state.window),
        Api.series(state.window),
        Api.evaluations(),
      ]);
      state.summary = results[0];
      state.series = results[1];
      state.evaluations = results[2];
    } catch (error) {
      state.summary = { available: false, error: String(error), strategies: {}, totals: {} };
      state.series = { signals: {}, sources: {} };
    }
    renderAll();
  }

  function buildWindowSelect() {
    const select = $("window-select");
    const windows = (state.config && state.config.windows) || ["30m"];
    select.innerHTML = "";
    windows.forEach(function (value) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      if (value === state.window) { option.selected = true; }
      select.appendChild(option);
    });
    select.addEventListener("change", function () {
      state.window = select.value;
      refresh();
    });
  }

  function buildNav() {
    const buttons = document.querySelectorAll(".nav-item");
    buttons.forEach(function (button) {
      button.addEventListener("click", function () { setView(button.dataset.view); });
    });
    const hash = (window.location.hash || "").replace("#", "");
    if (hash && VIEW_TITLES[hash]) { setView(hash); }
  }

  async function init() {
    try {
      state.config = await Api.config();
    } catch (error) {
      state.config = { strategies: [], slo: { latency_ms: 200 }, cost: { cost_per_pod_hour: 0.1, currency: "$" }, refresh_seconds: 15 };
    }
    (state.config.strategies || []).forEach(function (entry) { state.colors[entry.key] = entry.color; });
    state.window = state.config.default_window || "30m";

    buildWindowSelect();
    buildNav();

    $("refresh-btn").addEventListener("click", refresh);

    await refresh();

    const seconds = state.config.refresh_seconds || 15;
    state.timer = window.setInterval(refresh, seconds * 1000);

    let resizeTimer = null;
    window.addEventListener("resize", function () {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(renderAll, 180);
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();

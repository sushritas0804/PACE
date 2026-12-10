/* PACE dashboard - API client.
   Every number the dashboard shows comes from these calls; nothing is
   generated in the browser. */

const Api = (function () {
  "use strict";

  async function getJSON(path) {
    const response = await fetch(path, { headers: { Accept: "application/json" } });
    if (!response.ok) {
      throw new Error(`${path} -> HTTP ${response.status}`);
    }
    return response.json();
  }

  return {
    config: () => getJSON("/api/config"),
    health: () => getJSON("/api/health"),
    summary: (window) => getJSON(`/api/summary?window=${encodeURIComponent(window)}`),
    series: (window) => getJSON(`/api/series?window=${encodeURIComponent(window)}`),
    evaluations: () => getJSON("/api/evaluations"),
    liveEvaluation: (window) => getJSON(`/api/evaluations/live?window=${encodeURIComponent(window)}`),
  };
})();

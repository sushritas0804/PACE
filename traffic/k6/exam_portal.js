/*
 * PACE - exam portal load test (k6).
 *
 * Replays the same scenario as traffic/python/loadgen.py. Both tools read
 * traffic/scenarios/exam_portal.json so every comparison run (reactive HPA,
 * simple ML predictive, cost-aware predictive) replays an identical workload.
 *
 * Shape of the scenario:
 *   quiet              -> long low-load period
 *   ramp_to_registration -> load climbs
 *   registration_spike -> sharp sustained spike (the window HPA reacts to late)
 *   recovery           -> load drains back to the baseline
 *
 * Usage:
 *   k6 run traffic/k6/exam_portal.js
 *   TARGET=http://127.0.0.1:8080 k6 run traffic/k6/exam_portal.js
 *   SCENARIO=traffic/scenarios/exam_portal.json k6 run traffic/k6/exam_portal.js
 *
 * Environment variables:
 *   TARGET   base URL of the application under test (default http://127.0.0.1:8080)
 *   SCENARIO path to the scenario JSON (default: relative to this script)
 *   OUTPUT   path for the JSON summary (default traffic/results/k6_summary.json)
 *   ONLY     comma separated phase names to run
 *
 * The Python generator (traffic/python/loadgen.py) is the primary tool for
 * this project because it needs no installation; k6 is the equivalent for
 * teams that prefer it. Both produce the same summary shape.
 */

import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';

const registrations = new Counter('pace_registrations');
const failures = new Counter('pace_failed_requests');

function loadScenario() {
  const candidates = [
    __ENV.SCENARIO,
    './exam_portal.json',
    '../scenarios/exam_portal.json',
    'traffic/scenarios/exam_portal.json',
    'scenarios/exam_portal.json',
  ].filter((value) => typeof value === 'string' && value.length > 0);

  let lastError = null;
  for (const candidate of candidates) {
    try {
      return JSON.parse(open(candidate));
    } catch (err) {
      lastError = err;
    }
  }
  throw new Error('could not load scenario JSON (tried: ' + candidates.join(', ') + '): ' + lastError);
}

const scenario = loadScenario();
const BASE_URL = (__ENV.TARGET || 'http://127.0.0.1:8080').replace(/\/$/, '');
const SLO_LATENCY_MS = (scenario.slo && scenario.slo.latency_ms) || 200;
const SLO_ERROR_RATE = (scenario.slo && scenario.slo.error_rate) || 0.01;
const VUS_PER_RPS = scenario.vusers_per_rps || 0.3;

const only = (__ENV.ONLY || '')
  .split(',')
  .map((name) => name.trim())
  .filter((name) => name.length > 0);

const endpoints = scenario.endpoints || [];
const phases = (scenario.phases || []).filter(
  (phase) => only.length === 0 || only.indexOf(phase.name) !== -1,
);

function vusFor(rps) {
  return Math.max(1, Math.round(rps * VUS_PER_RPS));
}

function renderBody(body) {
  if (body === null || body === undefined) {
    return null;
  }
  const text = typeof body === 'string' ? body : JSON.stringify(body);
  const unique = Math.floor(Math.random() * 100000).toString().padStart(5, '0');
  return text
    .replace(/\{\{student_id\}\}/g, '1DI24AD' + unique)
    .replace(/\{\{payload\}\}/g, 'x'.repeat(16))
    .replace(/\{\{email\}\}/g, 'student' + unique + '@example.edu');
}

function pickEndpoint() {
  let total = 0;
  for (const endpoint of endpoints) {
    total += endpoint.weight || 1;
  }
  let threshold = Math.random() * total;
  for (const endpoint of endpoints) {
    threshold -= endpoint.weight || 1;
    if (threshold <= 0) {
      return endpoint;
    }
  }
  return endpoints[endpoints.length - 1];
}

// ---------------------------------------------------------------------------
// k6 scenarios: one per traffic phase, started sequentially so the whole run
// has the same quiet -> ramp -> spike -> recovery shape as the Python runner.
// ---------------------------------------------------------------------------
const k6Scenarios = {};
let startTime = 0;
for (const phase of phases) {
  const duration = phase.duration_s + 's';
  const key = phase.name.replace(/[^a-zA-Z0-9_]/g, '_');
  if (phase.type === 'linear_ramp') {
    k6Scenarios[key] = {
      executor: 'ramping-vus',
      startTime: startTime + 's',
      exec: 'runPhase',
      tags: { phase: phase.name, phase_type: phase.type },
      gracefulRampDown: '10s',
      stages: [
        { duration: duration, target: vusFor(phase.from_rps || 0) },
        { duration: duration, target: vusFor(phase.target_rps) },
      ],
    };
  } else {
    k6Scenarios[key] = {
      executor: 'constant-vus',
      startTime: startTime + 's',
      exec: 'runPhase',
      duration: duration,
      vus: vusFor(phase.target_rps),
      tags: { phase: phase.name, phase_type: phase.type },
    };
  }
  startTime += phase.duration_s;
}

export const options = {
  scenarios: k6Scenarios,
  thresholds: {
    http_req_duration: ['p(95)<' + SLO_LATENCY_MS],
    http_req_failed: ['rate<' + SLO_ERROR_RATE],
  },
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
  noConnectionReuse: false,
};

export function runPhase() {
  const endpoint = pickEndpoint();
  const method = endpoint.method || 'GET';
  const url = BASE_URL + (endpoint.path || '/');
  const body = renderBody(endpoint.body);
  const params = {
    headers: { Accept: '*/*', 'User-Agent': 'pace-k6/1.0' },
    tags: { endpoint: endpoint.role || endpoint.path },
  };
  if (body !== null) {
    params.headers['Content-Type'] = 'application/json';
  }

  const response = http.request(method, url, body, params);

  const ok = response.status >= 200 && response.status < 400;
  check(response, {
    'status is 2xx or 3xx': (r) => r.status >= 200 && r.status < 400,
    'response is not empty': (r) => r.body !== null && r.body !== undefined,
  });
  if (!ok) {
    failures.add(1);
  }
  if (endpoint.role === 'register' && response.status === 201) {
    registrations.add(1);
  }

  // Think time keeps the offered load close to the configured request rate.
  sleep(Math.random() * 0.05);
}

function metricFor(data, base, phaseName) {
  const tagged = data.metrics[base + '{phase:' + phaseName + '}'];
  if (tagged && tagged.values) {
    return tagged.values;
  }
  return null;
}

export function handleSummary(data) {
  const output = __ENV.OUTPUT || 'traffic/results/k6_summary.json';
  const phasesOut = {};
  for (const phase of phases) {
    const duration = metricFor(data, 'http_req_duration', phase.name);
    const failed = metricFor(data, 'http_req_failed', phase.name);
    phasesOut[phase.name] = {
      type: phase.type,
      planned_duration_s: phase.duration_s,
      planned_rps_mean:
        phase.type === 'linear_ramp'
          ? ((phase.from_rps || 0) + phase.target_rps) / 2
          : phase.target_rps,
      planned_rps_peak: Math.max(phase.target_rps, phase.from_rps || 0),
      requests: duration ? duration.count : 0,
      latency_ms: duration
        ? {
            mean: duration.avg,
            p50: duration.med,
            p90: duration['p(90)'],
            p95: duration['p(95)'],
            p99: duration['p(99)'],
            max: duration.max,
          }
        : null,
      error_ratio: failed ? failed.rate : null,
    };
  }

  const summary = {
    meta: {
      tool: 'pace-k6',
      tool_version: '1.0.0',
      scenario_name: scenario.name,
      scenario_version: scenario.version,
      target: BASE_URL,
      started_at: data.state ? new Date(data.state.testRunDurationMs || 0).toISOString() : null,
      slo: scenario.slo || {},
    },
    phases: phasesOut,
    totals: {
      requests: data.metrics.http_reqs ? data.metrics.http_reqs.values.count : 0,
      errors: failures.values ? failures.values.count : 0,
      latency_ms: data.metrics.http_req_duration
        ? {
            mean: data.metrics.http_req_duration.values.avg,
            p50: data.metrics.http_req_duration.values.med,
            p90: data.metrics.http_req_duration.values['p(90)'],
            p95: data.metrics.http_req_duration.values['p(95)'],
            p99: data.metrics.http_req_duration.values['p(99)'],
            max: data.metrics.http_req_duration.values.max,
          }
        : null,
    },
  };

  return { [output]: JSON.stringify(summary, null, 2) + '\n' };
}

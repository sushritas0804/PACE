"""Tests for the PACE mock exam-portal server.

Run with:
    python -m unittest discover -s traffic/tests -v
"""

import json
import re
import sys
import threading
import unittest

from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

import mock_server  # noqa: E402

METRIC_LINE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[^}]*\})? [-0-9.eE+]+$")


class MockServerFixture:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.server = None
        self.thread = None

    def __enter__(self):
        self.server = mock_server.build_server(host="127.0.0.1", port=0, **self.kwargs)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def url(self):
        host, port = self.server.server_address[0], self.server.server_address[1]
        return "http://%s:%d" % (host, port)

    def __exit__(self, exc_type, exc, tb):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        return False


class EndpointTests(unittest.TestCase):
    def test_home_page(self):
        with MockServerFixture() as fixture:
            status, body, _ = _request(fixture.url, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"PACE Exam Portal", body)

    def test_health_probe(self):
        with MockServerFixture() as fixture:
            status, body, _ = _request(fixture.url, "GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body.strip(), b"ok")

    def test_questions_endpoint_returns_json(self):
        with MockServerFixture() as fixture:
            status, body, _ = _request(fixture.url, "GET", "/api/questions")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertGreater(payload["count"], 0)

    def test_registration_returns_created(self):
        with MockServerFixture() as fixture:
            status, body, _ = _request(
                fixture.url, "POST", "/api/register", json.dumps({"student_id": "1DI24AD001"})
            )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body.decode("utf-8"))["status"], "registered")

    def test_unknown_path_returns_404(self):
        with MockServerFixture() as fixture:
            status, _, _ = _request(fixture.url, "GET", "/does-not-exist")
        self.assertEqual(status, 404)

    def test_injected_failures_are_reported_as_errors(self):
        with MockServerFixture(error_rate=1.0) as fixture:
            status, _, _ = _request(fixture.url, "GET", "/healthz")
        self.assertEqual(status, 503)


class MetricsEndpointTests(unittest.TestCase):
    def test_metrics_use_prometheus_exposition_format(self):
        with MockServerFixture() as fixture:
            _request(fixture.url, "GET", "/healthz")
            status, body, content_type = _request(fixture.url, "GET", "/metrics")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", content_type)
        text = body.decode("utf-8")
        self.assertIn("# HELP pace_mock_inflight_requests", text)
        self.assertIn("# TYPE pace_mock_http_requests_total counter", text)
        self.assertIn("# TYPE pace_mock_http_request_duration_seconds histogram", text)
        for line in text.splitlines():
            if line and not line.startswith("#"):
                self.assertRegex(line, METRIC_LINE)

    def test_metrics_count_requests(self):
        with MockServerFixture() as fixture:
            _request(fixture.url, "GET", "/healthz")
            _request(fixture.url, "GET", "/healthz")
            _, body, _ = _request(fixture.url, "GET", "/metrics")
        text = body.decode("utf-8")
        self.assertIn('pace_mock_http_requests_total{method="GET",endpoint="/healthz"} 2', text)

    def test_stats_endpoint_returns_json(self):
        with MockServerFixture() as fixture:
            _request(fixture.url, "GET", "/")
            _, body, _ = _request(fixture.url, "GET", "/__stats")
        payload = json.loads(body.decode("utf-8"))
        self.assertGreaterEqual(payload["total_requests"], 1)
        self.assertIn("GET /", payload["counts"])


def _request(url, method, path, body=None):
    """Minimal HTTP helper so the tests do not depend on the load generator."""
    import http.client
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
    headers = {"Accept": "*/*"}
    payload = None
    if body is not None:
        payload = body.encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(payload))
    connection.request(method, path, body=payload, headers=headers)
    response = connection.getresponse()
    data = response.read()
    content_type = response.getheader("Content-Type") or ""
    status = response.status
    connection.close()
    return status, data, content_type


if __name__ == "__main__":
    unittest.main(verbosity=2)

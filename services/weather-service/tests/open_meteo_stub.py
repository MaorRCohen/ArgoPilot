"""Open-Meteo stand-in for the end-to-end tests (services/frontend/playwright.config.ts).

Answers /v1/forecast with the JSON shape of the real API, built from tests/fakes.py. The request must be the one
weather-service sends today: a missing, extra or changed parameter gets 400, so drift in the request fails the test.
No rain is forecast, so the answer does not change from run to run. The e2e run sends no API key.

Run from services/weather-service:
    uv run --locked --no-build python -m tests.open_meteo_stub --port 18003
"""

import argparse
import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from tests.fakes import open_meteo_body

# The request weather-service makes (provider.py, _params). Written out here on purpose: importing it would hide drift.
DAILY = "et0_fao_evapotranspiration,rain_sum,showers_sum,wind_speed_10m_mean,relative_humidity_2m_min"
FIXED = {"daily": DAILY, "timezone": "auto", "precipitation_unit": "mm", "wind_speed_unit": "ms"}
# Every demo plot is in Israel, so this is the zone timezone=auto would answer with.
LOCAL_ZONE = ZoneInfo("Asia/Jerusalem")


def check_query(query: str) -> tuple[float, float, int]:
    """The point and the number of days, or ValueError naming the problem."""
    values = {}
    for name, given in parse_qs(query, keep_blank_values=True).items():
        if len(given) != 1:
            raise ValueError(f"{name} is given {len(given)} times")
        values[name] = given[0]
    expected = {"latitude", "longitude", "forecast_days", *FIXED}
    if unexpected := sorted(set(values) - expected):
        raise ValueError(f"unexpected parameter(s): {unexpected}")
    if missing := sorted(expected - set(values)):
        raise ValueError(f"missing parameter(s): {missing}")
    for name, value in FIXED.items():
        if values[name] != value:
            raise ValueError(f"{name} must be {value!r}, got {values[name]!r}")
    lat = _number("latitude", values["latitude"], -90, 90)
    lon = _number("longitude", values["longitude"], -180, 180)
    days = _number("forecast_days", values["forecast_days"], 7, 16)
    if days != int(days):
        raise ValueError("forecast_days must be a whole number")
    return lat, lon, int(days)


def _number(name: str, text: str, low: float, high: float) -> float:
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} is not a number") from None
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def forecast_body(days: int) -> dict:
    offset_s = int(datetime.now(LOCAL_ZONE).utcoffset().total_seconds())
    body = open_meteo_body(utc_offset_s=offset_s, days=days)
    # No rain and no showers, so the answer does not depend on the weather of the day the test runs.
    body["daily"]["rain_sum"] = [0.0] * days
    body["daily"]["showers_sum"] = [0.0] * days
    return body


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            self._send(200, {"status": "ok"})
            return
        if url.path != "/v1/forecast":
            self._send(404, {"error": "unknown path"})
            return
        try:
            _, _, days = check_query(url.query)
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
            return
        self._send(200, forecast_body(days))

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description="Open-Meteo stand-in for the end-to-end tests.")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()

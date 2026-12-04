#!/usr/bin/env python3
"""Background traffic for the hotel site: the DeathStarBench mixed workload (search 60%,
recommendations 39%, login 0.5%, reservation 0.5%) at a steady rate, plus short user
journeys (login -> search -> book). Counts every action and failure for Prometheus."""
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.environ.get("HOTEL_URL", "http://vps1")
RATE = float(os.environ.get("TRAFFIC_RPS", "15"))
WORKERS = int(os.environ.get("TRAFFIC_WORKERS", "8"))
JOURNEY_EVERY = float(os.environ.get("JOURNEY_EVERY_S", "10"))
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9300"))
TIMEOUT = 10

lock = threading.Lock()
actions = {}   # action -> count
failures = {}  # (action, reason) -> count
latency_sum = {}


def count(action, ok, reason, secs):
    with lock:
        actions[action] = actions.get(action, 0) + 1
        latency_sum[action] = latency_sum.get(action, 0.0) + secs
        if not ok:
            failures[(action, reason)] = failures.get((action, reason), 0) + 1


def call(action, method, path, params):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    start = time.time()
    try:
        req = urllib.request.Request(url, method=method, headers={"User-Agent": "hotel-traffic/1.0"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = r.read()
        count(action, True, "", time.time() - start)
        return body
    except urllib.error.HTTPError as e:
        count(action, False, f"http_{e.code}", time.time() - start)
    except Exception as e:  # timeouts, refused connections
        count(action, False, type(e).__name__.lower(), time.time() - start)
    return None


BOT_PATHS = ["/wp-login.php", "/.env", "/favicon.ico", "/robots.txt", "/admin", "/hotels",
             "/recommendations?require=price", "/reservation?hotelId=1", "/xmlrpc.php"]


def impatient(path, params):
    """A visitor who gives up after 30 ms (closes the connection); counted apart, not as a failure."""
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Mobile"})
        with urllib.request.urlopen(req, timeout=0.03) as r:
            r.read()
    except Exception:
        pass
    count("abandoned", True, "", 0.03)


def bot():
    """Scanners and broken links: 4xx noise, counted apart."""
    path = random.choice(BOT_PATHS)
    try:
        req = urllib.request.Request(BASE + path, headers={"User-Agent": random.choice(
            ["Mozilla/5.0 (compatible; scanner/1.2)", "python-requests/2.31", "curl/8.5.0"])})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            r.read()
    except Exception:
        pass
    count("bot", True, "", 0.0)


def user():
    i = random.randint(0, 500)
    return f"Cornell_{i}", str(i) * 10


def dates(max_len):
    d_in = random.randint(9, 23)
    d_out = random.randint(d_in + 1, min(24, d_in + max_len))
    return f"2015-04-{d_in:02d}", f"2015-04-{d_out:02d}"


def location():
    return (round(38.0235 + (random.randint(0, 481) - 240.5) / 1000.0, 4),
            round(-122.095 + (random.randint(0, 325) - 157.0) / 1000.0, 4))


def search():
    d_in, d_out = dates(15)
    lat, lon = location()
    return call("search", "GET", "/hotels", {"inDate": d_in, "outDate": d_out, "lat": lat, "lon": lon})


def recommend():
    lat, lon = location()
    req = random.choice(["dis", "rate", "price"])
    return call("recommend", "GET", "/recommendations", {"require": req, "lat": lat, "lon": lon})


def login():
    u, p = user()
    return call("login", "POST", "/user", {"username": u, "password": p})


def reserve():
    d_in, d_out = dates(5)
    u, p = user()
    return call("reserve", "POST", "/reservation", {
        "inDate": d_in, "outDate": d_out, "hotelId": random.randint(1, 80),
        "customerName": u, "username": u, "password": p, "number": 1})


def mixed():
    # About 3% of visitors give up mid-request and about 2% are bots or broken links: normal web noise.
    n = random.random()
    if n < 0.03:
        d_in, d_out = dates(15)
        lat, lon = location()
        impatient("/hotels", {"inDate": d_in, "outDate": d_out, "lat": lat, "lon": lon})
        return
    if n < 0.05:
        bot()
        return
    c = random.random()
    if c < 0.6:
        search()
    elif c < 0.99:
        recommend()
    elif c < 0.995:
        login()
    else:
        reserve()


def worker():
    gap = WORKERS / RATE
    nxt = time.time() + random.random() * gap
    while True:
        mixed()
        nxt += gap
        time.sleep(max(0.0, nxt - time.time()))


def journeys():
    while True:
        time.sleep(JOURNEY_EVERY)
        if login() is None:
            continue
        search()
        reserve()


class Metrics(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        out = ["# TYPE sim_actions_total counter"]
        with lock:
            for a, n in sorted(actions.items()):
                out.append(f'sim_actions_total{{action="{a}"}} {n}')
            out.append("# TYPE sim_action_latency_seconds_sum counter")
            for a, s in sorted(latency_sum.items()):
                out.append(f'sim_action_latency_seconds_sum{{action="{a}"}} {s:.3f}')
            out.append("# TYPE sim_action_failures_total counter")
            for a in sorted(actions):
                out.append(f'sim_action_failures_total{{action="{a}",reason="none"}} 0')
            for (a, r), n in sorted(failures.items()):
                out.append(f'sim_action_failures_total{{action="{a}",reason="{r}"}} {n}')
        body = ("\n".join(out) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    for _ in range(WORKERS):
        threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=journeys, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", METRICS_PORT), Metrics).serve_forever()

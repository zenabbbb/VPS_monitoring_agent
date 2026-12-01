"""Real-world demo with Selenium: a real codebase, a real running app on the test VPS, a real LLM.

Drives the dashboard like a user: setup wizard, full build with the real model, then a tour of the results
(graph, service maps, summaries, log suggestions, activity). Writes timestamps to $DEMO_MARKS so the long build
can be sped up in the video.

Env: VPSMON_BASE, VPSMON_E2E_KEY, DEMO_CODE (codebase path), DEMO_MODEL, DEMO_BUDGET, DEMO_PROM, DEMO_JEV,
     DEMO_BASE (LLM base URL), DEMO_MODE (read_only|read_write), DEMO_SKIP (comma list of folders to skip), DEMO_MAX_MIN (max minutes to wait for the build), DEMO_MARKS.
"""
from __future__ import annotations

import json
import os
import sys
import time

import httpx
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

sys.path.insert(0, os.path.dirname(__file__))
import test_ui_selenium as t  # noqa: E402  (reuse the helpers: say, el, xp, click, press, type_in, nav, ...)
from test_ui_selenium import el, nav, press, say, type_in, wait, wait_text, xp  # noqa: E402

BASE = t.BASE
CODE = os.environ["DEMO_CODE"]
MODEL = os.environ.get("DEMO_MODEL", "openai/gpt-5.5")
LLM_BASE = os.environ.get("DEMO_BASE", "")
MODE = os.environ.get("DEMO_MODE", "read_write")
BUDGET = os.environ.get("DEMO_BUDGET", "700000")
PROM = os.environ.get("DEMO_PROM", "http://127.0.0.1:9090")
JEV = os.environ.get("DEMO_JEV", "http://127.0.0.1:9102")
SKIP = [s for s in os.environ.get("DEMO_SKIP", "").split(",") if s]
MAX_MIN = float(os.environ.get("DEMO_MAX_MIN", "60"))
MARKS = os.environ.get("DEMO_MARKS", "/tmp/demo-marks.json")
T0 = time.time()
marks: dict[str, float] = {}


def mark(name: str) -> None:
    marks[name] = round(time.time() - T0, 1)
    with open(MARKS, "w") as f:
        json.dump(marks, f)
    print(f"[mark] {name} at {marks[name]}s", flush=True)


def api() -> httpx.Client:
    c = httpx.Client(base_url=BASE, timeout=30)
    c.post("/api/auth/login", json={"username": t.USER, "password": t.PASSWORD}).raise_for_status()
    return c


def wizard(d) -> None:
    d.get(BASE)
    say(d, "VPS Monitor", "real test: a real app on the server, a real codebase, a real LLM")
    wait_text(d, "VPS Monitor setup")
    say(d, "1/12 Admin account")
    type_in(d, el(d, "#s-user"), t.USER)
    type_in(d, el(d, "#s-pass"), t.PASSWORD)
    type_in(d, el(d, "#s-pass2"), t.PASSWORD)
    press(d, "Next")
    say(d, "2/12 Codebase", f"{CODE}: fastapi/full-stack-fastapi-template (FastAPI + React + Postgres)")
    type_in(d, el(d, "#s-code"), CODE)
    press(d, "Next")
    say(d, "3/12 Servers", "the test VPS runs the app: nginx → FastAPI (2 workers) → Postgres 16, Prometheus")
    type_in(d, el(d, "input[placeholder='vps-1']"), "vps-1")
    type_in(d, el(d, "input[placeholder='1.2.3.4']"), "127.0.0.1")
    type_in(d, t.field(d, "Port"), "2222")
    type_in(d, el(d, "input[placeholder='monitor']"), "monitor")
    type_in(d, el(d, "input[placeholder='db server']"), "single server: web app, API and database")
    type_in(d, el(d, "textarea[placeholder^='-----BEGIN']"), open(t.KEY_FILE).read(), per_char=False)
    press(d, "Test connection")
    wait_text(d, "Docker access", 30)
    say(d, "3/12 Servers", "SSH test passed")
    press(d, "Next")
    say(d, "4/12 LLM", f"{MODEL} through LiteLLM (real API call)")
    type_in(d, el(d, "#s-model"), MODEL)
    type_in(d, el(d, "#s-llmkey"), "proxy-injected")
    if LLM_BASE:
        type_in(d, el(d, "#s-llmbase"), LLM_BASE)
    press(d, "Test")
    wait(d, 60).until(lambda x: x.find_elements(By.CSS_SELECTOR, ".text-ok"))
    say(d, "4/12 LLM", "real model answered")
    press(d, "Next")
    say(d, "5/12 Limits", f"graph build budget: {int(BUDGET):,} tokens")
    type_in(d, el(d, "#s-mem"), BUDGET)
    press(d, "Next")
    say(d, "6/12 Prometheus", "real Prometheus scraping itself and node exporter")
    type_in(d, el(d, "#s-prom"), PROM)
    press(d, "Test")
    wait_text(d, "targets", 30)
    press(d, "Next")
    say(d, "7/12 Brave Search", "no key in this test: web search is off")
    press(d, "Next")
    say(d, "8/12 Jev", "real hosted Jev (TypeSafe): every server command must pass it")
    type_in(d, el(d, "#s-jev"), JEV)
    if os.environ.get("DEMO_JEV_TOKEN"):
        type_in(d, el(d, "#s-jevtok"), os.environ["DEMO_JEV_TOKEN"])
    press(d, "Test")
    wait(d, 30).until(lambda x: x.find_elements(By.CSS_SELECTOR, ".text-ok"))
    press(d, "Next")
    say(d, "9/12 Folders to skip", "the built frontend inside the backend is build output")
    for s in SKIP:
        press(d, "Add folder")
        inputs = d.find_elements(By.CSS_SELECTOR, "input[placeholder='data/']")
        type_in(d, inputs[-1], s)
    press(d, "Next")
    say(d, "10/12 Read commands")
    press(d, "Next")
    if MODE == "read_write":
        say(d, "11/12 Access mode", "read and write: config log changes are applied after the checks")
        t.click(d, xp(d, "(//input[@name='access_mode'])[2]/ancestor::label[1]"))
        press(d, "Next")
        wait_text(d, "Tick the box")
        t.click(d, xp(d, "//label[contains(@class,'check')][contains(., 'without my approval')]"))
    else:
        say(d, "11/12 Access mode", "read-only: the agent only reads; log changes are suggestions")
        t.click(d, xp(d, "(//input[@name='access_mode'])[1]/ancestor::label[1]"))
    press(d, "Next")
    say(d, "12/12 Review")
    press(d, "Finish setup")
    xp(d, "//nav//a[normalize-space(.)='Servers']", 30)
    say(d, "Setup done")


def build(d) -> dict:
    nav(d, "Agent runs")
    say(d, "Agent runs", "start the first full build with the real model")
    press(d, "Start full build")
    wait(d).until(lambda x: "/runs/" in x.current_url)
    run_id = int(d.current_url.rstrip("/").rsplit("/", 1)[-1])
    mark("build_start")
    say(d, "Memory agent running", f"{MODEL} explores the server and the code; live events below")
    time.sleep(75)
    mark("watch_end")  # from here the video is sped up until build_end
    c = api()
    deadline = time.time() + MAX_MIN * 60
    run = c.get(f"/api/runs/{run_id}").json()
    while run["status"] == "running" and time.time() < deadline:
        time.sleep(10)
        run = c.get(f"/api/runs/{run_id}").json()
        say(d, f"Memory agent running ({(time.time() - T0 - marks['build_start']) / 60:.0f} min, sped up)",
            f"{run['tokens_used']:,} of {run['token_budget']:,} tokens")
    mark("build_end")
    d.refresh()
    time.sleep(3)
    msg = {"done": "build finished", "paused": "budget reached: build PAUSED, partial graph saved",
           "failed": f"build FAILED: {run.get('error')}", "running": "still running (demo time limit)"}
    say(d, f"Run #{run_id}: {run['status']}", f"{msg.get(run['status'], run['status'])}; {run['tokens_used']:,} tokens used")
    time.sleep(3)
    d.execute_script("window.scrollTo(0, document.body.scrollHeight)")
    time.sleep(3)
    return run


def _close_drawer(d) -> None:
    for b in d.find_elements(By.XPATH, "//button[normalize-space(.)='Close' or normalize-space(.)='×' or @aria-label='Close']"):
        if b.is_displayed():
            b.click()
            time.sleep(0.5)
            return
    d.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)


def _open_nodes(d, label: str, n: int) -> None:
    """Click the first n node buttons (graph node table / markdown) to show their details drawer."""
    btns = [b for b in d.find_elements(By.CSS_SELECTOR, "main button.link-btn") if b.is_displayed()]
    for b in btns[:n]:
        name = b.text.strip()
        t.click(d, b)
        say(d, f"Node: {name}", label)
        time.sleep(4)
        _close_drawer(d)
        time.sleep(1)


def _scroll_through(d, steps: int = 3, pause: float = 3) -> None:
    h = d.execute_script("return document.body.scrollHeight")
    for i in range(1, steps + 1):
        d.execute_script(f"window.scrollTo(0, {h * i / (steps + 1)})")
        time.sleep(pause)
    d.execute_script("window.scrollTo(0, 0)")


def tour(d) -> None:
    mark("tour_start")
    nav(d, "Graph")
    say(d, "Graph: Level 1 (system)", "hosts, processes, services and who talks to whom, built by the agent")
    try:
        wait(d, 30).until(lambda x: x.find_elements(By.CSS_SELECTOR, "canvas"))
        press(d, "Fit")
    except Exception:
        pass
    time.sleep(6)
    _open_nodes(d, "details, source, links in and out", 2)
    d.execute_script("window.scrollTo(0, 950)")
    say(d, "Graph: Level 1 as markdown", "exactly what the Monitoring Agent will read")
    time.sleep(6)
    d.execute_script("window.scrollTo(0, document.body.scrollHeight)")
    say(d, "Graph: Level 1", "all nodes")
    time.sleep(4)
    d.execute_script("window.scrollTo(0, 0)")
    tabs = [(a.text.strip(), a.get_attribute("href")) for a in d.find_elements(By.CSS_SELECTOR, "main a[href*='/graph/service/']")]
    for text, href in tabs:
        name = text.rsplit(" ", 1)[0]
        t.click(d, xp(d, f"//main//a[@href={href.replace(BASE, '')!r}]"))
        say(d, f"Graph: Level 2 of {name}", "entry points, components, resources (tables, logs), dependencies")
        time.sleep(4)
        try:
            wait(d, 5).until(lambda x: x.find_elements(By.CSS_SELECTOR, "canvas"))
            time.sleep(3)
        except Exception:
            pass
        _scroll_through(d, 3, 3)
        if name.startswith("FastAPI") or name.startswith("React"):
            _open_nodes(d, f"a {name} node", 2)
    nav(d, "Summaries")
    say(d, "Summaries: system.md", "loaded into the Monitoring Agent at every investigation")
    time.sleep(7)
    _scroll_through(d, 2, 4)
    for b in d.find_elements(By.XPATH, "//main//button[contains(., 'FastAPI backend')] | //main//a[contains(., 'FastAPI backend')]")[:1]:
        t.click(d, b)
        say(d, "Summaries: FastAPI backend", "written by the agent while mapping the service")
        time.sleep(7)
    nav(d, "Log suggestions")
    say(d, "Log suggestions", "logs that would help future investigations")
    time.sleep(5)
    n = len(d.find_elements(By.CSS_SELECTOR, "table tbody tr"))
    for i in range(min(n, 5)):
        rows = d.find_elements(By.CSS_SELECTOR, "table tbody tr")
        cells = rows[i].find_elements(By.CSS_SELECTOR, "td") if i < len(rows) else []
        if len(cells) < 2:
            break
        title = cells[1].text[:80]
        t.click(d, cells[1])
        say(d, f"Suggestion: {title}", "reason, exact change, checks")
        time.sleep(4)
        _scroll_through(d, 3, 3)
        d.back()
        time.sleep(2)
    nav(d, "Activity")
    say(d, "Activity", "changes the agent applied on the server")
    time.sleep(4)
    n = len(d.find_elements(By.CSS_SELECTOR, "table tbody tr"))
    for i in range(min(n, 3)):
        rows = d.find_elements(By.CSS_SELECTOR, "table tbody tr")
        cells = rows[i].find_elements(By.CSS_SELECTOR, "td") if i < len(rows) else []
        if len(cells) < 3:
            break
        t.click(d, cells[2])
        say(d, "Change detail", "commands, parsed effects, diff, Jev scores (mock), output, backup, Undo")
        time.sleep(4)
        _scroll_through(d, 4, 3)
        d.back()
        time.sleep(2)
    nav(d, "Agent runs")
    rows = d.find_elements(By.CSS_SELECTOR, "table tbody tr")
    if rows and len(rows[0].find_elements(By.CSS_SELECTOR, "td")) > 1:
        t.click(d, rows[0].find_elements(By.CSS_SELECTOR, "td")[0])
        say(d, "Run #1", "every model message, tool call and result is kept")
        time.sleep(4)
        _scroll_through(d, 4, 3)
    nav(d, "Servers")
    say(d, "Servers", "SSH, OS, last discovery")
    time.sleep(5)
    mark("tour_end")


def make_driver():
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    o = webdriver.ChromeOptions()
    for a in ("--no-sandbox", "--disable-dev-shm-usage", "--window-position=0,0", "--window-size=1440,900",
              "--no-first-run", "--disable-infobars", "--hide-scrollbars", "--force-device-scale-factor=1",
              "--password-store=basic", "--disable-features=PasswordManagerOnboarding,PasswordLeakDetection"):
        o.add_argument(a)
    o.add_experimental_option("excludeSwitches", ["enable-automation"])
    o.add_experimental_option("prefs", {"credentials_enable_service": False, "profile.password_manager_enabled": False,
                                        "profile.password_manager_leak_detection": False})
    if os.environ.get("CHROME_BIN"):
        o.binary_location = os.environ["CHROME_BIN"]
    drv = os.environ.get("CHROMEDRIVER")
    svc = Service(drv, service_args=["--disable-build-check"]) if drv else Service(service_args=["--disable-build-check"])
    d = webdriver.Chrome(service=svc, options=o)
    d.set_window_rect(0, 0, 1440, 900)
    return d


def main() -> None:
    d = make_driver()
    try:
        if os.environ.get("DEMO_TOUR_ONLY") == "1":
            d.get(BASE)
            say(d, "VPS Monitor", "results of the real build")
            type_in(d, el(d, "input[autocomplete='username']"), t.USER)
            pw = el(d, "input[type='password']")
            type_in(d, pw, t.PASSWORD)
            pw.send_keys(Keys.ENTER)
            xp(d, "//nav//a[normalize-space(.)='Servers']", 30)
        else:
            wizard(d)
            build(d)
        try:
            tour(d)
        except Exception as e:  # keep the video going; report what failed
            print(f"[tour error] {type(e).__name__}: {e}", flush=True)
            say(d, "Tour stopped", f"{type(e).__name__}")
            time.sleep(3)
    finally:
        d.quit()


if __name__ == "__main__":
    main()

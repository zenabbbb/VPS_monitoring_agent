"""Browser end-to-end test: a user drives the real dashboard with Selenium, against a real vpsmon server,
a real SSH server acting as the VPS, and the mock LLM / Jev / Prometheus from mocks.py.

Covers: setup wizard (all 12 steps, every "Test" button), login guard, full graph build with live progress,
graph browser, summaries, log suggestions (config change APPLIED on the server, code patch), activity log and
Undo (file on the server restored), MCP token creation and a real MCP call with it, logout and login,
investigations (manual start, live events, report, feedback), an Alertmanager alert starting one, the cheatsheet.

Run it with tests/e2e/run_ui_e2e.sh (sets everything up and records a video). Environment:
  VPSMON_BASE      dashboard URL (default http://127.0.0.1:8080)
  VPSMON_E2E_KEY   private key file for the SSH user 'monitor' on 127.0.0.1:2222
  VPSMON_E2E_CODE  codebase folder
  VPSMON_E2E_CONF  the fake service config on the "VPS" (default /etc/fakesvc/app.conf)
  E2E_HEADLESS=1   no visible browser (no video)
  E2E_SLOW         seconds to pause between steps so the video is watchable (default 0.8)
"""
from __future__ import annotations

import os
import subprocess
import time

import httpx
import pytest
from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

BASE = os.environ.get("VPSMON_BASE", "http://127.0.0.1:8080")
KEY_FILE = os.environ.get("VPSMON_E2E_KEY", "")
CODE = os.environ.get("VPSMON_E2E_CODE", "")
CONF = os.environ.get("VPSMON_E2E_CONF", "/etc/fakesvc/app.conf")
SLOW = float(os.environ.get("E2E_SLOW", "0.8"))
USER, PASSWORD = "admin", "correct-horse-1"

pytestmark = pytest.mark.skipif(not (KEY_FILE and CODE), reason="set VPSMON_E2E_KEY and VPSMON_E2E_CODE (see run_ui_e2e.sh)")


# ---------- helpers ----------

@pytest.fixture(scope="module")
def d():
    o = webdriver.ChromeOptions()
    if os.environ.get("E2E_HEADLESS") == "1":
        o.add_argument("--headless=new")
    for a in ("--no-sandbox", "--disable-dev-shm-usage", "--window-position=0,0", "--window-size=1440,900",
              "--no-first-run", "--disable-infobars", "--hide-scrollbars", "--force-device-scale-factor=1"):
        o.add_argument(a)
    o.add_experimental_option("excludeSwitches", ["enable-automation"])
    o.add_experimental_option("prefs", {"credentials_enable_service": False, "profile.password_manager_enabled": False,
                                        "profile.password_manager_leak_detection": False})
    o.add_argument("--disable-features=PasswordManagerOnboarding,PasswordLeakDetection,AutofillServerCommunication")
    o.add_argument("--password-store=basic")
    if os.environ.get("CHROME_BIN"):
        o.binary_location = os.environ["CHROME_BIN"]
    drv = os.environ.get("CHROMEDRIVER")
    # --disable-build-check: lets a slightly older chromedriver drive a newer Chrome
    svc = Service(drv, service_args=["--disable-build-check"]) if drv else Service(service_args=["--disable-build-check"])
    driver = webdriver.Chrome(service=svc, options=o)
    driver.set_window_rect(0, 0, 1440, 900)
    yield driver
    driver.quit()


CAPTION_JS = """
let c = document.getElementById('e2e-caption');
if (!c) { c = document.createElement('div'); c.id = 'e2e-caption'; document.documentElement.appendChild(c);
  Object.assign(c.style, {position:'fixed', left:'0', right:'0', bottom:'0', zIndex:2147483647, padding:'10px 18px',
    background:'rgba(17,24,39,.92)', color:'#fff', font:'600 17px/1.35 system-ui, sans-serif', pointerEvents:'none'}); }
c.innerHTML = arguments[0];
"""


def say(d, step: str, text: str = "") -> None:
    """Caption at the bottom of the screen, for the video."""
    print(f"[e2e] {step}: {text}")
    d.execute_script(CAPTION_JS, f"<span style='color:#93c5fd'>{step}</span>" + (f" &nbsp;{text}" if text else ""))
    time.sleep(SLOW)


def wait(d, timeout: float = 20):
    return WebDriverWait(d, timeout, ignored_exceptions=(StaleElementReferenceException,))


def wait_text(d, text: str, timeout: float = 20, within: str = "body") -> None:
    wait(d, timeout).until(lambda x: text in x.find_element(By.CSS_SELECTOR, within).text,
                           f"text {text!r} not shown")


def el(d, css: str, timeout: float = 20):
    return wait(d, timeout).until(EC.visibility_of_element_located((By.CSS_SELECTOR, css)))


def xp(d, xpath: str, timeout: float = 20):
    return wait(d, timeout).until(EC.visibility_of_element_located((By.XPATH, xpath)))


def flash(d, e) -> None:
    d.execute_script("arguments[0].scrollIntoView({block:'center'});"
                     "arguments[0].style.outline='3px solid #f59e0b'; arguments[0].style.outlineOffset='2px';", e)
    time.sleep(SLOW / 2)


def unflash(d, e) -> None:
    try:
        d.execute_script("arguments[0].style.outline=''; arguments[0].style.outlineOffset='';", e)
    except Exception:
        pass  # element already gone (page changed)


def click(d, e) -> None:
    flash(d, e)
    wait(d).until(lambda _: e.is_enabled())
    e.click()
    unflash(d, e)
    time.sleep(SLOW / 2)


def button(d, label: str, timeout: float = 20):
    return wait(d, timeout).until(EC.element_to_be_clickable(
        (By.XPATH, f"//button[normalize-space(.)={label!r} and not(@disabled)]")))


def press(d, label: str, timeout: float = 20) -> None:
    click(d, button(d, label, timeout))


def type_in(d, e, text: str, clear: bool = True, per_char: bool = True) -> None:
    flash(d, e)
    if clear:
        e.send_keys(Keys.CONTROL, "a")
        e.send_keys(Keys.DELETE)
    if per_char and len(text) < 60 and "\n" not in text:
        for ch in text:
            e.send_keys(ch)
            time.sleep(0.02)
    else:
        e.send_keys(text)
    unflash(d, e)
    time.sleep(SLOW / 3)


def field(d, label: str):
    """The input/textarea of a Field with this label (works for Fields without htmlFor)."""
    return xp(d, f"//label[normalize-space(.)={label!r} or starts-with(normalize-space(.), {label + ' '!r})]"
                 f"/following::*[self::input or self::textarea][1]")


def nav(d, label: str) -> None:
    click(d, xp(d, f"//nav//a[normalize-space(.)={label!r}]"))


def on_vps(cmd: str) -> str:
    """Run a command on the fake VPS over real SSH, to check what really happened on the server."""
    r = subprocess.run(["ssh", "-i", KEY_FILE, "-p", "2222", "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes",
                        "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "monitor@127.0.0.1", cmd],
                       capture_output=True, text=True, timeout=30)
    return r.stdout


# ---------- the test, in order ----------

def test_01_setup_wizard(d):
    original = on_vps(f"cat {CONF}")
    assert "log_request_time" not in original
    d.get(BASE)
    say(d, "Setup wizard", "first visit opens the wizard")
    wait_text(d, "VPS Monitor setup")
    assert httpx.get(BASE + "/api/vps").status_code == 409  # API closed until setup is done

    say(d, "1/12 Admin account")
    type_in(d, el(d, "#s-user"), USER)
    type_in(d, el(d, "#s-pass"), "short")
    type_in(d, el(d, "#s-pass2"), "short")
    press(d, "Next")
    wait_text(d, "at least 10 characters")
    say(d, "1/12 Admin account", "validation: short password refused")
    type_in(d, el(d, "#s-pass"), PASSWORD)
    type_in(d, el(d, "#s-pass2"), PASSWORD)
    press(d, "Next")

    say(d, "2/12 Codebase", CODE)
    type_in(d, el(d, "#s-code"), CODE)
    press(d, "Next")

    say(d, "3/12 Servers", "name, IP, port, SSH user, notes, private key")
    type_in(d, el(d, "input[placeholder='vps-1']"), "vps-1")
    type_in(d, el(d, "input[placeholder='1.2.3.4']"), "127.0.0.1")
    type_in(d, field(d, "Port"), "2222")
    type_in(d, el(d, "input[placeholder='monitor']"), "monitor")
    type_in(d, el(d, "input[placeholder='db server']"), "test box")
    type_in(d, el(d, "textarea[placeholder^='-----BEGIN']"), open(KEY_FILE).read(), per_char=False)
    press(d, "Test connection")
    wait_text(d, "Docker access", 30)
    assert "OK" in el(d, ".test-result .text-ok").text
    say(d, "3/12 Servers", "SSH test passed (real SSH to the VPS)")
    press(d, "Next")

    say(d, "4/12 LLM", "any model through LiteLLM (here: scripted mock)")
    type_in(d, el(d, "#s-model"), "openai/mock")
    type_in(d, el(d, "#s-llmkey"), "x")
    type_in(d, el(d, "#s-llmbase"), "http://127.0.0.1:9101/v1")
    press(d, "Test")
    wait(d, 30).until(lambda x: x.find_elements(By.CSS_SELECTOR, ".text-ok"))
    say(d, "4/12 LLM", "LLM test passed")
    press(d, "Next")

    say(d, "5/12 Limits", "max tokens per investigation / for graph and summaries")
    press(d, "Next")

    say(d, "6/12 Prometheus")
    type_in(d, el(d, "#s-prom"), "http://127.0.0.1:9103")
    press(d, "Test")
    wait_text(d, "1 targets")
    press(d, "Next")

    say(d, "7/12 Brave Search", "optional, left empty")
    press(d, "Next")

    say(d, "8/12 Jev", "the safety judge, called by URL")
    type_in(d, el(d, "#s-jev"), "http://127.0.0.1:9102")
    press(d, "Test")
    wait_text(d, "mock-jev")
    press(d, "Next")

    say(d, "9/12 Folders to skip")
    press(d, "Next")
    say(d, "10/12 Read commands")
    press(d, "Next")

    say(d, "11/12 Access mode", "read and write: config log changes are applied by the write flow")
    click(d, xp(d, "(//input[@name='access_mode'])[2]/ancestor::label[1]"))
    press(d, "Next")
    wait_text(d, "Tick the box")
    click(d, xp(d, "//label[contains(@class,'check')][contains(., 'without my approval')]"))
    press(d, "Next")

    say(d, "12/12 Review")
    wait_text(d, "Read and write mode is on")
    assert "127.0.0.1:2222" in d.find_element(By.TAG_NAME, "body").text
    time.sleep(SLOW)
    press(d, "Finish setup")
    xp(d, "//nav//a[normalize-space(.)='Servers']", 30)
    say(d, "Setup done", "logged in as admin; config written, secrets encrypted")


def test_02_secrets_not_in_config():
    etc = os.environ.get("VPSMON_ETC")
    if not etc:
        pytest.skip("VPSMON_ETC not set")
    cfg = open(os.path.join(etc, "config.yaml")).read()
    key_line = open(KEY_FILE).read().strip().splitlines()[1]
    assert key_line not in cfg and "PRIVATE KEY" not in cfg
    assert "vps-1" in cfg and "read_write" in cfg


def test_03_login_guard():
    assert httpx.get(BASE + "/api/vps").status_code == 401   # no cookie -> refused
    assert httpx.post(BASE + "/mcp", json={}).status_code == 401


def test_04_full_build(d):
    say(d, "Servers page", "VPS status")
    wait_text(d, "vps-1")
    nav(d, "Agent runs")
    say(d, "Agent runs", "start the first full build")
    press(d, "Start full build")
    wait(d).until(lambda x: "/runs/" in x.current_url)
    say(d, "Memory agent running", "live progress: tool calls, tokens used")
    wait_text(d, "graph_upsert_node", 60)
    say(d, "Memory agent running", "reads code, runs allowlisted SSH reads; 'cat /var/log/syslog' is REFUSED")
    wait_text(d, "suggest_config_log", 60)
    say(d, "Write flow", "parser → dry run → Jev → backup → apply → test → 30 s health check")
    wait_text(d, "run finished", 120)
    say(d, "Build done", "graph, summaries and log suggestions saved")
    errs = d.find_elements(By.CSS_SELECTOR, "details.ev-result-error > summary")
    assert len(errs) == 1, "exactly one refused tool call expected (reading /var/log/syslog)"
    click(d, errs[0])
    wait_text(d, "REFUSED", within="details.ev-result-error")
    say(d, "Safety", "the agent tried to read log contents: refused by the read-only allowlist")
    time.sleep(SLOW)
    applied = xp(d, "//details[contains(@class,'ev-result')][.//summary[contains(., 'suggest_config_log')]]/summary")
    click(d, applied)
    wait_text(d, "APPLIED")
    say(d, "Write flow result", "Suggestion 1: APPLIED. Test and health check passed.")
    assert "log_request_time = on" in on_vps(f"cat {CONF}")


def test_05_graph(d):
    nav(d, "Graph")
    say(d, "Graph browser", "Level 1: hosts, processes, services")
    wait_text(d, "api")
    wait(d).until(lambda x: x.find_elements(By.CSS_SELECTOR, "canvas"))
    time.sleep(SLOW * 2)
    d.get(BASE + "/graph/service/api")
    say(d, "Graph browser", "Level 2 of service api: route, table, log_source")
    wait_text(d, "GET /orders")
    time.sleep(SLOW * 2)


def test_06_summaries(d):
    nav(d, "Summaries")
    say(d, "Summaries", "system.md and service summaries")
    wait_text(d, "One server (vps-1) runs the api service.")
    time.sleep(SLOW)


def test_07_log_suggestions(d):
    nav(d, "Log suggestions")
    say(d, "Log suggestions", "a config log (applied) and a code patch (for the developer)")
    wait_text(d, "Log request duration")
    wait_text(d, "Log order fetches")
    click(d, xp(d, "//td[contains(., 'Log request duration')]"))
    wait_text(d, "+log_request_time = on")
    flash(d, xp(d, "//*[contains(text(), '+log_request_time = on')]"))
    say(d, "Config suggestion", "exact diff from the dry run and the Jev scores")
    time.sleep(SLOW)
    d.back()
    click(d, xp(d, "//td[contains(., 'Log order fetches')]"))
    wait_text(d, "Download .patch")
    wait_text(d, 'log.info("orders fetched"')
    say(d, "Code suggestion", "git patch, checked by Jev, never run on servers")
    time.sleep(SLOW)


def test_08_activity_and_undo(d):
    nav(d, "Activity")
    say(d, "Activity log", "every change, with Undo")
    wait_text(d, "/etc/fakesvc/app.conf")
    click(d, xp(d, "//td[contains(., 'app.conf')]"))
    press(d, "Undo")
    say(d, "Undo", "confirm")
    click(d, xp(d, "//div[@role='dialog']//button[normalize-space(.)='Undo change']"))
    wait_text(d, "Undo output", 60)
    flash(d, xp(d, "//*[normalize-space(.)='Undo output']"))
    say(d, "Undone", "the backup was restored on the server")
    assert "log_request_time" not in on_vps(f"cat {CONF}")
    nav(d, "Log suggestions")
    wait_text(d, "undone")


def test_09_mcp_token(d):
    nav(d, "Settings")
    say(d, "Settings", "users, MCP tokens")
    d.execute_script("document.getElementById('mcp').scrollIntoView({block:'start'})")
    time.sleep(SLOW)
    name = xp(d, "//section[@id='mcp']//label[normalize-space(.)='Name']/following::input[1]")
    type_in(d, name, "e2e agent")
    press(d, "Create token")
    tok = el(d, ".modal code.token").text
    assert tok.startswith("vpsm_")
    say(d, "MCP token created", "shown once")
    h = {"Authorization": f"Bearer {tok}", "Accept": "application/json, text/event-stream"}
    m = httpx.post(BASE + "/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "list_changes", "arguments": {}}}, timeout=30).json()
    text = m["result"]["content"][0]["text"]
    assert "[undone]" in text
    a = httpx.post(BASE + "/mcp", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "approve_continue", "arguments": {"run_id": 1, "extra_tokens": 10}}}, timeout=30).json()
    assert "REFUSED" in a["result"]["content"][0]["text"]
    say(d, "MCP", f"list_changes → {text[:70]}… ; approve_continue → REFUSED (off for this token)")
    click(d, xp(d, "//div[@role='dialog']//button[normalize-space(.)='Done']"))


def test_10_logout_login(d):
    press(d, "Log out")
    say(d, "Logged out", "wrong password is refused")
    type_in(d, el(d, "input[autocomplete='username']"), USER)
    pw = el(d, "input[type='password']")
    type_in(d, pw, "wrong-password")
    pw.send_keys(Keys.ENTER)
    wait(d).until(lambda x: x.find_elements(By.CSS_SELECTOR, ".alert, .text-bad, .error"))
    type_in(d, pw, PASSWORD)
    pw.send_keys(Keys.ENTER)
    xp(d, "//nav//a[normalize-space(.)='Servers']")
    say(d, "Logged in again")


def test_11_investigation(d):
    nav(d, "Investigations")
    say(d, "Investigations", "ask the monitoring agent to look into a problem (it only reads)")
    press(d, "New investigation")
    type_in(d, el(d, "#inv-q"), "Why does /orders return 500 since 10:02?")
    say(d, "Max tokens", "pre-filled from Settings")
    press(d, "Start")
    wait_text(d, "running", 20)
    say(d, "Running", "live events: memory, metrics, logs over SSH")
    wait_text(d, "Root cause found", 90)
    body = d.find_element(By.CSS_SELECTOR, "body").text
    assert "database pool exhausted" in body and "86%" in body
    for sec in ("Summary", "Evidence", "Recommendation"):
        e = xp(d, f"//h2[normalize-space(.)={sec!r}] | //h3[normalize-space(.)={sec!r}]")
        flash(d, e)
        say(d, sec)
        unflash(d, e)
    click(d, xp(d, "//details[contains(@class,'ev-result-error')]/summary"))
    wait_text(d, "REFUSED", 10)
    say(d, "Private stays private", "cat /etc/shadow was refused; the app log was read")
    e = xp(d, "//h2[normalize-space(.)='Is this report wrong?']")
    flash(d, e)
    box = xp(d, "//div[contains(@class,'memory-list')]//label[1]/input")
    click(d, box)
    type_in(d, el(d, "#fb-comment"), "Pool is fine; the DB host was down")
    press(d, "Send feedback")
    wait_text(d, "Your feedback", 20)
    say(d, "Feedback saved", "the ticked memory entry is flagged for re-checking")


def test_12_alertmanager(d):
    nav(d, "Settings")
    d.execute_script("document.getElementById('alertmanager').scrollIntoView({block:'start'})")
    say(d, "Alertmanager", "make a token and paste the snippet into Alertmanager")
    press(d, "Create new token")
    tok = el(d, "#alertmanager code.token").text
    assert tok.startswith("vpsa_")
    say(d, "Alert token", "shown once; the YAML below uses it")
    alert = {"groupKey": "{}:{alertname=\"HighErrorRate\"}", "status": "firing", "alerts": [{
        "status": "firing", "labels": {"alertname": "HighErrorRate", "job": "api", "severity": "page"},
        "annotations": {"summary": "5xx rate above 5% on /orders"}, "startsAt": "2026-11-27T10:03:00Z",
        "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "e2e-1"}]}
    assert httpx.post(BASE + "/api/alertmanager", json=alert, timeout=30).status_code == 401
    r = httpx.post(BASE + "/api/alertmanager", json=alert, headers={"Authorization": f"Bearer {tok}"}, timeout=30).json()
    assert r["new_alerts"] == 1 and r["investigation_id"]
    nav(d, "Investigations")
    say(d, "Alert received", "Alertmanager started an investigation by itself")
    row = xp(d, "//tr[contains(., 'Alertmanager')]", 20)
    click(d, row)
    wait_text(d, "HighErrorRate", 20)
    wait_text(d, "Root cause found", 90)
    e = xp(d, "//h2[normalize-space(.)='Alerts'] | //h3[normalize-space(.)='Alerts']")
    flash(d, e)
    say(d, "Report done", "the alert is attached to the report")


def test_13_cheatsheet_and_mcp(d):
    nav(d, "Cheatsheet")
    wait_text(d, "Orders API: pool timeouts", 20)
    say(d, "Cheatsheet", "notes the agent saved for next time; people can edit them")
    click(d, button(d, "Edit"))
    t = el(d, "#note-title")
    type_in(d, t, " (checked)", clear=False)
    press(d, "Save")
    wait_text(d, "Orders API: pool timeouts (checked)", 20)
    tok = httpx.post(BASE + "/api/auth/login", json={"username": USER, "password": PASSWORD}, timeout=30)
    c = httpx.Client(base_url=BASE, cookies=tok.cookies, timeout=30)
    mt = c.post("/api/mcp-tokens", json={"name": "reports"}).json()["token"]
    h = {"Authorization": f"Bearer {mt}", "Accept": "application/json, text/event-stream"}
    m = httpx.post(BASE + "/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "list_reports", "arguments": {}}}, timeout=30).json()
    text = m["result"]["content"][0]["text"]
    assert "Root cause found" in text
    say(d, "MCP list_reports", text.splitlines()[0][:90])
    say(d, "E2E passed", "setup → build → suggestions → write → undo → MCP → investigations → alerts → cheatsheet")
    time.sleep(SLOW * 3)

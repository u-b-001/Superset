"""
Capture documentation screenshots with a headless Chrome browser.

    python docs/tools/capture_screenshots.py                # prompts for a Superset login
    python docs/tools/capture_screenshots.py --login-only   # sign-in page only, no account needed

Credentials are read from SUPERSET_DOCS_USER / SUPERSET_DOCS_PASSWORD, or prompted for.
They are never written to disk. Use an account that is allowed to view both dashboards.

Every captured image replaces its "<!-- SCREENSHOT:name | caption -->" marker in docs/*.md.
Requires Chrome and the "selenium" package (pip install selenium).
"""

import argparse
import getpass
import os
import re
import sys
import time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

DOCS = Path(__file__).resolve().parent.parent
IMAGES = DOCS / "images"
ERROR_TEXT = ("DB engine Error", "Unexpected error", "Data error", "Network error", "Invalid decryption")
# Aggregate questions only, so that no personal records appear in the documentation.
QUESTION = "How many schools are onboarded?"
BLOCKED_QUESTION = "Please delete all employee records"


def open_browser(width, height):
    options = webdriver.ChromeOptions()
    for arg in ("--headless=new", "--hide-scrollbars", f"--window-size={width},{height}"):
        options.add_argument(arg)
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(120)
    return driver


def wait_until_loaded(driver, timeout=120):
    """Wait until the page has content and no loading spinner is visible."""
    time.sleep(5)
    end = time.time() + timeout
    while time.time() < end:
        spinners = driver.find_elements(By.CSS_SELECTOR, ".loading, [data-test='loading-indicator']")
        if not any(s.is_displayed() for s in spinners):
            time.sleep(3)  # chart animations
            return True
        time.sleep(1)
    return False


def save(driver, name):
    IMAGES.mkdir(exist_ok=True)
    path = IMAGES / f"{name}.png"
    driver.save_screenshot(str(path))
    print(f"  saved {path.relative_to(DOCS)}")


def capture_page(driver, url, name, size):
    driver.set_window_size(*size)
    driver.get(url)
    if not wait_until_loaded(driver):
        print(f"  [skip] {name}: still loading after the timeout")
        return False
    if "/login" in driver.current_url:
        print(f"  [skip] {name}: the page requires a login")
        return False
    body = driver.find_element(By.TAG_NAME, "body").text
    errors = [e for e in ERROR_TEXT if e.lower() in body.lower()]
    if errors:
        print(f"  [skip] {name}: the page shows an error ({', '.join(errors)})")
        return False
    save(driver, name)
    return True


def login(driver, base, user, password):
    driver.get(f"{base}/login/")
    WebDriverWait(driver, 60).until(lambda d: d.find_elements(By.CSS_SELECTOR, "input[type='password']"))
    driver.find_element(By.CSS_SELECTOR, "input#username, input[name='username']").send_keys(user)
    driver.find_element(By.CSS_SELECTOR, "input[type='password']").send_keys(password)
    driver.find_element(By.CSS_SELECTOR, "button[type='submit'], input[type='submit']").click()
    try:
        WebDriverWait(driver, 30).until(lambda d: "/login" not in d.current_url)
    except Exception:
        sys.exit("Login failed. Check the username and password.")


def click(driver, element_id):
    """Click through the page itself, so overlapping elements cannot intercept it."""
    driver.execute_script("arguments[0].click()", driver.find_element(By.ID, element_id))


def open_panel(driver, timeout=30):
    """Open the assistant and wait until its input is usable."""
    end = time.time() + timeout
    while time.time() < end:
        if driver.find_elements(By.ID, "sx-ai-input"):
            if driver.find_element(By.ID, "sx-ai-input").is_displayed():
                return
            click(driver, "sx-ai-button")
        time.sleep(1)
    raise RuntimeError("the assistant panel did not open")


def attempt(name, done, action):
    """Run one capture step. A failure is reported and does not stop the others."""
    try:
        if action() is not False:
            done.add(name)
    except Exception as error:
        print(f"  [failed] {name}: {type(error).__name__}: {str(error).splitlines()[0]}")


def ask(driver, question, name, timeout=120):
    """Ask one question in the assistant and capture the answer."""
    count = len(driver.find_elements(By.CSS_SELECTOR, "#sx-ai-messages .sx-msg"))
    driver.execute_script("arguments[0].value = arguments[1]", driver.find_element(By.ID, "sx-ai-input"), question)
    click(driver, "sx-ai-send")
    end = time.time() + timeout
    while time.time() < end:
        done = driver.find_element(By.ID, "sx-ai-send").is_enabled()
        if done and len(driver.find_elements(By.CSS_SELECTOR, "#sx-ai-messages .sx-msg")) >= count + 2:
            time.sleep(2)
            save(driver, name)
            return True
        time.sleep(0.5)
    print(f"  [skip] {name}: no answer within {timeout}s")
    return False


def insert_images(names):
    """Replace the markers of captured images in the chapters."""
    for md in sorted(DOCS.glob("*.md")):
        text = md.read_text(encoding="utf-8")
        new = re.sub(
            r"<!-- SCREENSHOT:([\w-]+) \| (.+?) -->",
            lambda m: f"![{m[2]}](images/{m[1]}.png)\n\n*{m[2]}*" if m[1] in names else m[0],
            text,
        )
        if new != text:
            md.write_text(new, encoding="utf-8", newline="\n")
            print(f"  updated {md.name}")


def main():
    parser = argparse.ArgumentParser(description="Capture documentation screenshots")
    parser.add_argument("--base-url", default="http://127.0.0.1:5000")
    parser.add_argument("--login-only", action="store_true")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    done = set()

    user = password = ""
    if not args.login_only:
        user = os.environ.get("SUPERSET_DOCS_USER") or input("Superset username: ")
        password = os.environ.get("SUPERSET_DOCS_PASSWORD") or getpass.getpass("Superset password: ")

    driver = open_browser(1600, 1000)
    try:
        driver.get(f"{base}/login/")
        WebDriverWait(driver, 60).until(lambda d: d.find_elements(By.CSS_SELECTOR, "input[type='password']"))
        time.sleep(2)
        save(driver, "login")
        done.add("login")

        if not args.login_only:
            login(driver, base, user, password)
            pages = [
                ("employee-dashboard", f"{base}/superset/dashboard/1/?standalone=1", (1600, 2600)),
                ("school-dashboard", f"{base}/superset/dashboard/2/?standalone=1", (1600, 2200)),
            ]
            for name, url, size in pages:
                if capture_page(driver, url, name, size):
                    done.add(name)

            if capture_page(driver, f"{base}/superset/dashboard/2/", "navigation", (1600, 1000)):
                done.add("navigation")
                attempt("assistant-answer", done, lambda: (open_panel(driver), ask(driver, QUESTION, "assistant-answer"))[1])
                attempt("assistant-blocked", done, lambda: ask(driver, BLOCKED_QUESTION, "assistant-blocked"))
                attempt("activity-log", done, lambda: (click(driver, "sx-tab-logs"), time.sleep(2),
                                                       save(driver, "activity-log")))
    finally:
        driver.quit()
        insert_images(done)
    print(f"Captured {len(done)} image(s): {', '.join(sorted(done))}")


if __name__ == "__main__":
    main()

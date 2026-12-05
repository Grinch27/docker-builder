#!/usr/bin/env python3
# Requirements: use AdGuard VPN CLI 1.8.x device-code web authentication.
# Unknowns: account MFA/CAPTCHA policy and hosted auth-page selectors.
# Follow-up: refine selectors only from non-sensitive runtime evidence; never persist browser state.
# Risk: the device URL is a temporary credential; read from stdin and never print it.
# Verification: input guards, Python syntax, then the real GitHub Actions login flow.

import os
import re
import sys
import tempfile
from urllib.parse import parse_qs, urlparse


def valid_device_url(value):
    parsed = urlparse(value)
    code = parse_qs(parsed.query).get("user_code", [""])[0]
    return (
        parsed.scheme == "https"
        and parsed.netloc == "auth.adguard.io"
        and parsed.path == "/device_code"
        and bool(re.fullmatch(r"[A-Za-z0-9-]+", code))
    )


def main():
    device_url = sys.stdin.readline().strip()
    if not valid_device_url(device_url):
        print("AdGuard browser authentication failed: invalid-device-url", file=sys.stderr)
        return 2

    username = os.environ.get("APP_ADGUARDVPN_CLI_USERNAME", "")
    password = os.environ.get("APP_ADGUARDVPN_CLI_PASSWORD", "")
    if not username or not password:
        print("AdGuard browser authentication failed: missing-credentials", file=sys.stderr)
        return 2

    try:
        from selenium import webdriver
        from selenium.common.exceptions import TimeoutException, WebDriverException
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.support.ui import WebDriverWait
    except ImportError:
        print("AdGuard browser authentication failed: selenium-unavailable", file=sys.stderr)
        return 2

    email_selectors = (
        "input[type='email']",
        "input[autocomplete='username']",
        "input[name*='email' i]",
        "input[name*='login' i]",
        "input[placeholder*='email' i]",
    )
    password_selectors = ("input[type='password']", "input[autocomplete='current-password']")
    otp_selectors = (
        "input[autocomplete='one-time-code']",
        "input[name*='otp' i]",
        "input[id*='otp' i]",
    )

    profile = tempfile.TemporaryDirectory(prefix="adguard-auth-")
    driver = None
    try:
        options = Options()
        for argument in (
            "--headless=new",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-logging",
            "--incognito",
        ):
            options.add_argument(argument)
        options.add_argument(f"--user-data-dir={profile.name}")
        driver = webdriver.Chrome(service=Service(log_output=os.devnull), options=options)
        driver.set_page_load_timeout(60)
        driver.get(device_url)
        wait = WebDriverWait(driver, 60)

        def visible(selectors):
            for selector in selectors:
                for element in driver.find_elements(By.CSS_SELECTOR, selector):
                    if element.is_displayed() and element.is_enabled():
                        return element
            return None

        def button(pattern):
            matcher = re.compile(pattern, re.IGNORECASE)
            for element in driver.find_elements(
                By.CSS_SELECTOR, "button, input[type='submit'], [role='button']"
            ):
                label = (
                    element.text
                    or element.get_attribute("aria-label")
                    or element.get_attribute("value")
                    or ""
                )
                if element.is_displayed() and element.is_enabled() and matcher.search(label):
                    return element
            return None

        def state():
            try:
                body = driver.find_element(By.TAG_NAME, "body").text.lower()
            except WebDriverException:
                body = ""
            if re.search(r"captcha|verify you are human|robot check", body):
                return "captcha", None
            if visible(otp_selectors):
                return "two-factor", None
            approval = button(r"authorize|approve|allow|confirm device")
            if approval:
                return "approval", approval
            email_present = visible(email_selectors)
            password_present = visible(password_selectors)
            if email_present is None and password_present is None:
                password_option = button(r"use password|password")
                if password_option:
                    return "password-choice", password_option
                if re.search(
                    r"two.factor|two factor|one.time code|authenticator|security code|verification code",
                    body,
                ):
                    return "two-factor", None
            if re.search(
                r"incorrect password|invalid password|wrong password|invalid credentials|email or password",
                body,
            ):
                return "credentials-rejected", None
            if re.search(
                r"device authorized|authorization successful|successfully logged in|you can close this page",
                body,
            ):
                return "success", None
            return "pending", None

        current_state, control = state()
        if current_state == "password-choice":
            control.click()
            wait.until(lambda _: visible(email_selectors) or visible(password_selectors))
            current_state, control = state()
        if current_state == "approval":
            control.click()
            print("AdGuard device authorization submitted.")
            return 0
        if current_state == "success":
            print("AdGuard device authorization already completed.")
            return 0
        if current_state in ("captcha", "two-factor", "credentials-rejected"):
            print(f"AdGuard browser authentication failed: {current_state}", file=sys.stderr)
            return 1

        email = visible(email_selectors)
        password_input = visible(password_selectors)
        if email is None and password_input is None:
            open_login = button(r"email|sign in|log in|continue")
            if open_login:
                open_login.click()
            email = wait.until(lambda _: visible(email_selectors))
        if email is not None:
            email.clear()
            email.send_keys(username)

        password_input = password_input or visible(password_selectors)
        if password_input is None:
            password_option = button(r"use password|password")
            if password_option:
                password_option.click()
            else:
                submit = visible(("button[type='submit']", "input[type='submit']")) or button(
                    r"continue|next|sign in|log in"
                )
                if submit:
                    submit.click()
            password_input = wait.until(
                lambda _: visible(password_selectors)
                or state()[0] in ("captcha", "two-factor", "credentials-rejected")
            )

        if not hasattr(password_input, "send_keys"):
            current_state, _ = state()
            print(f"AdGuard browser authentication failed: {current_state}", file=sys.stderr)
            return 1

        password_input.clear()
        password_input.send_keys(password)
        submit = visible(("button[type='submit']", "input[type='submit']")) or button(
            r"sign in|log in|continue|next"
        )
        if submit:
            submit.click()
        else:
            password_input.send_keys(Keys.RETURN)

        def non_pending(_):
            result, control = state()
            return (result, control) if result != "pending" else False

        current_state, approval = wait.until(non_pending)
        if current_state == "approval":
            approval.click()
            print("AdGuard device authorization submitted.")
            return 0
        if current_state == "success":
            print("AdGuard device authorization completed.")
            return 0

        print(f"AdGuard browser authentication failed: {current_state}", file=sys.stderr)
        return 1

    except TimeoutException:
        print("AdGuard browser authentication failed: flow-timeout", file=sys.stderr)
        return 1
    except WebDriverException:
        print("AdGuard browser authentication failed: browser-unavailable", file=sys.stderr)
        return 1
    finally:
        if driver is not None:
            try:
                driver.quit()
            except WebDriverException:
                pass
        profile.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())

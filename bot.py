#!/usr/bin/env python3
"""Scheduled Zoom web-client attendee, driven by Playwright.

Meeting URLs and passcodes are read only from ZOOM_MEETINGS_JSON or a local
JSON config file. The bot does not save or upload meeting screenshots.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
except ImportError:  # Allows config/tests to run without installing the browser package.
    sync_playwright = None
    PlaywrightTimeoutError = TimeoutError

DAY_NAMES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
DEFAULT_DAYS = ["mon", "tue", "wed", "thu", "fri"]
MAX_DURATION_MIN = 340
BROWSER_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
]


def decode_config(raw: str) -> dict | None:
    """Decode a JSON or base64-encoded JSON Actions secret."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw[0] not in "{[":
        raw = base64.b64decode(raw, validate=True).decode("utf-8")
    data = json.loads(raw)
    if isinstance(data, list):
        data = {"meetings": data}
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a JSON object or meetings array.")
    return data


def load_config(config_path: str | None = None, *, use_secret: bool = True) -> dict | None:
    if use_secret:
        secret = decode_config(os.environ.get("ZOOM_MEETINGS_JSON", ""))
        if secret is not None:
            return secret
    if config_path:
        with open(config_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            data = {"meetings": data}
        if not isinstance(data, dict):
            raise ValueError("Config file must contain a JSON object.")
        return data
    return None


def validate_config(config: dict) -> None:
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a JSON object.")
    timezone_name = config.get("timezone", "Europe/Kyiv")
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, TypeError):
        raise ValueError(f"Unknown IANA timezone: {timezone_name!r}") from None

    defaults = config.get("defaults") or {}
    meetings = config.get("meetings")
    if not isinstance(meetings, list) or not meetings:
        raise ValueError("Configuration must contain a non-empty 'meetings' array.")

    for index, meeting in enumerate(meetings, start=1):
        if not isinstance(meeting, dict):
            raise ValueError(f"Meeting #{index} must be a JSON object.")
        if not str(meeting.get("name", "")).strip():
            raise ValueError(f"Meeting #{index} is missing 'name'.")
        if not meeting.get("zoom_url") and not meeting.get("meeting_id"):
            raise ValueError(f"Meeting {meeting['name']!r} needs zoom_url or meeting_id.")
        start = str(meeting.get("start", "")).strip()
        if not (re.fullmatch(r"\d{2}:\d{2}", start) or
                re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", start)):
            raise ValueError(
                f"Meeting {meeting['name']!r}: start must be HH:MM or YYYY-MM-DD HH:MM."
            )
        try:
            datetime.strptime(start, "%H:%M") if len(start) == 5 else \
                datetime.strptime(start, "%Y-%m-%d %H:%M")
        except ValueError:
            raise ValueError(f"Meeting {meeting['name']!r} has an invalid start time.") from None

        duration = int(meeting.get("duration_min", defaults.get("duration_min", 60)))
        if not 1 <= duration <= MAX_DURATION_MIN:
            raise ValueError(f"Meeting {meeting['name']!r}: duration_min must be 1–{MAX_DURATION_MIN}.")

        days = meeting.get("days", defaults.get("days", DEFAULT_DAYS))
        if not isinstance(days, list) or not days:
            raise ValueError(f"Meeting {meeting['name']!r}: days must be a non-empty array.")
        unknown_days = [day for day in days if str(day).lower() not in DAY_NAMES]
        if unknown_days:
            raise ValueError(f"Meeting {meeting['name']!r}: unknown day(s): {unknown_days}.")


def meeting_start(meeting: dict, timezone: ZoneInfo, now: datetime) -> datetime:
    """Resolve daily HH:MM or a one-off YYYY-MM-DD HH:MM schedule."""
    value = str(meeting["start"]).strip()
    if len(value) > 5:
        return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=timezone)
    hour, minute = map(int, value.split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate < now - timedelta(minutes=30):
        candidate += timedelta(days=1)
    return candidate


def meeting_is_due(meeting: dict, config: dict, now: datetime) -> bool:
    timezone = ZoneInfo(config.get("timezone", "Europe/Kyiv"))
    local_now = now.astimezone(timezone) if now.tzinfo else now.replace(tzinfo=timezone)
    defaults = config.get("defaults") or {}

    value = str(meeting["start"]).strip()
    if len(value) > 5:
        start = meeting_start(meeting, timezone, local_now)
        if local_now.date() != start.date():
            return False
    else:
        allowed_days = meeting.get("days", defaults.get("days", DEFAULT_DAYS))
        allowed_weekdays = {DAY_NAMES[str(day).lower()] for day in allowed_days}
        if local_now.weekday() not in allowed_weekdays:
            return False
        hour, minute = map(int, value.split(":"))
        # Compare with today's occurrence only. Do not roll a recently missed
        # meeting to tomorrow; the configured grace window is the sole late window.
        start = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    lead = int(meeting.get("join_lead_min", defaults.get("join_lead_min", 5)))
    grace = int(meeting.get("join_grace_min", defaults.get("join_grace_min", 20)))
    minute_now = local_now.replace(second=0, microsecond=0)
    return start - timedelta(minutes=lead) <= minute_now <= start + timedelta(minutes=grace)


def build_join_url(meeting: dict) -> str:
    """Normalize standard Zoom invite URLs to the browser join endpoint."""
    invite = str(meeting.get("zoom_url", "")).strip()
    if invite:
        match = re.search(r"/(?:j|wc/join)/(\d+)", invite)
        if not match:
            return invite
        meeting_id = match.group(1)
        passcode = parse_qs(urlsplit(invite).query).get("pwd", [""])[0]
    else:
        meeting_id = str(meeting.get("meeting_id", "")).strip()
        passcode = str(meeting.get("passcode", "")).strip()
    if not meeting_id:
        raise ValueError("Meeting needs a Zoom invite URL or meeting_id.")
    base = f"https://app.zoom.us/wc/join/{meeting_id}"
    return f"{base}?pwd={passcode}" if passcode else base


def _visible(locator) -> bool:
    try:
        return locator.count() > 0 and locator.first.is_visible()
    except Exception:
        return False


def _click_text(page, labels: list[str]) -> bool:
    for label in labels:
        try:
            locator = page.get_by_text(label, exact=True)
            if _visible(locator):
                locator.first.click(timeout=2500)
                return True
        except Exception:
            continue
    return False


def wait_for_name_form(page, timeout_seconds: int = 120) -> bool:
    selectors = (
        "#input-for-name",
        "#inputname",
        "input[placeholder*='name' i]",
    )
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        for selector in selectors:
            if _visible(page.locator(selector)):
                return True
        try:
            body = page.locator("body").inner_text(timeout=1000).lower()
        except Exception:
            body = ""
        if "join from browser" in body:
            _click_text(page, ["Join from browser", "從瀏覽器加入", "从浏览器加入"])
        time.sleep(2)
    return False


def click_join(page) -> bool:
    selectors = (
        ".preview-join-button",
        "#unlogin-join-form .submit",
        "form#unlogin-join-form button.submit",
        "button:has-text('Join')",
    )
    for selector in selectors:
        try:
            page.wait_for_selector(selector, state="visible", timeout=8000)
            clicked = page.evaluate(
                "(s) => { const e = document.querySelector(s); "
                "if (e && !e.disabled) { e.click(); return true; } return false; }",
                selector,
            )
            if clicked:
                return True
        except Exception:
            try:
                locator = page.locator(selector)
                if _visible(locator):
                    locator.first.click(timeout=3000)
                    return True
            except Exception:
                pass
    return False


def _mic_state(page) -> str:
    if _visible(page.locator("button[aria-label='unmute my microphone']")):
        return "muted"
    if _visible(page.locator("button[aria-label='mute my microphone']")):
        return "unmuted"
    return "unknown"


def _video_state(page) -> str:
    if _visible(page.locator("button[aria-label='start my video']")):
        return "off"
    if _visible(page.locator("button[aria-label='stop my video']")):
        return "on"
    return "unknown"


def ensure_mic_camera_off(page) -> tuple[bool, bool]:
    """Mute microphone and stop video, then verify the in-meeting controls."""
    for _ in range(5):
        if _mic_state(page) == "unmuted":
            try:
                page.locator("button[aria-label='mute my microphone']").first.click(timeout=3000)
            except Exception:
                pass
        if _video_state(page) == "on":
            try:
                page.locator("button[aria-label='stop my video']").first.click(timeout=3000)
            except Exception:
                pass
        if _mic_state(page) == "muted" and _video_state(page) == "off":
            return True, True
        try:
            page.mouse.move(640, 850)
        except Exception:
            pass
        time.sleep(1)
    return _mic_state(page) == "muted", _video_state(page) == "off"


def meeting_state(page) -> str:
    if _visible(page.locator(
        "button[aria-label='Leave'], button[aria-label='離開'], button:has-text('Leave')"
    )):
        return "in_meeting"
    if _visible(page.locator(
        "button:has-text('No, Try Another Camera'), button:has-text('No, try another camera')"
    )):
        # Zoom may show this camera-confirmation dialog before its meeting toolbar.
        return "camera_check"
    try:
        body = page.locator("body").inner_text(timeout=1000).lower()
    except Exception:
        body = ""
    if any(text in body for text in (
        "waiting room", "wait for the host", "host will let you in",
    )):
        return "waiting"
    if any(text in body for text in (
        "meeting has ended", "this meeting has been ended", "meeting ended",
    )):
        return "ended"
    if any(text in body for text in (
        "sign in to continue", "you must sign in", "authentication required",
    )):
        return "auth"
    if "meeting link is invalid" in body or "(3,001)" in body:
        return "invalid"
    return "other"


def join_and_stay(meeting: dict, config: dict, *, headless: bool = False) -> int:
    if sync_playwright is None:
        print("ERROR: Playwright is not installed. Run pip install -r requirements.txt.")
        return 1

    defaults = config.get("defaults") or {}
    display_name = str(meeting.get("display_name") or defaults.get("display_name") or meeting["name"])
    duration = int(meeting.get("duration_min", defaults.get("duration_min", 90)))
    join_url = build_join_url(meeting)
    print(f"Joining meeting {meeting['name']!r} as {display_name!r}; duration={duration} min.")
    # Do not print invite URLs: they can contain a meeting passcode.

    timezone = ZoneInfo(config.get("timezone", "Europe/Kyiv"))
    scheduled_start = meeting_start(meeting, timezone, datetime.now(timezone))
    scheduled_end = scheduled_start + timedelta(minutes=duration)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless, args=BROWSER_ARGS)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        try:
            try:
                page.goto(join_url, wait_until="domcontentloaded", timeout=60000)
            except Exception as exc:
                print(f"Warning: initial page navigation reported: {exc}")

            if not wait_for_name_form(page):
                state = meeting_state(page)
                raise RuntimeError(f"Zoom join form was not found (page state: {state}).")

            passcode = str(meeting.get("passcode", "")).strip()
            if passcode:
                password = page.locator(
                    "input#input-for-passcode, input[placeholder*='passcode' i]"
                )
                if _visible(password):
                    password.first.fill(passcode)
                    _click_text(page, ["Join", "加入"])

            name_input = page.locator(
                "#input-for-name, #inputname, input[placeholder*='name' i]"
            ).first
            name_input.fill(display_name)

            # Best-effort preview controls; they are verified again after joining.
            _click_text(page, ["Mute", "静音", "靜音"])
            _click_text(page, ["Stop Video", "停止视频", "停止視訊"])
            if not click_join(page):
                raise RuntimeError("Zoom's Join button was not found or could not be clicked.")

            deadline = time.monotonic() + 600
            state = "other"
            while time.monotonic() < deadline:
                time.sleep(3)
                state = meeting_state(page)
                if state == "camera_check":
                    _click_text(page, ["Yes", "是"])
                    time.sleep(2)
                    state = meeting_state(page)
                if state in ("in_meeting", "ended", "auth", "invalid"):
                    break
                if state == "waiting":
                    print("Waiting for the host to admit the attendee.")
            if state == "auth":
                raise RuntimeError("This meeting requires Zoom or institutional sign-in (SSO).")
            if state == "invalid":
                raise RuntimeError("Zoom reports that the meeting link is invalid.")
            if state == "ended":
                print("The meeting has already ended; no attendance session was started.")
                return 0
            if state != "in_meeting":
                raise RuntimeError("Could not confirm that Zoom admitted the attendee within 10 minutes.")

            _click_text(page, ["Join with Computer Audio", "Join Audio by Computer"])
            muted, video_off = ensure_mic_camera_off(page)
            if not muted or not video_off:
                raise RuntimeError(
                    f"Could not verify privacy controls (muted={muted}, video_off={video_off}); "
                    "ending the session rather than continuing with uncertain media state."
                )

            print("Joined successfully; microphone muted and camera off.")
            # Duration is anchored to the timetable (09:00–10:30), not to
            # an early runner start (the workflow is scheduled for 08:55).
            remaining_seconds = max(0, (scheduled_end - datetime.now(timezone)).total_seconds())
            end_at = time.monotonic() + remaining_seconds
            while time.monotonic() < end_at:
                state = meeting_state(page)
                if state == "ended":
                    print("Zoom reports that the meeting ended early.")
                    break
                time.sleep(min(15, max(1, end_at - time.monotonic())))

            leave = page.locator(
                "button[aria-label='Leave'], button[aria-label='離開'], button:has-text('Leave')"
            )
            if _visible(leave):
                leave.first.click(timeout=5000)
                _click_text(page, ["Leave Meeting", "Leave", "離開會議"])
            print("Session finished.")
            return 0
        finally:
            context.close()
            browser.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Attend a scheduled Zoom meeting in a browser.")
    parser.add_argument("--config", help="Local JSON config file (Actions secret takes precedence).")
    parser.add_argument("--validate", action="store_true", help="Validate config without opening Zoom.")
    parser.add_argument("--dry-run", action="store_true", help="Print the selected meeting without joining.")
    parser.add_argument("--run-due", action="store_true", help="Join the meeting whose schedule is due now.")
    parser.add_argument("--headless", action="store_true", help="Run Chromium headless (not recommended for Zoom).")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config, use_secret=not args.validate)
        if config is None:
            print("ZOOM_MEETINGS_JSON is not configured; no meeting will be started.")
            return 0
        validate_config(config)
        timezone = ZoneInfo(config.get("timezone", "Europe/Kyiv"))
        now = datetime.now(timezone)

        if args.validate:
            print("Configuration is valid.")
            return 0

        meeting_name = os.environ.get("MEETING_NAME", "").strip()
        force_join = os.environ.get("FORCE_JOIN", "").strip().lower() in {"1", "true", "yes"}
        meetings = config["meetings"]
        if meeting_name:
            selected = next((m for m in meetings if m["name"] == meeting_name), None)
            if selected is None:
                raise ValueError(f"MEETING_NAME {meeting_name!r} does not exist in config.")
            if not force_join and not meeting_is_due(selected, config, now):
                print(f"Meeting {meeting_name!r} is not due now; nothing to do.")
                return 0
        else:
            selected = next((m for m in meetings if meeting_is_due(m, config, now)), None)

        if selected is None:
            print(f"No meeting is due at {now:%Y-%m-%d %H:%M %Z}.")
            return 0

        if force_join and meeting_name and not meeting_is_due(selected, config, now):
            # A deliberate manual override starts a fresh attendance window now.
            selected = {**selected, "start": now.strftime("%Y-%m-%d %H:%M")}

        if args.dry_run:
            print(json.dumps({
                "meeting": selected["name"],
                "display_name": selected.get("display_name") or
                    (config.get("defaults") or {}).get("display_name"),
                "duration_min": selected.get("duration_min") or
                    (config.get("defaults") or {}).get("duration_min", 90),
                "timezone": timezone.key,
                "now": now.isoformat(),
            }, indent=2, ensure_ascii=False))
            return 0

        return join_and_stay(selected, config, headless=args.headless)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

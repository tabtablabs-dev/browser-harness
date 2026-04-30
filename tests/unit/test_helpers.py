import os
import tempfile
from unittest.mock import patch

import pytest
from PIL import Image

from browser_harness import helpers


def _run(fake_png, width, height, **kwargs):
    fake = lambda method, **_: {"data": fake_png(width, height)}
    with patch("browser_harness.helpers.cdp", side_effect=fake), tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "shot.png")
        helpers.capture_screenshot(path, **kwargs)
        return Image.open(path).size


def test_max_dim_downsizes_oversized_image(fake_png):
    assert max(_run(fake_png, 4592, 2286, max_dim=1800)) == 1800


def test_max_dim_skips_when_image_already_small(fake_png):
    assert _run(fake_png, 800, 400, max_dim=1800) == (800, 400)


def test_max_dim_default_is_no_resize(fake_png):
    assert _run(fake_png, 4592, 2286) == (4592, 2286)


def test_page_info_raises_clear_error_on_js_exception():
    def fake_send(req):
        return {}

    def fake_cdp(method, **kwargs):
        return {
            "result": {
                "type": "object",
                "subtype": "error",
                "description": "ReferenceError: location is not defined",
            },
            "exceptionDetails": {
                "text": "Uncaught",
                "lineNumber": 0,
                "columnNumber": 16,
            },
        }

    with patch("browser_harness.helpers._send", side_effect=fake_send), \
         patch("browser_harness.helpers.cdp", side_effect=fake_cdp):
        with pytest.raises(RuntimeError, match="ReferenceError"):
            helpers.page_info()


def test_click_cloudflare_turnstile_tabs_until_widget_focus_then_dispatches_space():
    active_states = [
        {"active": {"tag": "A", "text": "Find jobs", "x": 100, "y": 20, "w": 60, "h": 20}, "candidates": []},
        {
            "active": {"tag": "DIV", "text": "", "x": 606, "y": 179, "w": 300, "h": 71},
            "candidates": [{"name": "iframe https://challenges.cloudflare.com/turnstile", "x": 606, "y": 179, "w": 300, "h": 71}],
        },
    ]
    pressed = []
    cdp_calls = []

    def fake_press_key(key):
        pressed.append(key)

    def fake_js(_expression):
        return active_states[len(pressed) - 1]

    def fake_cdp(method, **params):
        cdp_calls.append((method, params))
        return {}

    with patch("browser_harness.helpers.press_key", side_effect=fake_press_key), \
         patch("browser_harness.helpers.js", side_effect=fake_js), \
         patch("browser_harness.helpers.cdp", side_effect=fake_cdp), \
         patch("browser_harness.helpers.time.sleep"):
        result = helpers.click_cloudflare_turnstile(max_tabs=4, wait_after=0)

    assert pressed == ["Tab", "Tab"]
    assert result["activated"] is True
    assert result["tab_presses"] == 2
    assert [call[0] for call in cdp_calls] == ["Input.dispatchKeyEvent", "Input.dispatchKeyEvent"]
    assert cdp_calls[0][1]["type"] == "keyDown"
    assert cdp_calls[0][1]["key"] == " "
    assert cdp_calls[0][1]["code"] == "Space"
    assert cdp_calls[0][1]["windowsVirtualKeyCode"] == 32
    assert cdp_calls[1][1]["type"] == "keyUp"


def test_click_cloudflare_turnstile_raises_if_widget_focus_not_found():
    with patch("browser_harness.helpers.press_key"), \
         patch("browser_harness.helpers.js", return_value={"active": {"tag": "A", "text": "Contact us", "x": 10, "y": 10, "w": 80, "h": 20}, "candidates": []}), \
         patch("browser_harness.helpers.time.sleep"):
        with pytest.raises(RuntimeError, match="Turnstile"):
            helpers.click_cloudflare_turnstile(max_tabs=2, wait_after=0)


def test_turnstile_focus_matching_stays_in_python():
    active = {"tag": "DIV", "text": "", "x": 606, "y": 179, "w": 300, "h": 71}
    candidates = [{"name": "iframe https://challenges.cloudflare.com/turnstile", "x": 606, "y": 179, "w": 300, "h": 71}]

    assert helpers._turnstile_focus_matches(active, candidates) == (True, "geometry-overlap")
    assert helpers._turnstile_focus_matches({**active, "w": 80}, candidates) == (False, "no-match")
    assert helpers._turnstile_focus_matches({"tag": "INPUT", "aria": "Verify you are human"}, []) == (True, "label")

"""Android MCP Server — let Claude control an Android phone over ADB.

Transports:
    python server.py --transport http   # remote (Cloudflare Tunnel) — default
    python server.py --transport stdio  # local Claude Desktop / Claude Code

Authentication (http only) is configured through .env — see auth.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import xml.etree.ElementTree as ET

from dotenv import load_dotenv

load_dotenv()

from fastmcp import FastMCP
from fastmcp.utilities.types import Image
from starlette.responses import JSONResponse

import adb
from auth import build_auth

INSTRUCTIONS = """\
You control a real Android phone through ADB. Typical loop:
1. screenshot() to see the screen (image pixels = tap coordinates).
2. screen_info() if you need the exact resolution.
3. find_elements() to locate UI nodes precisely, then tap() their center.
4. input_text() for ASCII text; press_key() for HOME/BACK/ENTER/etc.
Coordinates are absolute screen pixels. If a tap misses, take a fresh
screenshot — the screen may have changed. ui_dump() returns the raw
accessibility XML when you need full detail.
"""

_KEYCODES = {
    "HOME": 3, "BACK": 4, "CALL": 5, "ENDCALL": 6, "POWER": 26, "CAMERA": 27,
    "VOLUME_UP": 24, "VOLUME_DOWN": 25, "MUTE": 164, "MENU": 82, "ENTER": 66,
    "TAB": 61, "ESCAPE": 111, "BACKSPACE": 67, "DEL": 67, "FORWARD_DEL": 112,
    "DPAD_UP": 19, "DPAD_DOWN": 20, "DPAD_LEFT": 21, "DPAD_RIGHT": 22,
    "DPAD_CENTER": 23, "APP_SWITCH": 187, "RECENT": 187, "RECENTS": 187,
    "NOTIFICATION": 83, "SEARCH": 84, "MEDIA_PLAY_PAUSE": 85, "MEDIA_NEXT": 87,
    "MEDIA_PREVIOUS": 88, "BRIGHTNESS_UP": 221, "BRIGHTNESS_DOWN": 220,
    "SLEEP": 223, "WAKEUP": 224, "MOVE_HOME": 122, "MOVE_END": 123,
    "PAGE_UP": 92, "PAGE_DOWN": 93, "COPY": 278, "PASTE": 279, "CUT": 277,
    "SPACE": 62, "SETTINGS": 176,
}

_PACKAGE_RE = re.compile(r"^[A-Za-z0-9._]+$")
_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
_MAX_DUMP_CHARS = 60_000


def _check_package(package: str) -> str:
    package = package.strip()
    if not _PACKAGE_RE.match(package):
        raise ValueError(f"Invalid Android package name: {package!r}")
    return package


# ---------------------------------------------------------------------------
# Tools (plain functions; registered in create_server)
# ---------------------------------------------------------------------------

def devices() -> str:
    """List Android devices reachable via ADB (USB and wireless), with state."""
    out = adb.run(["devices", "-l"], use_serial=False).strip()
    return out or "No devices found."


def connect_wireless(address: str) -> str:
    """Connect to a phone over Wi-Fi. address = 'ip:port' from the phone's
    Wireless debugging screen (e.g. '192.168.1.20:37851'). Pair once first
    with `adb pair ip:pairing_port` on the host. Phone and host must share
    the same network."""
    address = address.strip()
    if not re.match(r"^[A-Za-z0-9.\-]+:\d{1,5}$", address):
        raise ValueError("address must look like 192.168.1.20:37851")
    return adb.run(["connect", address], use_serial=False).strip()


def disconnect_wireless(address: str = "") -> str:
    """Disconnect a wireless device ('ip:port'), or all wireless devices if
    address is empty."""
    args = ["disconnect"] + ([address.strip()] if address.strip() else [])
    return adb.run(args, use_serial=False).strip()


def screenshot() -> Image:
    """Capture the phone screen as a PNG image. Pixel coordinates in this
    image map 1:1 to tap()/swipe() coordinates."""
    data = adb.run(["exec-out", "screencap", "-p"], binary=True, timeout=60)
    if not data:
        raise RuntimeError("screencap returned no data — is the screen on and the device authorized?")
    return Image(data=data, format="png")


def screen_info() -> str:
    """Screen resolution and density of the connected device."""
    size = adb.shell("wm size").strip()
    density = adb.shell("wm density").strip()
    return f"{size}\n{density}"


def tap(x: int, y: int) -> str:
    """Tap the screen at absolute pixel coordinates (x, y)."""
    adb.shell(f"input tap {int(x)} {int(y)}")
    return f"Tapped ({x}, {y})."


def long_press(x: int, y: int, duration_ms: int = 800) -> str:
    """Long-press at (x, y) for duration_ms milliseconds."""
    adb.shell(f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} {int(duration_ms)}")
    return f"Long-pressed ({x}, {y}) for {duration_ms} ms."


def swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> str:
    """Swipe from (x1, y1) to (x2, y2) over duration_ms milliseconds.
    Use for scrolling, dragging and dismissing."""
    adb.shell(
        f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}"
    )
    return f"Swiped ({x1}, {y1}) -> ({x2}, {y2}) in {duration_ms} ms."


def input_text(text: str) -> str:
    """Type text into the focused field. ASCII only (adb limitation); spaces
    are handled automatically. For newlines press ENTER separately. For
    Arabic/Unicode install ADBKeyboard on the phone (see README)."""
    if "\n" in text or "\r" in text:
        raise ValueError("Newlines are not supported; call press_key('ENTER') between lines.")
    encoded = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace(" ", "%s")
    )
    adb.shell(f'input text "{encoded}"')
    return f"Typed {len(text)} characters."


def press_key(key: str) -> str:
    """Press a hardware/navigation key by name or numeric keycode.
    Names: HOME, BACK, RECENT (app switcher), ENTER, TAB, ESCAPE, BACKSPACE,
    POWER, VOLUME_UP, VOLUME_DOWN, MUTE, MENU, SEARCH, NOTIFICATION,
    MEDIA_PLAY_PAUSE, MEDIA_NEXT, MEDIA_PREVIOUS, DPAD_UP/DOWN/LEFT/RIGHT/
    CENTER, PAGE_UP, PAGE_DOWN, MOVE_HOME, MOVE_END, COPY, PASTE, CUT, SPACE,
    WAKEUP, SLEEP, SETTINGS, CAMERA, CALL, ENDCALL, BRIGHTNESS_UP/DOWN.
    Also accepts raw keycodes like '66' or 'KEYCODE_ENTER'."""
    raw = key.strip().upper().removeprefix("KEYCODE_")
    if raw.isdigit():
        code = int(raw)
        name = raw
    elif raw in _KEYCODES:
        code = _KEYCODES[raw]
        name = raw
    else:
        raise ValueError(f"Unknown key {key!r}. Use a name from the docstring or a numeric keycode.")
    adb.shell(f"input keyevent {code}")
    return f"Pressed {name} (keycode {code})."


def open_app(package: str) -> str:
    """Launch an app by package name (e.g. 'com.android.settings').
    Use list_packages() to discover package names."""
    package = _check_package(package)
    out = adb.shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1")
    if "No activities found" in out:
        raise RuntimeError(f"No launchable activity for {package}. Is it installed?")
    return f"Launched {package}."


def stop_app(package: str) -> str:
    """Force-stop an app by package name."""
    package = _check_package(package)
    adb.shell(f"am force-stop {package}")
    return f"Force-stopped {package}."


def list_packages(query: str = "", third_party_only: bool = True) -> str:
    """List installed package names, optionally filtered by a substring.
    third_party_only=True hides system packages (recommended)."""
    args = "pm list packages" + (" -3" if third_party_only else "")
    out = adb.shell(args, timeout=60)
    packages = sorted(line.removeprefix("package:").strip() for line in out.splitlines() if line.startswith("package:"))
    if query.strip():
        q = query.strip().lower()
        packages = [p for p in packages if q in p.lower()]
    if not packages:
        return "No packages matched."
    return "\n".join(packages[:500])


def current_app() -> str:
    """Package/activity currently in the foreground."""
    out = adb.shell("dumpsys window", timeout=60)
    lines = [ln.strip() for ln in out.splitlines() if "mCurrentFocus" in ln or "mFocusedApp" in ln]
    return "\n".join(lines) or "Could not determine the foreground app."


def ui_dump() -> str:
    """Dump the current screen's UI hierarchy as uiautomator XML (truncated
    to 60k chars). Useful for finding resource-ids and exact bounds."""
    adb.shell("uiautomator dump /sdcard/mcp_ui_dump.xml", timeout=60)
    xml_text = adb.shell("cat /sdcard/mcp_ui_dump.xml", timeout=60)
    if len(xml_text) > _MAX_DUMP_CHARS:
        return xml_text[:_MAX_DUMP_CHARS] + "\n...[truncated]"
    return xml_text


def find_elements(
    text: str = "",
    resource_id: str = "",
    content_desc: str = "",
    class_name: str = "",
    clickable_only: bool = False,
) -> str:
    """Find UI elements on the current screen by substring match (case
    insensitive) on text, resource-id, content-desc or class. Returns JSON
    with each match's bounds and center point — tap the center directly.
    At least one filter is recommended; max 25 results."""
    adb.shell("uiautomator dump /sdcard/mcp_ui_dump.xml", timeout=60)
    xml_text = adb.shell("cat /sdcard/mcp_ui_dump.xml", timeout=60)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise RuntimeError(f"Could not parse UI dump: {exc}") from None
    filters = {
        "text": text.strip().lower(),
        "resource-id": resource_id.strip().lower(),
        "content-desc": content_desc.strip().lower(),
        "class": class_name.strip().lower(),
    }
    matches = []
    for node in root.iter("node"):
        attrs = node.attrib
        if clickable_only and attrs.get("clickable") != "true":
            continue
        if not any(
            needle and needle in attrs.get(attr, "").lower()
            for attr, needle in filters.items()
        ):
            continue
        m = _BOUNDS_RE.match(attrs.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        matches.append(
            {
                "text": attrs.get("text", ""),
                "resource_id": attrs.get("resource-id", ""),
                "content_desc": attrs.get("content-desc", ""),
                "class": attrs.get("class", ""),
                "clickable": attrs.get("clickable") == "true",
                "bounds": [x1, y1, x2, y2],
                "center": [(x1 + x2) // 2, (y1 + y2) // 2],
            }
        )
        if len(matches) >= 25:
            break
    if not matches:
        return "No matching elements on the current screen."
    return json.dumps(matches, ensure_ascii=False, indent=2)


def shell(command: str, timeout: float = 30) -> str:
    """Run an arbitrary command in the device shell (adb shell) and return
    its output with the exit code. Powerful and dangerous: it can change or
    delete data on the phone. Prefer the dedicated tools when possible."""
    if not command.strip():
        raise ValueError("command must not be empty.")
    rc, out = adb.shell_raw(command, timeout=timeout)
    return f"[exit {rc}]\n{out}" if out.strip() else f"[exit {rc}] (no output)"


_TOOLS = (
    devices, connect_wireless, disconnect_wireless, screenshot, screen_info,
    tap, long_press, swipe, input_text, press_key, open_app, stop_app,
    list_packages, current_app, ui_dump, find_elements, shell,
)


def create_server(auth=None) -> FastMCP:
    mcp = FastMCP(name="Android MCP", instructions=INSTRUCTIONS, auth=auth)
    for fn in _TOOLS:
        mcp.tool(fn)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request):
        return JSONResponse({"status": "ok", "server": "android-mcp"})

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="Android MCP Server (ADB)")
    parser.add_argument("--transport", choices=["http", "stdio"], default=os.environ.get("TRANSPORT", "http"))
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--path", default=os.environ.get("MCP_PATH", "/mcp"))
    args = parser.parse_args()

    if args.transport == "stdio":
        create_server().run(transport="stdio")
        return

    auth = build_auth()
    server = create_server(auth=auth)
    mode = os.environ.get("AUTH_MODE", "github").strip().lower()
    print(f"Android MCP server — auth mode: {mode}")
    print(f"  MCP endpoint : http://{args.host}:{args.port}{args.path}")
    print(f"  Health check : http://{args.host}:{args.port}/health")
    if mode == "github":
        print(f"  Public URL   : {os.environ.get('PUBLIC_BASE_URL', '(set PUBLIC_BASE_URL!)')}{args.path}")
    server.run(transport="http", host=args.host, port=args.port, path=args.path)


if __name__ == "__main__":
    main()

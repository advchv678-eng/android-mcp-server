"""Thin wrapper around the Android Debug Bridge (adb) CLI."""

from __future__ import annotations

import os
import shutil
import subprocess

_ADB_MISSING = (
    "adb executable not found. Install Android platform-tools "
    "(https://developer.android.com/tools/releases/platform-tools), make sure "
    "adb is on PATH (or set ADB_PATH in .env), then restart the server."
)


class AdbError(RuntimeError):
    """Raised when an adb command fails or adb is unavailable."""


def _binary() -> str:
    return os.environ.get("ADB_PATH") or shutil.which("adb") or "adb"


def run(
    args: list[str],
    timeout: float = 30,
    *,
    binary: bool = False,
    use_serial: bool = True,
    serial: str | None = None,
):
    """Run an adb command and return stdout (bytes if binary=True, else str)."""
    cmd = [_binary()]
    chosen = serial if serial is not None else (os.environ.get("ANDROID_SERIAL") if use_serial else None)
    if chosen:
        cmd += ["-s", chosen]
    cmd += args
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise AdbError(_ADB_MISSING) from None
    except subprocess.TimeoutExpired:
        raise AdbError(f"adb command timed out after {timeout}s: {' '.join(args)}") from None
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip() or proc.stdout.decode("utf-8", "replace").strip()
        raise AdbError(detail or f"adb exited with code {proc.returncode}: {' '.join(args)}")
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def shell(command: str, timeout: float = 30) -> str:
    """Run a command in the device shell; raises AdbError on non-zero exit."""
    return run(["shell", command], timeout=timeout)


def shell_raw(command: str, timeout: float = 30) -> tuple[int, str]:
    """Run a device shell command, returning (exit_code, combined_output)."""
    cmd = [_binary()]
    serial = os.environ.get("ANDROID_SERIAL")
    if serial:
        cmd += ["-s", serial]
    cmd += ["shell", command]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise AdbError(_ADB_MISSING) from None
    except subprocess.TimeoutExpired:
        raise AdbError(f"adb shell timed out after {timeout}s: {command}") from None
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    combined = out + (("\n[stderr]\n" + err) if err.strip() else "")
    return proc.returncode, combined

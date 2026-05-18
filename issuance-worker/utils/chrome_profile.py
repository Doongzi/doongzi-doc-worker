import logging
import os
import platform
import subprocess


logger = logging.getLogger("issuance.chrome_profile")


def resolve_chrome_profile_dir() -> str:
    return os.path.abspath(
        os.getenv(
            "CHROME_PROFILE_DIR",
            os.path.join(os.path.dirname(__file__), "..", "chrome-profile"),
        )
    )


def cleanup_chrome_profile_processes(profile_dir: str) -> None:
    """Kill stale Chrome processes that still hold the worker profile."""
    if platform.system() != "Windows":
        return

    normalized_profile = os.path.abspath(profile_dir)
    escaped_profile = normalized_profile.replace("'", "''")
    command = f"""
$profile = '{escaped_profile}'
$targets = Get-CimInstance Win32_Process -Filter "name = 'chrome.exe'" |
  Where-Object {{ $_.CommandLine -like "*$profile*" }}
foreach ($target in $targets) {{
  Stop-Process -Id $target.ProcessId -Force
}}
$targets.Count
"""

    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except Exception:
        logger.exception("Chrome profile cleanup failed: profile_dir=%s", normalized_profile)
        return

    if completed.returncode != 0:
        logger.warning(
            "Chrome profile cleanup command failed: profile_dir=%s, stderr=%s",
            normalized_profile,
            completed.stderr.strip(),
        )
        return

    killed_count_text = completed.stdout.strip().splitlines()[-1:] or ["0"]
    try:
        killed_count = int(killed_count_text[0])
    except ValueError:
        killed_count = 0

    if killed_count:
        logger.warning(
            "Stale Chrome processes cleaned up: profile_dir=%s, count=%s",
            normalized_profile,
            killed_count,
        )

    lockfile_path = os.path.join(normalized_profile, "lockfile")
    try:
        if os.path.exists(lockfile_path):
            os.remove(lockfile_path)
            logger.info("Chrome profile lockfile removed: %s", lockfile_path)
    except OSError:
        logger.exception("Chrome profile lockfile cleanup failed: %s", lockfile_path)

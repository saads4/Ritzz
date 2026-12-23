"""Runs approved PowerShell commands inside one workspace and captures output."""
import os
import subprocess
from pathlib import Path

from runtime import project_root

def name() -> str:
    """Describe the command runner and its security limits."""
    return "windows-process-runner (not an OS sandbox)"

def run(command: str, timeout: int = 60, cwd: str | None = None):
    """Run a PowerShell command inside the project and capture its output."""
    if os.name != "nt":
        raise RuntimeError("This configuration is intended for native Windows.")
    root = project_root()
    working_dir = Path(cwd).expanduser() if cwd else root
    if not working_dir.is_absolute():
        working_dir = root / working_dir
    working_dir = working_dir.resolve()
    if os.path.commonpath([str(root), str(working_dir)]) != str(root):
        raise ValueError("Command working directory must be inside the workspace.")

    # Run through PowerShell so Windows users keep their native commands.
    process = subprocess.Popen(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
         "-ExecutionPolicy", "Bypass", "-Command", command],
        cwd=str(working_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        stdout, stderr = process.communicate(timeout=max(1, int(timeout)))
    except subprocess.TimeoutExpired:
        # /T terminates child processes as well as the PowerShell process.
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True, text=True
        )
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
        return {
            "returncode": -1,
            "stdout": stdout or "",
            "stderr": (stderr or "") + "\nCommand timed out and was terminated.",
            "timed_out": True,
        }

    return {
        "returncode": process.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": False,
    }


def __getattr__(name):
    """Keep the historical module-level PROJECT constant working."""
    if name == "PROJECT":
        return project_root()
    raise AttributeError(name)

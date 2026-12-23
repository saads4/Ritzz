"""Structured code-quality checks using the RITZZ Windows command runner."""
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from commandlinesandbox import run as run_command

ANALYZERS = (
    ("ruff", "ruff", "check --output-format=json ."),
    ("pylint", "pylint", "--output-format=json --score=n ."),
    ("mypy", "mypy", "--follow-imports=skip --show-column-numbers --show-error-codes --no-error-summary ."),
    ("bandit", "bandit", "-f json -r ."),
    ("radon_cc", "radon", "cc -j ."),
    ("radon_mi", "radon", "mi -j ."),
)
MYPY_LINE = re.compile(
    r"^(.+?):(\d+)(?::(\d+))?: (error|warning|note): (.*?)(?: \[([^\]]+)\])?$"
)


def analyze_project(timeout=90):
    """Run available analyzers and return normalized findings in one report."""
    tools = {}
    findings = []
    for name, module, arguments in ANALYZERS:
        command = _command(module, arguments)
        result = run_command(command, timeout=timeout)
        stdout = result.get("stdout", "")
        stderr = result.get("stderr", "")
        output = "\n".join(part for part in (stdout, stderr) if part)
        if _tool_unavailable(output):
            tool_findings, parse_error = [], None
        else:
            tool_findings, parse_error = _parse_output(name, stdout or stderr)
        status = _status(result, output, tool_findings, parse_error)
        tools[name] = {
            "status": status,
            "command": command,
            "exit_code": result.get("returncode"),
            "timed_out": result.get("timed_out", False),
            "finding_count": len(tool_findings),
        }
        if parse_error:
            tools[name]["error"] = parse_error
        elif status in {"unavailable", "failed", "timed_out"} and output.strip():
            tools[name]["error"] = output[-2000:]
        elif status == "failed":
            tools[name]["error"] = "Analyzer exited unsuccessfully without diagnostic output."
        findings.extend(tool_findings)

    counts = Counter(item["severity"] for item in findings)
    findings.sort(key=lambda item: (
        _severity_rank(item["severity"]),
        item.get("file") or "",
        item.get("line") or 0,
    ))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total_findings": len(findings),
            "by_severity": {level: counts.get(level, 0)
                            for level in ("critical", "high", "medium", "low")},
        },
        "tools": tools,
        "findings": findings,
    }


def _command(module, arguments):
    """Use the active interpreter so analyzer discovery matches the app."""
    executable = sys.executable.replace("'", "''")
    return f"& '{executable}' -m {module} {arguments}"


def _parse_output(analyzer, output):
    """Convert each tool's native output into common finding records."""
    try:
        if analyzer == "mypy":
            return _parse_mypy(output), None
        if not output.strip():
            return [], None
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        return [], f"Could not parse {analyzer} output as JSON: {exc}"

    if analyzer == "ruff":
        return [_ruff_finding(item) for item in payload], None
    if analyzer == "pylint":
        return [_pylint_finding(item) for item in payload], None
    if analyzer == "bandit":
        return [_bandit_finding(item) for item in payload.get("results", [])], None
    if analyzer == "radon_cc":
        return _radon_complexity(payload), None
    if analyzer == "radon_mi":
        return _radon_maintainability(payload), None
    return [], f"Unsupported analyzer output: {analyzer}"


def _parse_mypy(output):
    """Read mypy's stable file/line diagnostic format."""
    findings = []
    for line in output.splitlines():
        match = MYPY_LINE.match(line)
        if not match:
            continue
        filename, row, column, level, message, code = match.groups()
        findings.append(_finding(
            "mypy",
            code or level,
            _severity_for(level),
            filename,
            row,
            message,
            "Correct the reported type mismatch or add a precise type annotation.",
            column=int(column) if column else None,
        ))
    return findings


def _ruff_finding(item):
    """Turn a Ruff JSON diagnostic into a suggested action."""
    code = item.get("code") or "ruff"
    fix = item.get("fix")
    suggestion = (
        "Review Ruff's proposed automatic fix." if fix
        else f"Apply the minimal change required by Ruff rule {code}."
    )
    location = item.get("location") or {}
    return _finding(
        "ruff", code, _severity_for(code[:1]), item.get("filename"),
        location.get("row"), item.get("message", "Ruff reported an issue."),
        suggestion, column=location.get("column"),
    )


def _pylint_finding(item):
    """Map Pylint's diagnostic category to a shared severity."""
    category = (item.get("type") or "warning").lower()
    severity = {
        "fatal": "critical",
        "error": "high",
        "warning": "medium",
        "refactor": "low",
        "convention": "low",
        "info": "low",
    }.get(category, "medium")
    message_id = item.get("message-id") or item.get("symbol") or "pylint"
    return _finding(
        "pylint", message_id, severity, item.get("path"), item.get("line"),
        item.get("message", "Pylint reported an issue."),
        "Address the Pylint diagnostic while preserving the surrounding behavior.",
        column=item.get("column"),
    )


def _bandit_finding(item):
    """Preserve Bandit's security severity and confidence in the report."""
    severity = (item.get("issue_severity") or "medium").lower()
    confidence = (item.get("issue_confidence") or "").lower()
    suggestion = item.get("more_info") or "Review the flagged code and remove the unsafe behavior."
    if confidence:
        suggestion = f"{suggestion} Confidence: {confidence}."
    return _finding(
        "bandit", item.get("test_id") or "bandit",
        _severity_for(severity), item.get("filename"), item.get("line_number"),
        item.get("issue_text", "Bandit reported a security concern."), suggestion,
    )


def _radon_complexity(payload):
    """Report functions whose cyclomatic-complexity rank needs attention."""
    findings = []
    for filename, blocks in payload.items():
        for block in blocks if isinstance(blocks, list) else []:
            rank = (block.get("rank") or "A").upper()
            if rank not in {"C", "D", "E"}:
                continue
            complexity = block.get("complexity")
            severity = "medium" if rank == "C" else "high"
            findings.append(_finding(
                "radon_cc", f"CC-{rank}", severity, filename, block.get("lineno"),
                f"{block.get('type', 'block').title()} {block.get('name')} has "
                f"cyclomatic complexity {complexity} (rank {rank}).",
                "Reduce branching and extract focused helpers with clear responsibilities.",
            ))
    return findings


def _radon_maintainability(payload):
    """Flag modules whose maintainability index falls below Radon's A/B ranks."""
    findings = []
    for filename, details in payload.items():
        if not isinstance(details, dict):
            continue
        rank = (details.get("rank") or "A").upper()
        if rank not in {"C", "D", "E"} and details.get("mi", 100) >= 65:
            continue
        if rank in {"A", "B"} and details.get("mi", 100) >= 65:
            continue
        findings.append(_finding(
            "radon_mi", f"MI-{rank}", "medium" if rank == "C" else "high",
            filename, None,
            f"Maintainability index is {details.get('mi')} (rank {rank}).",
            "Improve readability by simplifying logic, reducing duplication, and documenting intent.",
        ))
    return findings


def _finding(tool, rule, severity, filename, line, message, suggestion, column=None):
    """Create one consistent finding record for every analyzer."""
    path = Path(filename).as_posix() if filename else ""
    try:
        path = Path(path).resolve().relative_to(Path.cwd().resolve()).as_posix()
    except (OSError, ValueError):
        pass
    return {
        "tool": tool,
        "rule": str(rule),
        "severity": severity,
        "file": path,
        "line": int(line) if line is not None else None,
        "column": int(column) if column is not None else None,
        "message": message,
        "suggested_fix": suggestion,
    }


def _severity_for(value):
    """Normalize analyzer-specific levels to four report severities."""
    text = str(value).lower()
    if text in {"critical", "fatal"}:
        return "critical"
    if text in {"high", "error", "e", "f"}:
        return "high"
    if text in {"medium", "warning", "w", "c"}:
        return "medium"
    return "low"


def _severity_rank(severity):
    """Sort the most urgent findings to the top."""
    return {"critical": 0, "high": 1, "medium": 2, "low": 3}.get(severity, 4)


def _status(result, output, findings, parse_error):
    """Distinguish unavailable, failed, timed-out, and completed analyzers."""
    if result.get("timed_out"):
        return "timed_out"
    if _tool_unavailable(output):
        return "unavailable"
    if parse_error:
        return "failed"
    if result.get("returncode", 0) != 0 and not findings:
        return "failed"
    return "completed_with_findings" if findings else "completed"


def _tool_unavailable(output):
    """Recognize Python-module and Windows command-not-found messages."""
    return "No module named" in output or "is not recognized" in output

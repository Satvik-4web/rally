import re
import subprocess
from pathlib import Path
from typing import Any
from app.policies import redact_secrets


def explain_test_failure(output: str) -> str:
    """Extracts clear root-cause lines from pytest/vitest/node tracebacks."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    error_lines = [
        ln for ln in lines
        if any(tok in ln for tok in ("AssertionError", "Error:", "FAILED", "ModuleNotFoundError", "SyntaxError", "TypeError", "E   "))
    ]
    if not error_lines:
        return "Tests exited non-zero. Review stderr/stdout excerpt for details."
    return " | ".join(error_lines[:4])


def execute(action: str, params: dict[str, Any], db: Any = None) -> dict[str, Any]:
    op = str(params.get("operation") or action or "run_tests").lower()
    ws = Path(params.get("workspace_path") or ".").resolve()
    if not ws.exists():
        raise FileNotFoundError(f"Workspace does not exist: {ws}")

    if op in {"run_tests", "run_tests_and_explain", "test"}:
        if (ws / "pytest.ini").exists() or (ws / "pyproject.toml").exists() or (ws / "tests").exists():
            cmd = ["pytest", "-q"]
        elif (ws / "package.json").exists():
            cmd = ["npm", "test"]
        else:
            cmd = ["pytest"]
        proc = subprocess.run(cmd, cwd=str(ws), capture_output=True, text=True, timeout=90, check=False)
        combined = redact_secrets(f"{proc.stdout}\n{proc.stderr}".strip())
        explanation = "All tests passed." if proc.returncode == 0 else explain_test_failure(combined)
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "command": cmd,
            "explanation": explanation,
            "output_excerpt": combined[:2000],
        }

    if op in {"git_diff", "diff"}:
        proc = subprocess.run(["git", "diff", "--stat"], cwd=str(ws), capture_output=True, text=True, timeout=15, check=False)
        full_diff = subprocess.run(["git", "diff"], cwd=str(ws), capture_output=True, text=True, timeout=15, check=False)
        return {
            "ok": proc.returncode == 0,
            "stat": proc.stdout.strip(),
            "diff_excerpt": redact_secrets(full_diff.stdout[:3000]),
        }

    if op in {"git_branch", "branch"}:
        branch = re.sub(r"[^a-zA-Z0-9._/\-]", "-", str(params.get("branch_name") or "rally/feature"))
        proc = subprocess.run(["git", "checkout", "-B", branch], cwd=str(ws), capture_output=True, text=True, timeout=15, check=False)
        return {"ok": proc.returncode == 0, "branch": branch, "output": (proc.stdout + proc.stderr).strip()}

    raise ValueError(f"Unsupported dev_workflow operation: {op}")

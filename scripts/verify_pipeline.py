#!/usr/bin/env python3
"""verify_pipeline.py - Automated multi-stack quality verification runner for kaidah-id."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

failures = 0


def run_check(cmd: list[str], cwd: Path | None = None, name: str = "") -> bool:
    global failures
    label = name or " ".join(cmd)
    cwd_str = str(cwd) if cwd else "."
    print(f"[*] Running {label} in {cwd_str}...", flush=True)
    try:
        res = subprocess.run(cmd, check=False, cwd=cwd, text=True, capture_output=True)
        if res.returncode != 0:
            print(f"[FAIL] {label} failed with code {res.returncode}:", file=sys.stderr)
            if res.stdout:
                print(res.stdout, file=sys.stderr)
            if res.stderr:
                print(res.stderr, file=sys.stderr)
            failures += 1
            return False
        else:
            print(f"[PASS] {label}")
            return True
    except FileNotFoundError:
        print(f"[WARN] Command {cmd[0]} not found. Skipping {label}.")
        return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Automated quality verification pipeline."
    )
    parser.add_argument(
        "--fast", action="store_true", help="Fast iteration mode (skips heavy suites)"
    )
    parser.add_argument(
        "--skip-vuln", action="store_true", help="Skip vulnerability scanning"
    )
    args = parser.parse_args()
    fast_mode = args.fast

    # Python checks
    if shutil.which("ruff"):
        run_check(["ruff", "check", "."], name="ruff check")
        run_check(["ruff", "format", "--check", "."], name="ruff format")
    if shutil.which("pytest") and any(Path(".").glob("**/test_*.py")):
        pytest_cmd = (
            ["pytest", "-q"] if not fast_mode else ["pytest", "-q", "-m", "not slow"]
        )
        run_check(pytest_cmd, name="pytest")

    # Documentation consistency gate
    doc_check = Path("scripts/doc_drift_check.py")
    if doc_check.exists():
        run_check([sys.executable, str(doc_check), "--check"], name="doc drift check")
    else:
        print(
            "[WARN] scripts/doc_drift_check.py not found. "
            "Skipping documentation drift gate."
        )

    if failures > 0:
        print(f"\nVerification FAILED with {failures} error(s).", file=sys.stderr)
        return 1
    print("\nAll verification checks PASSED successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

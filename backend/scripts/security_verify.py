"""Run a fixed set of defensive, local MDE-NG regression gates."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
LOCAL_ENV = {
    "APP_ENV": "dev",
    "INTAKE_PROVIDER": "local",
    "AI_ENABLED": "true",
    "PRIVACY_MODEL_ORIGINS": "[]",
    "AZURE_OPENAI_API_KEY": "",
    "AZURE_OPENAI_ENDPOINT": "",
    "SECONDARY_LLM_API_KEY": "",
    "SECONDARY_LLM_URL": "",
    "DOCUMENT_SCANNER": "disabled",
    "DOCUMENT_LEGACY_SYNTHETIC": "false",
    "FRONTEND_ORIGIN": "http://localhost:5173",
    "TRUSTED_HOSTS": '["localhost","127.0.0.1"]',
    "TRUSTED_ORIGINS": "[]",
    "TRUSTED_PROXIES": "[]",
    "NODE_BINARY": "",
    "npm_config_offline": "true",
    "npm_config_audit": "false",
}


def isolated_environment(work: Path) -> dict[str, str]:
    parent = Path(gettempdir()).resolve()
    if (
        work.is_symlink()
        or work.resolve().parent != parent
        or not work.name.startswith("mde-security-")
        or not work.is_dir()
        or work.stat().st_mode & 0o077
        or any(work.iterdir())
    ):
        raise ValueError("Use a new, empty, owner-only temporary test directory.")
    environment = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")
        if key in os.environ
    }
    return {
        **environment,
        **LOCAL_ENV,
        "TMPDIR": str(work),
        "PYTHONPATH": str(BACKEND),
        "DATABASE_URL": f"sqlite:///{work / 'workspace.sqlite3'}",
        "AUTH_DATABASE_PATH": str(work / "account.sqlite3"),
    }


def run_gate(label: str, command: list[str], directory: Path, env: dict, timeout: int) -> dict:
    started = monotonic()
    try:
        result = subprocess.run(
            command,
            cwd=directory,
            env=env,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"gate": label, "status": "failed", "reason": "timeout"}
    except OSError:
        return {"gate": label, "status": "failed", "reason": "tool_start_failed"}
    summary = {
        "gate": label,
        "status": "passed" if result.returncode == 0 else "failed",
        "exitCode": result.returncode,
        "seconds": round(monotonic() - started, 2),
    }
    if label == "backend":
        total = re.search(r"^Ran (\d+) tests? in ", result.stdout, re.MULTILINE)
    else:
        total = re.search(r"^(?:ℹ |# )tests (\d+)$", result.stdout, re.MULTILINE)
    if total:
        summary["tests"] = int(total[1])
    if label == "backend" and result.returncode:
        summary["failedTests"] = re.findall(
            r"^(?:ERROR|FAIL): (test_[A-Za-z0-9_]+) \([A-Za-z0-9_.]+\)$",
            result.stdout,
            re.MULTILINE,
        )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-only", action="store_true")
    arguments = parser.parse_args()
    python = BACKEND / "venv/bin/python"
    if not python.is_file():
        parser.error("The repository backend virtual environment is required.")

    with TemporaryDirectory(prefix="mde-security-") as work:
        env = isolated_environment(Path(work))
        results = [
            run_gate(
                "backend",
                [str(python), "-m", "unittest", "discover", "-s", "backend/tests"],
                ROOT,
                env,
                600,
            )
        ]
        if not arguments.backend_only:
            npm = shutil.which("npm")
            if npm is None:
                results.append({"gate": "frontend", "status": "failed", "reason": "npm_missing"})
            else:
                for target in ("test:workspace", "test:intake", "build", "test:sites"):
                    results.append(run_gate(target, [npm, "run", target], FRONTEND, env, 180))
                tsc = FRONTEND / "node_modules/.bin/tsc"
                results.append(run_gate("typescript", [str(tsc), "--noEmit"], FRONTEND, env, 180))
        ruff = shutil.which("ruff")
        if ruff:
            results.append(
                run_gate(
                    "ruff",
                    [
                        ruff,
                        "check",
                        "--config",
                        "backend/pyproject.toml",
                        "--select",
                        "E9,F63,F7,F82",
                        "backend/app",
                        "backend/scripts",
                        "backend/migrations",
                        "backend/tests",
                    ],
                    ROOT,
                    env,
                    60,
                )
            )
        else:
            results.append({"gate": "ruff", "status": "skipped", "reason": "tool_unavailable"})
        git = shutil.which("git")
        if git:
            results.append(
                run_gate(
                    "patch_whitespace",
                    [git, "-c", "core.safecrlf=false", "diff", "--check"],
                    ROOT,
                    env,
                    30,
                )
            )
        results.append(
            {
                "gate": "postgresql",
                "status": "skipped",
                "reason": "requires_separate_disposable_configuration",
            }
        )
        print(json.dumps({"schema": 1, "results": results}, indent=2))
        return int(any(item["status"] == "failed" for item in results))


if __name__ == "__main__":
    sys.exit(main())

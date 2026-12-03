import json
import os
import subprocess
import sys
from pathlib import Path
from shutil import copyfile

import pytest

APP_DIR = Path(__file__).resolve().parents[2]
OLD_DATABASE_URL = "postgresql://user:password@localhost:5432/dbname"


@pytest.mark.parametrize(
    ("module", "dotenv_url", "shell_url", "engine", "name", "warns"),
    [
        ("settings_dev", None, None, "sqlite3", "db.sqlite3", False),
        ("settings_dev", OLD_DATABASE_URL, None, "sqlite3", "db.sqlite3", True),
        ("settings_dev", OLD_DATABASE_URL + "?sslmode=require", None, "postgresql", "dbname", False),
        ("settings_dev", None, "sqlite:////data/litefile.sqlite3", "sqlite3", "/data/litefile.sqlite3", False),
        ("settings_staging", None, OLD_DATABASE_URL, "postgresql", "dbname", False),
        ("settings_prod", None, OLD_DATABASE_URL, "postgresql", "dbname", False),
    ],
    ids=["fresh", "old-sample", "similar-postgres-url", "compose-override", "staging", "production"],
)
def test_database_settings(tmp_path, module, dotenv_url, shell_url, engine, name, warns):
    # Import the real settings from a new app directory, with only fixture configuration.
    package = tmp_path / "efile"
    package.mkdir()
    for filename in ("__init__.py", "settings_base.py", "database_pool.py", f"{module}.py"):
        copyfile(APP_DIR / "efile" / filename, package / filename)
    env_file = tmp_path / ".env"
    original = (APP_DIR / ".env.example").read_text()
    if dotenv_url is not None:
        original = original.replace("DATABASE_URL=\n", f"DATABASE_URL={dotenv_url}\n", 1)
    env_file.write_text(original)
    env = {"DJANGO_SECRET_KEY": "fixture-secret"}
    if shell_url is not None:
        env.update(DATABASE_URL=shell_url, AWS_S3_ENDPOINT_URL="http://localstack:4566")

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import json; from efile import {module} as s; db = s.DATABASES['default']; "
            "print(json.dumps([db['ENGINE'], str(db['NAME']), s.AWS_S3_ENDPOINT_URL]))",
        ],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )

    expected_name = str(tmp_path / name) if name == "db.sqlite3" else name
    endpoint = "http://127.0.0.1:4566" if module == "settings_dev" and not shell_url else "http://localstack:4566"
    assert json.loads(result.stdout) == [f"django.db.backends.{engine}", expected_name, endpoint]
    assert ("matches the old example placeholder" in result.stderr) is warns
    assert OLD_DATABASE_URL not in result.stderr
    assert env_file.read_text() == original


@pytest.mark.parametrize("docker_failure", ["disabled", "daemon", "compose-up"])
def test_launcher_starts_web_without_localstack(tmp_path, docker_failure):
    app = tmp_path / "efile_app"
    app.mkdir()
    copyfile(APP_DIR / ".env.example", app / ".env.example")
    copyfile(APP_DIR.parent / "run_all.sh", tmp_path / "run_all.sh")
    docker_script = 'case "$*" in info) exit 1;; esac\n'
    if docker_failure == "compose-up":
        docker_script = 'case "$*" in *"up -d localstack") exit 1;; esac\n'
    for command, script in {"uv": "", "docker": docker_script}.items():
        executable = tmp_path / command
        executable.write_text(f'#!/bin/bash\nprintf "{command} %s\\n" "$*" >> "$COMMAND_LOG"\n{script}')
        executable.chmod(0o755)
    command_log = tmp_path / "commands"
    flags = ["--no-worker", "--no-code-index"]
    if docker_failure == "disabled":
        flags.append("--no-docker")

    result = subprocess.run(
        ["bash", str(tmp_path / "run_all.sh"), *flags],
        cwd=app,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "COMMAND_LOG": str(command_log)},
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )

    commands = command_log.read_text()
    assert "sync --locked --group dev" in commands
    assert "manage.py migrate --noinput --fake-initial" in commands
    assert "manage.py runserver 127.0.0.1:8000" in commands
    assert "process_document_extractions" not in commands
    assert "refresh_filing_code_index" not in commands
    assert ("docker " not in commands) == (docker_failure == "disabled")
    assert ("Cannot reach the Docker daemon" in result.stdout) == (docker_failure == "daemon")
    assert ("could not start LocalStack" in result.stdout) == (docker_failure == "compose-up")


@pytest.mark.parametrize("args", [("--host",), ("--port",), ("-p", "--no-docker")])
def test_launcher_reports_missing_option_value(args):
    result = subprocess.run(
        ["bash", str(APP_DIR.parent / "run_all.sh"), *args],
        env={"PATH": os.defpath},
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert f"{args[0]} requires a value." in result.stderr

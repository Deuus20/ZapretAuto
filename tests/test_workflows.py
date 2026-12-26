"""Workflow'ы должны быть валидным YAML: сломанный файл GitHub молча не загружает, и обязательный чек
branch protection перестаёт выставляться (так уже случилось с tests.yml, `name:` с «: » внутри)."""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PIN = re.compile(r"^[0-9a-f]{40}$")


def _load(p):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_is_valid_yaml(path):
    d = _load(path)
    assert isinstance(d, dict) and d.get("jobs"), f"{path.name}: нет jobs"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_actions_are_pinned_to_commit_sha(path):
    text = path.read_text(encoding="utf-8")
    for use in re.findall(r"uses:\s*(\S+)", text):
        if use.startswith("./"):
            continue
        name, _, ref = use.partition("@")
        assert PIN.match(ref), f"{path.name}: {name} не прибит к SHA ({ref!r})"


def test_tests_workflow_has_blocking_pytest_job():
    d = _load(ROOT / ".github" / "workflows" / "tests.yml")
    assert "pytest" in d["jobs"]
    steps = d["jobs"]["pytest"]["steps"]
    names = " ".join(s.get("name", "") for s in steps)
    assert "--require-hashes" in (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "pyright" in names and "coverage" in names.lower()
    assert not any(s.get("continue-on-error") for s in steps if "pyright" in s.get("name", "")
                   and "полный" not in s.get("name", ""))


def test_tests_workflow_audits_dev_dependencies_and_uses_locks():
    d = _load(ROOT / ".github" / "workflows" / "tests.yml")
    text = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch" in text  # games-db запускает проверки PR явно
    assert "requirements-dev.lock" in text
    assert "pip_audit -r requirements.txt" not in text
    audit = d["jobs"]["audit"]
    names = " ".join(s.get("name", "") for s in audit["steps"])
    assert "dev" in names.lower() and "pip_audit" in text


def test_games_db_workflow_uses_pr_instead_of_pushing_protected_main():
    text = (ROOT / ".github" / "workflows" / "games-db.yml").read_text(encoding="utf-8")
    assert "git push" in text and "refs/heads/" in text  # ветка отчёта, не main
    assert "gh pr create" in text and "Closes #" in text  # issue закроется после слияния
    assert "gh workflow run tests.yml" in text  # проверки для PR от GITHUB_TOKEN
    assert "git push origin main" not in text and "git push)" not in text
    assert "Адреса добавлены" not in text  # не обещаем добавление до слияния


def test_release_is_split_into_build_and_publish():
    d = _load(ROOT / ".github" / "workflows" / "release.yml")
    assert {"build", "publish"} <= set(d["jobs"])
    assert d["jobs"]["publish"].get("environment") == "release"
    assert d["permissions"] == {"contents": "read"}  # запись, только у publish


def test_release_pins_inno_setup_installer_by_sha256():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    # сборка не должна зависеть от того, какой Inno Setup оказался на раннере
    assert "choco install innosetup" not in text
    assert "https://github.com/jrsoftware/issrc/releases/download/is-6_7_3/innosetup-6.7.3.exe" in text
    assert "9c73c3bae7ed48d44112a0f48e66742c00090bdb5bef71d9d3c056c66e97b732" in text
    assert "Get-FileHash $setup -Algorithm SHA256" in text
    assert "ISCC=" in text


def test_codeql_init_and_analyze_use_one_version():
    """Dependabot приносит init и analyze отдельными PR, но CodeQL требует одну версию на все шаги."""
    text = (ROOT / ".github" / "workflows" / "codeql.yml").read_text(encoding="utf-8")
    versions = re.findall(r"github/codeql-action/(?:init|analyze)@([0-9a-f]{40})", text)
    assert len(versions) == 2, "в codeql.yml должны быть шаги init и analyze"
    assert len(set(versions)) == 1, "init и analyze CodeQL должны быть одной версии"
    assert versions == ["536ab0cf61cdc964bbc218ac93b5274e7c297b2c"] * 2  # v4.39.7, общий бамп

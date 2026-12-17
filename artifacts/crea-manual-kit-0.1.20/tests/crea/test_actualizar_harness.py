"""Ensayos de mantenimiento en repositorios Git desechables."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/crea"))
from actualizar_harness import prepare


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path).decode().strip()

    def write(name, content):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content.encode())
    git("init", "-q", "-b", "setup")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "core.autocrlf", "false")
    git("remote", "add", "origin", "https://example.invalid/project")
    config = {"project": {"base_branch": "example/product",
                          "repository": {"url": "https://example.invalid/project"}},
              "delivery": {"setup_branch": "example/setup"}}
    write("docs/proyecto.json", json.dumps(config))
    git("add", "docs")
    git("commit", "-qm", "initial setup")
    previous = git("rev-parse", "HEAD")
    git("checkout", "-qb", "product")
    write("notebooks_databricks/n", "notebook")
    write("jobs_databricks/j", "job")
    git("add", "jobs_databricks", "notebooks_databricks")
    git("commit", "-qm", "product")
    product = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/Example/product", product)
    git("checkout", "setup")

    def publish(extra=None):
        write("AGENTS.md", "updated")
        script = "scripts/crea/actualizar_harness.py"
        write(script, (Path(__file__).resolve().parents[2] / script).read_text(encoding="utf-8"))
        paths = ["docs/proyecto.json", "AGENTS.md", script]
        if extra:
            write(extra, "forbidden")
            paths.append(extra)
        files = []
        for name in paths:
            blob = (tmp_path / name).read_bytes()
            files.append(dict(path=name, bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest()))
        write("kit-manifest.json", json.dumps(dict(kit="crea-manual-kit", version="0.1.20", files=files)))
        git("add", "kit-manifest.json", *paths)
        git("commit", "-qm", "next setup")
        sha = git("rev-parse", "HEAD")
        git("update-ref", "refs/remotes/origin/example/setup", sha)
        return sha

    setup = publish()
    git("branch", "integrated", product)
    git("checkout", "-qb", "working", product)
    assert previous == git("merge-base", "integrated", setup)
    return git, write, product, setup, publish


def test_active_and_repeat(tmp_path, repo):
    git, write, product, setup, _ = repo
    write(".crea/local.json", "personal")
    write(".git/info/exclude", ".crea/\n")
    write("notebooks_databricks/n", "staged")
    git("add", "notebooks_databricks/n")
    write("notebooks_databricks/n", "unstaged")
    write("openspec/changes/example/tasks.md", "active")
    write("docs/hu/example/evidencia.md", "receipt")

    def snapshot():
        files = {p: p.read_bytes() for p in tmp_path.rglob("*")
                 if ".git" not in p.parts and p.is_file()}
        return (git("branch", "--show-current"), git("rev-parse", "HEAD", "integrated"),
                git("ls-files", "--stage"), files)

    before = snapshot()
    preview = prepare(tmp_path, "integrated", setup)
    assert preview["status"] == "preview" and not git("branch", "--list", preview["branch"])
    first = prepare(tmp_path, "integrated", setup, True)
    assert first["status"] == "prepared"
    branch = first["branch"]
    assert git("show", "-s", "--format=%P", branch) == product + " " + setup
    assert git("show", branch + ":AGENTS.md") == "updated"
    assert not git("diff", product, branch, "--", "jobs_databricks", "notebooks_databricks")
    assert not git("diff", setup, branch, "--", ".", ":!jobs_databricks", ":!notebooks_databricks")
    again = prepare(tmp_path, "integrated", setup, True)
    assert again["status"] == "ready" and again["combined"] == first["combined"]
    assert before == snapshot()
    git("update-ref", "refs/heads/" + branch, product)
    with pytest.raises(ValueError, match="EXISTING_BRANCH_CHANGED"):
        prepare(tmp_path, "integrated", setup, True)
    assert git("rev-parse", branch) == product


@pytest.mark.parametrize("scenario", ["moved", "hash", "personal", "product", "modified", "remote"])
def test_no_partial_update(tmp_path, repo, scenario):
    git, write, product, setup, publish = repo
    if scenario == "moved":
        setup = product
    if scenario == "hash":
        git("checkout", "setup")
        write("AGENTS.md", "INVALID")
        git("commit", "-qam", "bad hash")
        setup = git("rev-parse", "HEAD")
        git("update-ref", "refs/remotes/origin/example/setup", setup)
    if scenario in ("personal", "product"):
        git("checkout", "setup")
        setup = publish(".crea/local.json" if scenario == "personal" else "jobs_databricks/other")
    if scenario == "modified":
        write("jobs_databricks/j", "changed")
        git("commit", "-qam", "changed product")
        git("update-ref", "refs/heads/integrated", git("rev-parse", "HEAD"))
    if scenario == "remote":
        git("remote", "set-url", "origin", "https://example.invalid/other")
    before = git("show-ref")
    with pytest.raises(ValueError):
        prepare(tmp_path, "integrated", setup, True)
    assert git("show-ref") == before


def test_bootstrap_from_setup_without_switching(tmp_path, repo):
    import zipfile

    git, write, product, setup, _ = repo
    script = "scripts/crea/actualizar_harness.py"
    assert not (tmp_path / script).exists()
    git("update-ref", "refs/remotes/origin/example/setup", git("rev-parse", "setup^"))
    before = git("rev-parse", "HEAD")
    git("fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
        "--refmap=", ".", "refs/heads/setup:refs/remotes/origin/example/setup")
    assert git("rev-parse", "refs/remotes/origin/example/setup") == setup
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "setup.zip"
        git("archive", "--format=zip", "--output=" + str(archive), setup, script)
        with zipfile.ZipFile(archive) as package:
            package.extract(script, folder)
        executable = Path(folder) / script
        assert git("hash-object", "--no-filters", str(executable)) == git("rev-parse", setup + ":" + script)
        command = [sys.executable, "-B", str(executable), "--repo", str(tmp_path),
                   "--base", "integrated", "--setup-sha", setup]
        assert json.loads(subprocess.check_output(command))["status"] == "preview"
        report = json.loads(subprocess.check_output(command + ["--prepare"]))
        assert report["status"] == "prepared" and report["product"] == product
        assert git("rev-parse", "HEAD") == before and not (tmp_path / script).exists()
        assert git("rev-parse", report["combined"] + ":" + script) == git("rev-parse", setup + ":" + script)

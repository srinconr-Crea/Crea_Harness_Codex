"""Comprobaciones estáticas del producto MEDALLION. No ejecuta notebooks o jobs."""
import ast
import json
from pathlib import Path
import re
import sys
import tomllib

import yaml
import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts' / 'crea'))

from testing import medallion
CELL_SEPARATOR = "# COMMAND ----------"
NOTEBOOK_HEADER = "# Databricks notebook source"
NON_PYTHON_MAGICS = {"%sql", "%md", "%scala", "%r", "%sh", "%fs", "%run", "%bash", "%markdown"}


def test_medallion_sql_parser_checks_declared_syntax_offline(caplog):
    from testing.medallion_sql import check_sql

    assert check_sql('CREATE TABLE IF NOT EXISTS c.s.t (id BIGINT) USING DELTA')
    assert check_sql('SELECT id FROM c.s.t WHERE id > 1')
    with pytest.raises(ValueError, match='MEDALLION_SQL_INVALID'):
        check_sql('CREATE TABLE c.s.t (id BIGINT')
    assert not check_sql('CREATE OR REPLACE VIEW v WITH METRICS LANGUAGE YAML AS $$a: b$$')
    check_sql("SHOW diag_example 'fixture_marker'")
    assert 'fixture_marker' not in caplog.text


@pytest.fixture
def execution_scope(pytestconfig, tmp_path, monkeypatch):
    scope = getattr(pytestconfig, '_crea_medallion_scope', None)
    # A pristine kit has no business sources. Exercise the validators on a
    # synthetic tree only in authoring mode, never for a scoped project run.
    if scope is not None:
        return scope
    project = json.loads((ROOT / 'docs/proyecto.json').read_text(encoding='utf8'))
    if (not project['project']['setup_complete']
            and not (ROOT / medallion.BUSINESS_ROOT).exists()
            and not (ROOT / medallion.JOB_ROOT).exists()):
        business = tmp_path / medallion.BUSINESS_ROOT / 'bi_sample/gold'
        business.mkdir(parents=True)
        (business / 'sample.py').write_text('value = 1')
        (business / 'query.sql').write_text('SELECT 1 AS value')
        jobs = tmp_path / medallion.JOB_ROOT
        jobs.mkdir()
        task = {'task_key': 'sample', 'notebook_task': {
            'notebook_path': '/' + medallion.BUSINESS_ROOT + 'bi_sample/gold/sample'}}
        (jobs / 'sample.json').write_text(json.dumps({'name': 'example', 'tasks': [task]}))
        monkeypatch.setattr(sys.modules[__name__], 'ROOT', tmp_path)
    return scope


def sources_under(scope, directory, suffixes):
    if scope is None:
        return sorted(path for path in (ROOT / directory).rglob('*')
                      if path.is_file() and path.suffix in suffixes)
    paths = []
    for name, evidence in scope.items():
        if name.startswith(directory.rstrip('/') + '/') and Path(name).suffix in suffixes:
            source = medallion.safe_path(ROOT, name)
            assert source.is_file() and medallion.file_hash(source) == evidence['sha256'], name
            paths.append(source)
    if not paths:
        print(f'Sin archivos vigentes de la HU para {directory} {sorted(suffixes)}')
    return sorted(paths)


def test_product_sql_syntax(execution_scope):
    from testing.medallion_sql import check_sql, sql_sources

    paths = sources_under(execution_scope, medallion.BUSINESS_ROOT, {'.py', '.ipynb', '.sql'})
    assert paths or execution_scope is not None, 'No hay fuentes de producto para revisar SQL'
    invalid = []
    for path in paths:
        for index, sql in enumerate(sql_sources(path), 1):
            label = f'{path.relative_to(ROOT)} [{index}]'
            if sql is None:
                print(f'SQL dinámico para revisión: {label}')
                continue
            try:
                if not check_sql(sql) and sql.strip():
                    print(f'SQL sin cobertura automática: {label}')
            except ValueError:
                invalid.append(label)
    assert not invalid, 'SQL inválido: ' + ', '.join(invalid)


def check_python_cell(text, path):
    lines = text.splitlines()
    first = next((line.strip() for line in lines if line.strip()), "")
    command = first.split(maxsplit=1)[0] if first else ""
    if command.replace("%%", "%", 1) in NON_PYTHON_MAGICS:
        return
    python = "\n".join(
        "" if re.match(r"^(?:%{1,2}[A-Za-z]|!)", line) else line for line in lines
    )
    ast.parse(python, filename=path.relative_to(ROOT).as_posix())


def test_notebook_sources_and_config(execution_scope):
    paths = sources_under(execution_scope, medallion.BUSINESS_ROOT, {".py", ".ipynb", ".yml", ".yaml", ".json", ".toml"})
    assert paths or execution_scope is not None, "No hay fuentes o configuración de notebooks para comprobar"
    for path in paths:
        source = path.read_text(encoding="utf-8-sig")
        if path.suffix == ".py":
            if source.startswith(NOTEBOOK_HEADER):
                for cell in source.split("\n" + CELL_SEPARATOR):
                    check_python_cell(cell, path)
            else:
                ast.parse(source, filename=path.relative_to(ROOT).as_posix())
        elif path.suffix == ".ipynb":
            notebook = json.loads(source)
            assert isinstance(notebook.get("cells"), list), path
            metadata = notebook.get("metadata", {})
            language = metadata.get("language_info", {}).get("name", "python")
            if language.lower() == "python":
                for cell in notebook["cells"]:
                    if cell.get("cell_type") == "code":
                        contents = cell["source"]
                        check_python_cell("".join(contents), path)
        elif path.suffix == ".json":
            json.loads(source)
        elif path.suffix == ".toml":
            tomllib.loads(source)
        else:
            assert isinstance(yaml.safe_load(source), dict), path


def test_job_json_documents(execution_scope):
    paths = sources_under(execution_scope, medallion.JOB_ROOT, {'.json'})
    assert paths or execution_scope is not None, "No hay definiciones JSON de jobs para comprobar"
    for path in paths:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        assert isinstance(value, dict), path
        settings = value.get("settings", value)
        assert isinstance(settings, dict) and settings.get("name"), path


def test_silver_job_targets_are_orchestrators(execution_scope):
    business = ROOT / medallion.BUSINESS_ROOT
    for job in sources_under(execution_scope, medallion.JOB_ROOT, {'.json'}):
        for target in medallion.notebook_targets(json.loads(job.read_text(encoding='utf-8-sig'))):
            if target.endswith('/{{SILVER_NOTEBOOK}}'):
                from job_medallion import check
                assert 'SILVER_NOTEBOOK' in check(json.loads(job.read_text(encoding='utf-8-sig')))['pending']
                print(f'{job.name}: SILVER_NOTEBOOK pendiente, no ejecutable')
                continue
            relative = target.split(medallion.BUSINESS_ROOT, 1)
            if len(relative) != 2 or not medallion.SILVER_PATH.match(medallion.BUSINESS_ROOT + relative[1]):
                continue
            path = relative[1].removesuffix('.py') + '.py'
            assert re.fullmatch(medallion.ROLES['silver_orchestrator'], medallion.BUSINESS_ROOT + path), (job, target)
            assert (business / path).is_file(), (job, target)

def test_hu_product_scope_excludes_unrelated_and_includes_job_and_declared_dependency(tmp_path):
    changed = medallion.BUSINESS_ROOT + "bi_test/silver_raw/30_silver_test_orch.py"
    unrelated = medallion.BUSINESS_ROOT + "bi_other/gold/unrelated.py"
    dependency = medallion.BUSINESS_ROOT + "bi_test/shared/config.yml"
    job = medallion.JOB_ROOT + "test.json"
    for name, content in {
        changed: "pass", unrelated: "def broken(", dependency: "key: value",
        job: json.dumps({"name": "test", "notebook_task": {"notebook_path": "/" + changed[:-3]}}),
        medallion.JOB_ROOT + "unrelated.json": "invalid json",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    scope = medallion.product_scope(tmp_path, [{"path": changed, "old_path": None}], [
        {"method": "check", "criterion_id": "MEDALLION-NOTEBOOK-STATIC", "paths": [changed, dependency],
         "expected": "Configuración consumida por el orquestador"}])
    assert set(scope) == {changed, dependency, job}
    assert scope[dependency]["reason"] == "matriz:MEDALLION-NOTEBOOK-STATIC"
    assert scope[job]["reason"] == "referencia:" + changed


def test_scoped_runner_ignores_an_unrelated_invalid_notebook(tmp_path):
    """Exercise the reviewed subprocess, pytest input and received scope."""
    from shutil import copy2, copytree
    from testing import execution

    copytree(ROOT / 'scripts/crea', tmp_path / 'scripts/crea', ignore=lambda _, names:
             {'__pycache__'} & set(names))
    skill = '.agents/skills/Crea/crea-pruebas'
    copytree(ROOT / skill, tmp_path / skill)
    relative_test = Path(__file__).resolve().relative_to(ROOT)
    (tmp_path / relative_test).parent.mkdir(parents=True)
    copy2(__file__, tmp_path / relative_test)
    area = tmp_path / medallion.BUSINESS_ROOT
    area.mkdir(parents=True)
    selected = area / 'selected.py'
    selected.write_text('print(1)', encoding='utf-8')
    (area / 'unrelated.py').write_text('def invalid(', encoding='utf-8')
    scope = {selected.relative_to(tmp_path).as_posix():
             {'sha256': medallion.file_hash(selected), 'reason': 'cambio_hu'}}
    result = execution.run_process(
        tmp_path, ['python', '-B', 'scripts/crea/run_pytest.py', '-q', '-p', 'no:cacheprovider',
                   relative_test.as_posix() + '::test_notebook_sources_and_config',
                   '--crea-inventory=inventory.json'],
        sys.executable, 30, medallion_scope=json.dumps(scope).encode('ascii'))
    assert result['exit_code'] == 0, result['stdout'] + result['stderr']
    assert '1 passed' in result['stdout']

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/crea"))
spec = importlib.util.spec_from_file_location("preparador_medallion", ROOT / "scripts/crea/preparar-desarrollador.py")
prep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prep)


def test_bound_python_is_selected_first(tmp_path, monkeypatch):
    bound = tmp_path / "bound-python"
    stable = tmp_path / "stable-python"
    bound.touch()
    stable.touch()
    local = tmp_path / ".crea/local.json"
    local.parent.mkdir()
    local.write_text(json.dumps({"schema_version": "1.0", "python_executable": str(bound)}))
    monkeypatch.setattr(prep, "candidate_compatible", lambda root, python: {"status": "ready"})
    assert prep.select_python(tmp_path, [stable])["python"] == str(bound)


def test_ambiguous_candidates_require_user_path(tmp_path, monkeypatch):
    paths = [tmp_path / "a", tmp_path / "b"]
    for path in paths:
        path.touch()
    monkeypatch.setattr(prep, "candidate_compatible", lambda root, python: {"status": "ready"})
    result = prep.select_python(tmp_path, paths)
    assert result["status"] == "partial"
    assert result["reason"] == "LOCAL_INTERPRETER_AMBIGUOUS"


def test_hook_review_preserves_foreign_and_rejects_concurrent_change(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/crea"))
    from scripts.crea import observabilidad
    from scripts.crea.integrations import observability as obs
    native = tmp_path / ".codex/hooks.json"
    obs.write_atomic(tmp_path, ".codex/hooks.json", obs.canonical({"hooks": {"SessionStart": [{"hooks": [{"command": "other"}]}]}}))
    review = ".crea/observabilidad/revision/propuesta.json"
    observabilidad.prepare_hooks(tmp_path, review)
    native.write_text('{"hooks": {}, "foreign": true}')
    with pytest.raises(ValueError, match="OBS_HOOK_CONFIG_CHANGED"):
        observabilidad.apply_hooks(tmp_path, review)
    assert json.loads(native.read_text())["foreign"] is True


def test_comment_requires_explicit_request_and_does_not_retry_ambiguous(monkeypatch, tmp_path):
    from scripts.crea.integrations import azure_devops_context as azure
    calls = []
    req = {"organization": "https://dev.azure.com/example", "project_id": "00000000-0000-0000-0000-000000000001",
           "project_name": "Example", "work_item_id": 7}
    cfg = {"timeout_seconds": 5, "comments_page_size": 100, "max_comment_pages": 1}
    monkeypatch.setattr(azure, "validate", lambda *args: (tmp_path, cfg, req, tmp_path, None))
    monkeypatch.setattr(azure, "normalize_item", lambda item, request: item)

    def call(argv, timeout):
        calls.append(argv)
        if "--http-method" not in argv:
            return {"id": 7}
        if "GET" in argv:
            return {"comments": [], "count": 0, "totalCount": 0}
        raise azure.QueryFailure("timeout")

    result = azure.publish_comment("docs/proyecto.json", "request.json", "", False, call)
    assert result["status"] == "invalid_input"
    assert calls == []
    result = azure.publish_comment("docs/proyecto.json", "request.json", "Comentario", True, call)
    assert result["status"] == "unconfirmed"
    assert sum("POST" in argv for argv in calls) == 1
    assert sum("GET" in argv for argv in calls) == 2
    again = azure.publish_comment("docs/proyecto.json", "request.json", "Comentario", True, call)
    assert again["reason"] == "RECONCILIATION_REQUIRED"
    assert sum("POST" in argv for argv in calls) == 1

def test_workflow_reuses_run_and_records_missing_session(tmp_path):
    from scripts.crea.integrations import observability as obs
    first = obs.workflow(tmp_path, "hu-prueba", "start", {"captura_habilitada": True})
    second = obs.workflow(tmp_path, "hu-prueba", "start", {"captura_habilitada": True})
    assert first["run"] == second["run"]
    assert second["sesion"] == "no_proporcionada"
    obs.workflow(tmp_path, "hu-prueba", "begin", {"fase": "apply", "rol": "developer", "event_id": "dispatch-1"})
    obs.workflow(tmp_path, "hu-prueba", "begin", {"fase": "apply", "rol": "developer", "event_id": "dispatch-1"})
    marks = list((tmp_path / ".crea/observabilidad/ejecuciones/hu-prueba" / first["run"] / "marcas").glob("*.json"))
    assert len(marks) == 1
    absent = {"fase": "apply", "rol": "developer"}
    assert obs.workflow(tmp_path, "hu-prueba", "begin", absent)["event_id"] == "no_proporcionado"
    assert obs.workflow(tmp_path, "hu-prueba", "begin", absent)["event_id"] == "no_proporcionado"
    directory = tmp_path / ".crea/observabilidad/ejecuciones/hu-prueba" / first["run"]
    diagnostics = list((directory / "diagnosticos").glob("*.json"))
    assert len(diagnostics) == 1
    assert obs.read_json(diagnostics[0])["razon"] == "event_id_no_proporcionado"
    assert len(list((directory / "marcas").glob("*.json"))) == 1

def test_hook_apply_is_idempotent_and_keeps_existing_hook(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/crea"))
    from scripts.crea import observabilidad
    from scripts.crea.integrations import observability as obs

    other = {"hooks": {"SessionStart": [{"hooks": [{"command": "other"}]}]}}
    obs.write_atomic(tmp_path, ".codex/hooks.json", obs.canonical(other))
    review = ".crea/observabilidad/revision/propuesta.json"
    observabilidad.prepare_hooks(tmp_path, review)
    observabilidad.apply_hooks(tmp_path, review)
    before = (tmp_path / ".codex/hooks.json").read_bytes()
    assert observabilidad.apply_hooks(tmp_path, review)["sin_cambios"]
    assert (tmp_path / ".codex/hooks.json").read_bytes() == before
    assert json.loads(before)["hooks"]["SessionStart"][0] == other["hooks"]["SessionStart"][0]
    assert observabilidad.prepare_hooks(tmp_path)["configurado"]


def test_hook_labels_alone_do_not_prove_equivalent_configuration(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/crea"))
    from scripts.crea import observabilidad
    from scripts.crea.integrations import observability as obs

    fake = {"hooks": {event: [{"hooks": [{"statusMessage": observabilidad.HOOK_LABEL, "command": "other"}]}]
                      for event in obs.EVENTS}}
    obs.write_atomic(tmp_path, ".codex/hooks.json", obs.canonical(fake))
    assert observabilidad.prepare_hooks(tmp_path)["conflictos"]
    with pytest.raises(ValueError, match="OBS_OWN_HOOKS_ALREADY_PRESENT_OR_CONFLICT"):
        observabilidad.prepare_hooks(tmp_path, ".crea/observabilidad/revision/test.json")


def test_comment_response_accepts_comment_id_and_verifies_identity(monkeypatch, tmp_path):
    from scripts.crea.integrations import azure_devops_context as azure
    req = {"organization": "https://dev.azure.com/example", "project_id": "00000000-0000-0000-0000-000000000001",
           "project_name": "Example", "work_item_id": 7}
    cfg = {"timeout_seconds": 5, "comments_page_size": 100, "max_comment_pages": 1}
    monkeypatch.setattr(azure, "validate", lambda *args: (tmp_path, cfg, req, tmp_path, None))
    monkeypatch.setattr(azure, "normalize_item", lambda item, request: item)
    calls = []

    def call(argv, timeout):
        calls.append(argv)
        if "--http-method" not in argv:
            return {"id": 7}
        if "POST" in argv:
            return {"commentId": 9, "workItemId": 7}
        comments = ([{"id": 9, "version": 1, "text": "Comentario"}]
                    if any("POST" in row for row in calls) else [])
        return {"comments": comments, "count": len(comments), "totalCount": len(comments)}

    result = azure.publish_comment("config", "request", "Comentario", True, call)
    assert result["status"] == "verified"
    assert result["comment_id"] == 9
    assert sum("POST" in row for row in calls) == 1

def test_incompatible_versions_report_exact_expected_and_actual(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "pinned_requirements", lambda root: ([], {"pytest": "8.0", "semgrep": "1.0"}))
    monkeypatch.setattr(prep, "environment_status",
                        lambda root, python, expected: (True, {"pytest": {"required": "8.0", "actual": "7.0"},
                                                              "semgrep": {"required": "1.0", "actual": None}}))
    result = prep.candidate_compatible(tmp_path, "python")
    assert result["status"] == "partial"
    assert result["dependencies"]["pytest"] == {"required": "8.0", "actual": "7.0"}
    assert result["dependencies"]["semgrep"]["actual"] is None


def test_workflow_binds_new_sessions_idempotently(tmp_path):
    from scripts.crea.integrations import observability as obs
    first = obs.workflow(tmp_path, "hu-prueba", "start",
                         {"captura_habilitada": True, "sesion": "a", "at": "2026-12-09T12:00:01+00:00"})
    obs.workflow(tmp_path, "hu-prueba", "start",
                 {"captura_habilitada": True, "sesion": "a", "at": "2026-12-09T12:00:04+00:00"})
    again = obs.workflow(tmp_path, "hu-prueba", "start",
                         {"captura_habilitada": True, "sesion": "b", "at": "2026-12-09T12:00:02+00:00"})
    marks = list((tmp_path / ".crea/observabilidad/ejecuciones/hu-prueba" / first["run"] / "marcas").glob("*.json"))
    assert first["run"] == again["run"]
    assert len(marks) == 2
    with pytest.raises(ValueError, match="OBS_SESSION_TIME_REQUIRED"):
        obs.workflow(tmp_path, "hu-prueba", "bind", {"sesion": "c"})
    with pytest.raises(ValueError, match="OBS_SESSION_TIME_REQUIRED"):
        obs.workflow(tmp_path, "hu-prueba", "unbind", {"sesion": "a"})
    obs.workflow(tmp_path, "hu-prueba", "bind", {"sesion": "c", "at": "2026-12-09T12:00:02+00:00"})
    obs.workflow(tmp_path, "hu-prueba", "unbind", {"sesion": "c", "at": "2026-12-09T12:00:03+00:00"})
    for n in range(5):
        obs.capture(tmp_path, {"hook_event_name": "PostModelRequest", "cwd": str(tmp_path),
                              "session_id": "a", "request_id": str(n)},
                    at=f"2026-12-09T12:00:0{n}+00:00")
    obs.workflow(tmp_path, "hu-prueba", "finish", {"at": "2026-12-09T12:00:03+00:00"})
    obs.workflow(tmp_path, "hu-prueba", "finish", {"at": "2026-12-09T12:00:04+00:00"})
    cut = obs.freeze(tmp_path, "hu-prueba", first["run"])
    assert sorted(event["at"] for event in cut["eventos"]) == [
        "2026-12-09T12:00:01.000000+00:00", "2026-12-09T12:00:02.000000+00:00"]

def test_python_too_old_is_reported_before_install(tmp_path, monkeypatch):
    class Result:
        returncode = 0
        stdout = json.dumps({"python_version": [3, 10, 9], "in_venv": True, "versions": {}}).encode()

    monkeypatch.setattr(prep, "process", lambda *args, **kwargs: Result())
    in_venv, missing = prep.environment_status(tmp_path, "python", {})
    assert in_venv
    assert missing["python"] == {"required": ">=3.11", "actual": "3.10.9"}

def test_azure_rejects_wrong_project_identity():
    from scripts.crea.integrations import azure_devops_context as azure
    req = {"work_item_id": 7, "project_name": "Esperado", "organization": "https://dev.azure.com/example"}
    item = {"id": 7, "rev": 1, "url": "https://dev.azure.com/example/_apis/wit/workItems/7",
            "fields": {"System.TeamProject": "Otro"}}
    with pytest.raises(azure.QueryFailure, match="project_mismatch"):
        azure.normalize_item(item, req)


def test_azure_pagination_returns_partial_on_failed_second_page():
    from scripts.crea.integrations import azure_devops_context as azure
    req = {"organization": "https://dev.azure.com/example", "project_id": "00000000-0000-0000-0000-000000000001",
           "work_item_id": 7}
    cfg = {"timeout_seconds": 5, "comments_page_size": 1, "max_comment_pages": 2}
    calls = []

    def call(argv, timeout):
        calls.append(argv)
        if len(calls) == 1:
            return {"comments": [{"id": 1, "version": 1, "text": "uno"}],
                    "count": 1, "totalCount": 2, "continuationToken": "next"}
        raise azure.QueryFailure("forbidden")

    rows, coverage, _, errors = azure.read_comments(req, cfg, call)
    assert coverage == "partial"
    assert [item["id"] for item in rows] == [1]
    assert errors == ["forbidden"]


def test_azure_read_reuses_verified_scope_on_cli_error():
    from urllib.parse import parse_qs, urlsplit
    from scripts.crea.integrations import azure_devops_context as azure

    req = {'organization': 'https://dev.azure.com/example',
           'project_id': '00000000-0000-0000-0000-000000000001',
           'work_item_id': 42}
    cfg = {'comments_page_size': 10}
    attempted = []

    def cli(argv, timeout):
        if argv[1:3] == ['account', 'get-access-token']:
            return {'accessToken': 'synthetic.credential'}
        raise azure.QueryFailure('cli_failed')

    def get(url, token, timeout):
        assert token == 'synthetic.credential'
        parsed = urlsplit(url)
        assert parsed.hostname == 'dev.azure.com'
        assert parsed.path.endswith('/_apis/wit/workitems/42/comments')
        assert parse_qs(parsed.query)['continuationToken'] == ['opaque + token']
        return {'comments': [], 'count': 0}

    read = azure.fallback_reader(req, cfg, cli, attempted, get)
    assert read(azure.comments_argv(req, cfg, 'opaque + token'), 5)['count'] == 0
    assert attempted == [{'cli_error': 'cli_failed', 'status': 'received'}]
    with pytest.raises(azure.QueryFailure, match='rest_fallback_scope_invalid'):
        read(['az', 'devops', 'invoke', '--http-method', 'POST'], 5)

    def denied(argv, timeout):
        raise azure.QueryFailure('forbidden')

    with pytest.raises(azure.QueryFailure, match='forbidden'):
        azure.fallback_reader(req, cfg, denied, [], get)(azure.item_argv(req), 5)


def test_hooks_use_the_repository_binding_when_invoked_by_another_python(tmp_path, monkeypatch):
    import sys
    from scripts.crea import observabilidad

    interpreter = tmp_path / 'python vinculado'
    interpreter.write_bytes(b'')
    config = tmp_path / '.crea/local.json'
    config.parent.mkdir()
    config.write_text(json.dumps({'schema_version': '1.0', 'python_executable': str(interpreter)}),
                      encoding='utf-8')
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'different.exe'))
    expected, _ = observabilidad.hook_proposal(tmp_path, interpreter)
    native = tmp_path / '.codex/hooks.json'
    native.parent.mkdir()
    native.write_text(json.dumps(expected), encoding='utf-8')
    assert observabilidad.prepare_hooks(tmp_path)['configurado'] is True

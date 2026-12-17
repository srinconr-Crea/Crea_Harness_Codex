from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "crea"))
from testing import setup_evidence, medallion


def test_local_package_transfer_rejects_changed_bytes(tmp_path):
    source = tmp_path / "work"
    target = tmp_path / "setup"
    source.mkdir()
    target.mkdir()
    local = ".crea/diagnosticos/demo/evidencia-publicada/attempt-1"
    published = "docs/hu/demo/evidencia-publicada/attempt-1"
    summary = b'{"plan_id":"plan","candidate_digest":"candidate"}'
    payload = {"README.md": b"reviewed\n", "gate.json": summary, "resultados.json": summary}
    setup_evidence.publish_directory(source, local, payload)
    manifest = setup_evidence.package_manifest(published, payload, {"plan_id": "plan", "candidate_digest": "candidate"})
    setup_evidence.transfer_package(source, target, local, manifest)
    assert (target / published / "README.md").read_bytes() == payload["README.md"]
    setup_evidence.transfer_package(source, target, local, manifest)
    (source / local / "README.md").write_bytes(b"changed")
    with pytest.raises(ValueError, match="PUBLIC_EVIDENCE_HASH_MISMATCH"):
        setup_evidence.transfer_package(source, target, local, manifest)


def test_rule_coverage_rejects_selected_rule_without_criterion():
    rows = [{"criterion_id": "MEDALLION-DOCS", "method": "review", "rule_ids": ["S-041"]}]
    with pytest.raises(ValueError, match="S-042"):
        medallion.check_rule_coverage(rows, {"S-041", "S-042"}, set())


def test_context_record_rejects_unplanned_context_update(tmp_path):
    rows = [
        {"path": "docs/contexto-proyecto.md", "decision": "keep", "reason": "Sin cambios"},
        {"path": "docs/proyecto.json", "decision": "keep", "reason": "Sin cambios"}
    ]
    observed = [{"path": "jobs_databricks/JOB_NUEVO.json", "status": "A"}]
    with pytest.raises(ValueError, match="docs/contexto-proyecto.md"):
        medallion.check_context_decisions(tmp_path, rows, set(), observed, final=True)


def test_context_record_requires_a_document_diff(tmp_path):
    rows = [
        {"path": "docs/contexto-proyecto.md", "decision": "update", "reason": "Nuevo job"},
        {"path": "docs/proyecto.json", "decision": "update", "reason": "Nuevo inventario"},
    ]
    observed = [{"path": "jobs_databricks/JOB_NUEVO.json", "status": "A"}]
    with pytest.raises(ValueError, match="MEDALLION_CONTEXT_UPDATE_MISSING"):
        medallion.check_context_decisions(tmp_path, rows, {row["path"] for row in rows}, observed, final=True)


def test_public_pr_body_requires_evidence_links():
    with pytest.raises(ValueError, match="README"):
        medallion.check_pr_body("## Cambio\nHU DEMO. OpenSpec archivado.\n## Validación local\n## Diagnósticos\n## Calidad\n", kind="setup")


def test_unit_documentation_covers_changed_cases_only():
    old = "def test_case():\n    assert 1 == 1\n"
    setup_evidence.review_test_methods("test_case.py", old, old)
    changed = old.replace("1 == 1", "2 == 2")
    with pytest.raises(ValueError, match="MEDALLION_UNIT_METHOD_REQUIRED"):
        setup_evidence.review_test_methods("test_case.py", old, changed)
    documented = changed.replace("    assert", '    """Resumen: Explica el caso.\\n\\n    Cómo se prueba: Compara el valor preparado.\\n    """\n    assert')
    setup_evidence.review_test_methods("test_case.py", old, documented)


def test_reviewer_requires_each_guide_and_rule_conclusion(tmp_path):
    from testing.common import file_hash

    row = {"criterion_id": "DOCS", "method": "review", "rule_ids": ["S-042"],
           "sources": [{"path": "docs/guide.md", "section": "Comentarios"}]}
    (tmp_path / "revision.md").write_text("Bloques Raw: línea 5", encoding="utf8")
    review = {"criteria": ["DOCS"], "status": "passed", "conclusion": "Conclusión local",
              "references": [{"path": "revision.md", "sha256": file_hash(tmp_path / "revision.md")}]}
    with pytest.raises(ValueError, match="Comentarios"):
        medallion.check_review_conclusions(tmp_path, [row], {"S-042": review})
    conclusions = {"S-042": review, "DOCS:docs/guide.md#Comentarios": review}
    medallion.check_review_conclusions(tmp_path, [row], conclusions)
    (tmp_path / "revision.md").write_text("Cambiado", encoding="utf8")
    with pytest.raises(ValueError, match="REFERENCE_CHANGED"):
        medallion.check_review_conclusions(tmp_path, [row], conclusions)


def test_context_updates_and_justified_keeps_are_independently_verified(tmp_path):
    from testing.common import file_hash

    rows = [
        {"path": "docs/contexto-proyecto.md", "decision": "update", "reason": "Incluye nuevo job"},
        {"path": "docs/proyecto.json", "decision": "keep", "reason": "Ruta cubierta por el inventario vigente"},
    ]
    observed = [{"path": "jobs_databricks/JOB_NUEVO.json", "status": "A"},
                {"path": "docs/contexto-proyecto.md", "status": "M"}]
    result = medallion.check_context_decisions(tmp_path, rows, {rows[0]["path"]}, observed, final=True)
    (tmp_path / "docs").mkdir()
    docs = tmp_path / rows[0]["path"]
    review = tmp_path / "revision.md"
    docs.write_text("Nuevo job descrito", encoding="utf8")
    review.write_text("Confirmada la actualización y cobertura existente", encoding="utf8")
    ref = {"path": "revision.md", "sha256": file_hash(review)}
    evidence = {row["path"]: {"conclusion": row["reason"], "reference": ref} for row in rows}
    with pytest.raises(ValueError, match="MEDALLION_CONTEXT_DOCUMENT_REFERENCE_REQUIRED"):
        medallion.check_context_reviews(tmp_path, result, evidence)
    evidence[rows[0]["path"]]["document"] = {"path": rows[0]["path"], "sha256": file_hash(docs)}
    medallion.check_context_reviews(tmp_path, result, evidence)


def test_prepare_reuses_same_python_for_two_clones(tmp_path, monkeypatch):
    import importlib.util

    filename = Path(__file__).resolve().parents[2] / "scripts/crea/preparar-desarrollador.py"
    spec = importlib.util.spec_from_file_location("preparation", filename)
    prep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prep)
    stable = tmp_path / "personal" / "python.exe"
    stable.parent.mkdir()
    stable.touch()
    monkeypatch.setattr(prep, "environment_status", lambda root, python, expected: (True, {}))
    monkeypatch.setattr(prep, "verify_semgrep", lambda root, python: True)
    def no_pip(*args, **kwargs):
        pytest.fail("A compatible environment should not invoke pip")
    monkeypatch.setattr(prep, "process", no_pip)
    for name in ("clone_a", "clone_b"):
        root = tmp_path / name
        root.mkdir()
        (root / "requirements-validation.txt").write_text("PyYAML==6.0.3", encoding="utf8")
        (root / "requirements-sast-local.txt").write_text("semgrep==1.141.0", encoding="utf8")
        result = prep.prepare(root, str(stable), install=True, apply_binding=True)
        assert result["status"] == "ready" and not result["installed"]
        assert prep.binding(root)["python_executable"] == str(stable)
        prep.bind(root, str(stable), "medallion-personal", apply=True)
        prep.prepare(root, str(stable), install=True, apply_binding=True)
        assert prep.binding(root)["databricks_profile"] == "medallion-personal"
    monkeypatch.setattr(prep, "environment_status", lambda *args: (True, {"semgrep": {"required": "1.141.0", "actual": None}}))
    assert prep.prepare(root, str(stable))["status"] == "partial"
    monkeypatch.setattr(prep, "environment_status", lambda *args: (False, {"semgrep": {"required": "1.141.0", "actual": None}}))
    with pytest.raises(ValueError, match="INSTALL_REQUIRES_PERSONAL_VENV"):
        prep.prepare(root, str(stable), install=True)


def test_pr_requires_links_to_exact_setup_branch(tmp_path):
    repository = "https://dev.azure.com/org/project/_git/repo"
    project = {"project": {"repository": {"url": repository}}, "delivery": {"setup_branch": "example/setup"}}
    body = """## Cambio
HU DEMO. [OpenSpec](https://example.com/archive/demo)
## Validación local
Pasó el gate.
## Diagnósticos
Semgrep ejecutado.
## Calidad
Pendiente de Calidad. {link}
"""
    feature = "feature/dev/demo"
    auxiliary = feature + "-setup"
    archive = "docs/hu/demo/evidencia-publicada/attempt-1"
    def artifact(path, branch):
        return f"[evidencia]({repository}?path=/{path}&version=GB{branch})"
    product = {"source_branch": feature, "body": body.format(link=artifact("docs/hu/demo/entrega-calidad.md", auxiliary))}
    setup = {"source_branch": auxiliary, "target_branch": "example/setup",
             "body": body.format(link=artifact(archive + "/README.md", auxiliary))}
    medallion.check_setup_pr(project, product, setup, {"path": archive}, "demo")
    setup["body"] = setup["body"].replace(auxiliary, feature + "_trabajo")
    with pytest.raises(ValueError, match="MEDALLION_PR_EXPECTED_ARTIFACT_LINK"):
        medallion.check_setup_pr(project, product, setup, {"path": archive}, "demo")


def test_matrix_needs_specific_notebook_and_shared_requirements():
    paths = ["notebooks_databricks/business_layer/bi_demo/silver_raw/30_silver_raw_demo_nb.py",
             "notebooks_databricks/business_layer/bi_demo/shared/utils.py"]
    requirements = medallion.closure_requirements(paths)
    rows = [{"criterion_id": "DOCS", "method": "review", "rule_ids": ["S-042"],
             "sources": [{"path": path, "section": "a"} for path, section in sorted(requirements)]}]
    with pytest.raises(ValueError, match="titula las celdas"):
        medallion.check_rule_coverage(rows, {"S-042"}, requirements)
    rows[0]["sources"] = [{"path": path, "section": section} for path, section in sorted(requirements)]
    medallion.check_rule_coverage(rows, {"S-042"}, requirements)


def test_copy_uses_authorized_paths_and_revalidates_candidate(tmp_path, monkeypatch):
    import entrega
    import transiciones
    from testing import git_adapter, workflow
    from testing.common import digest

    root = tmp_path / "root"
    setup = tmp_path / "setup"
    root.mkdir()
    setup.mkdir()
    package = {"path": "docs/hu/demo/evidencia-publicada/attempt-1", "plan_id": "plan",
               "candidate_digest": "candidate", "local_path": ".crea/local", "files": [{"path": "README.md"}]}
    handoff = {"identity": {"change": "demo"},
               "scope": {"candidate_digest": "candidate", "moves": [], "approved_paths": ["README.md"]},
               "evidence": {"delivery": {}, "medallion_setup_pr": {"source_branch": "feature/dev/demo-setup"},
                            "tests": {"plan": "plan", "results": "results"}},
               "continuation": {}}
    monkeypatch.setattr(git_adapter, "handoff_context", lambda h: {"change": "demo"})
    monkeypatch.setattr(transiciones, "handoff_delivery_digest", lambda h: "approved-digest")
    monkeypatch.setattr(transiciones, "reference", lambda root, key, moves: key)
    monkeypatch.setattr(entrega, "read", lambda path: {})
    monkeypatch.setattr(medallion, "check_setup_pr", lambda *args: None)
    monkeypatch.setattr(entrega, "setup_checkout", lambda *args: None)
    monkeypatch.setattr(entrega, "validate_feature", lambda project, feature: feature)
    monkeypatch.setattr(setup_evidence, "resolve_package", lambda *args: package)
    ran = []
    monkeypatch.setattr(setup_evidence, "transfer_package", lambda *args: ran.append(args))
    project = {"validation": {"testing": {"policy_path": "policy.json", "execution_path": "execution.json"}}}
    handoff["continuation"]["authorization"] = {
        "actions": ["commit"], "context_digest": digest({"change": "demo"}),
        "candidate_digest": "candidate", "delivery_digest": "approved-digest", "response_ref": "response",
    }
    monkeypatch.setattr(workflow, "gate", lambda *args: {"plan_id": "plan", "status": "blocked"})
    with pytest.raises(ValueError, match="CURRENT_LOCAL_GATE_REQUIRED"):
        entrega.copy_setup_package(root, setup, project, handoff)
    assert not ran
    monkeypatch.setattr(workflow, "gate", lambda *args: {"plan_id": "plan", "status": "passed"})
    assert entrega.copy_setup_package(root, setup, project, handoff) == package
    assert len(ran) == 1


def test_planning_preview_separates_future_inputs_from_execution(tmp_path):
    import json
    from testing import workflow
    from testing.common import KIT

    policy = json.loads((KIT / 'docs/plantillas/policy-medallion.example.json').read_bytes())
    config = json.loads((KIT / 'docs/proyecto.json').read_bytes())
    policy['setup_complete'] = True
    path = tmp_path / config['validation']['testing']['policy_path']
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(policy), encoding='utf-8')
    tests = 'tests/hu/synthetic/test_case.py'
    planned = {'id': 'unit-synthetic', 'criteria': ['CA01'], 'future_inputs': [tests]}
    scope = {'base': 'synthetic-base', 'approved_paths': [tests], 'planned_checks': [planned]}
    rows = [{'criterion_id': 'CA01', 'method': 'check'}]
    preview = workflow.preview_coverage(tmp_path, config, {'scope': scope}, rows)
    assert preview['status'] == 'preview_ready'
    assert preview['executable'] is False
    assert preview['planned_checks'] == [planned]
    with pytest.raises(ValueError, match='PLANNED_CHECK_NOT_MATERIALIZED'):
        workflow.materialized_checks(tmp_path, policy, scope)
    check = {'id': planned['id'], 'configured': True, 'argv': ['python', tests],
             'environment': 'local', 'effect': 'local_execution',
             'criteria': planned['criteria'], 'inputs': [tests]}
    policy['checks'].append(check)
    with pytest.raises(ValueError, match='PLANNED_CHECK_INPUT_NOT_MATERIALIZED'):
        workflow.materialized_checks(tmp_path, policy, scope)
    (tmp_path / tests).parent.mkdir(parents=True)
    (tmp_path / tests).write_text('def test_case(): pass\n', encoding='utf-8')
    assert workflow.materialized_checks(tmp_path, policy, scope) == {'unit-synthetic'}


def test_planning_preview_does_not_hide_an_unclassified_path(tmp_path):
    import json
    from testing import workflow
    from testing.common import KIT

    policy = json.loads((KIT / 'docs/plantillas/policy-medallion.example.json').read_bytes())
    config = json.loads((KIT / 'docs/proyecto.json').read_bytes())
    policy['setup_complete'] = True
    path = tmp_path / config['validation']['testing']['policy_path']
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(policy), encoding='utf-8')
    planned = {'id': 'unit-synthetic', 'criteria': ['CA01'],
               'future_inputs': ['tests/hu/synthetic/test_case.py']}
    scope = {'base': None, 'approved_paths': ['unknown.bin'], 'planned_checks': [planned]}
    preview = workflow.preview_coverage(tmp_path, config, {'scope': scope}, [])
    assert preview['status'] == 'blocked'
    assert 'UNCLASSIFIED_PATH: unknown.bin' in preview['blockers']
    assert any(error.startswith('PLANNED_INPUT_MUST_BE_NEW_AND_APPROVED:') for error in preview['blockers'])


def test_closing_bundle_keeps_reports_out_of_tested_tree_and_ready_to_read(tmp_path, monkeypatch):
    from entrega import prepare_setup_package
    from testing import git_adapter
    from testing.common import file_hash
    import entrega

    root = tmp_path / "work"
    root.mkdir()
    git_adapter.git(root, "init", "-q")
    (root / ".gitignore").write_text(".crea/\n", encoding="utf-8")
    (root / "logic.py").write_text("value = 3\n", encoding="utf-8")
    git_adapter.git(root, "add", "--", ".gitignore", "logic.py")
    git_adapter.git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture.invalid", "commit", "-qm", "baseline")
    tree_before = git_adapter.observe(root)
    directory = "docs/hu/demo/evidencia-publicada/attempt-1"
    ids = {"plan_id": "plan", "candidate_digest": "candidate"}
    handoff = {"identity": {"change": "demo", "hu_id": "demo", "sender": "reviewer", "phase": "revision"},
               "scope": {"candidate_digest": "candidate"}, "result": {"status": "ready_for_archive"},
               "evidence": {"tests": {}}}
    project = {"project": {"name": "Demo", "repository": {"provider": "local"}}}
    monkeypatch.setattr(entrega, "validate_feature", lambda project, feature: feature)
    monkeypatch.setattr(entrega, "verified_remote", lambda root, project: None)
    monkeypatch.setattr(setup_evidence, "build_package", lambda *args: (
        directory,
        {"README.md": b"# Tests\n", "gate.json": setup_evidence.json_bytes({**ids, "status": "passed"}),
         "resultados.json": setup_evidence.json_bytes({**ids, "records": []})},
        ids))
    result = prepare_setup_package(root, project, handoff, "feature/demo/test")
    readme = result["readme"]
    assert (root / readme["path"]).read_bytes() == b"# Tests\n"
    assert file_hash(root / readme["path"]) == readme["sha256"]
    assert result["observabilidad"]["estado_captura"] == "desactivada"
    assert git_adapter.observe(root) == tree_before
    assert not (root / "docs/hu/demo/observabilidad.json").exists()
    assert prepare_setup_package(root, project, handoff, "feature/demo/test") == result

    target = tmp_path / "setup"
    target.mkdir()
    setup_evidence.transfer_package(root, target, result["local_path"], result)
    assert (target / directory / "observabilidad.md").is_file()
    report = root / result["local_path"] / "observabilidad.md"
    report.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="PUBLIC_EVIDENCE_HASH_MISMATCH: observabilidad.md"):
        setup_evidence.verify_package(root, result["local_path"], result)


def test_package_rejects_observability_from_another_candidate(tmp_path):
    from integrations import observability as obs

    ids = {"plan_id": "plan", "candidate_digest": "candidate"}
    directory = "docs/hu/demo/evidencia-publicada/attempt-1"
    local = setup_evidence.local_directory(directory)
    reports, observation = obs.rendered_reports(obs.freeze(tmp_path, "demo", evidence={
        "plan_id": "different", "candidate_digest": "different",
    }))
    payload = {"README.md": b"# Tests\n", "gate.json": setup_evidence.json_bytes(ids),
               "resultados.json": setup_evidence.json_bytes(ids), **reports}
    setup_evidence.publish_directory(tmp_path, local, payload)
    manifest = setup_evidence.package_manifest(directory, payload, ids)
    with pytest.raises(ValueError, match="PUBLIC_EVIDENCE_OBSERVABILITY_MISMATCH"):
        setup_evidence.verify_package(tmp_path, local, {**manifest, "observabilidad": observation})

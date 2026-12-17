import json
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from scripts.crea.integrations import observability as obs


def marker(root, operation, **fields):
    return obs.mark(root, "hu-prueba", "run-1", operation, fields)


def event(root, name, at, **fields):
    return obs.capture(root, {"cwd": str(root), "hook_event_name": name, **fields}, at=at)


def request(root, side, at, **fields):
    payload = {"session_id": "root", "thread_id": "child", "agent_id": "child",
               "request_id": "private-id", "attempt_number": 1, "model": "gpt-6.2-sol"}
    return event(root, side + "ModelRequest", f"2026-12-09T12:00:{at:02d}Z",
                 **(payload | fields))


def test_hooks_disabled_still_generates_both_reports(tmp_path):
    result = obs.generate(tmp_path, "hu-prueba")
    folder = tmp_path / "docs/hu/hu-prueba"
    assert set(result["files"]) == {"observabilidad.json", "observabilidad.md"}
    data = json.loads((folder / "observabilidad.json").read_bytes())
    assert data["calidad_medicion"]["estado_captura"] == "desactivada"
    assert data["totales"]["tokens"]["total_tokens"] is None
    assert (folder / "observabilidad.md").read_bytes().decode().count("Desactivada") == 1
    assert obs.generate(tmp_path, "hu-prueba") == result
    schema = Path(__file__).resolve().parents[2] / "docs/plantillas/observabilidad.schema.json"
    Draft202012Validator(json.loads(schema.read_bytes())).validate(data)


def test_windows_preview_and_owned_reversal_preserve_other_hooks(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts/crea"))
    from scripts.crea import observabilidad

    root = tmp_path / "Checkout con espacios"
    native = ".codex/hooks.json"
    other = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "databricks"}]}]}}
    obs.write_atomic(root, native, obs.canonical(other))
    obs.write_atomic(root, ".codex/config.toml", b'[hooks]\n')
    review = ".crea/observabilidad/revision/propuesta.json"
    preview = observabilidad.prepare_hooks(root, review)
    assert preview["configurado"] is False
    assert obs.read_json(root / native) == other
    merged = obs.read_json(root / review)
    assert merged["hooks"]["SessionStart"][0] == other["hooks"]["SessionStart"][0]
    command = merged["hooks"]["SessionStart"][1]["hooks"][0]["commandWindows"]
    assert "Checkout con espacios" in b64decode(command.rsplit(" ", 1)[-1]).decode("utf-16le")
    (root / native).write_bytes(obs.canonical(merged))
    restored = ".crea/observabilidad/revision/restaurado.json"
    observabilidad.prepare_hooks(root, restored, review + ".receipt.json")
    assert obs.read_json(root / restored) == other


def test_interleaved_attempt_preserves_its_original_phase(tmp_path):
    marker(tmp_path, "start", captura_habilitada=True, proyecto="MEDALLION")
    marker(tmp_path, "bind", sesion="root")
    marker(tmp_path, "begin", fase="apply", rol="developer", agente="child", at="2026-12-09T12:00:00Z")
    marker(tmp_path, "end", fase="apply", rol="developer", agente="child", at="2026-12-09T12:00:04Z")
    marker(tmp_path, "begin", fase="verify", rol="reviewer", agente="child", at="2026-12-09T12:00:04Z")
    request(tmp_path, "Pre", 2, prompt="private-prompt")
    request(tmp_path, "Post", 5, status="completed", token_usage={"total_tokens": 8, "reasoning_output_tokens": 0})
    cut = obs.freeze(tmp_path, "hu-prueba", "run-1")
    report = obs.report(cut)
    apply = next(group for group in report["desgloses"]["por_fase"] if group["fase"] == "apply")
    assert apply["tokens"]["total_tokens"] == 8
    assert apply["duracion_intentos_ms"] == 3000
    assert report["totales"]["tokens"]["reasoning_output_tokens"] == 0
    assert "private-prompt" not in obs.canonical(cut).decode()
    assert "private-id" not in obs.canonical(cut).decode()


def test_duplicate_conflict_retry_and_cancellation(tmp_path):
    marker(tmp_path, "start", captura_habilitada=True)
    marker(tmp_path, "bind", sesion="root")
    request(tmp_path, "Pre", 1)
    request(tmp_path, "Post", 3, status="completed", token_usage={"total_tokens": 4})
    request(tmp_path, "Post", 3, status="completed", token_usage={"total_tokens": 4})
    request(tmp_path, "Pre", 4, attempt_number=2)
    request(tmp_path, "Post", 7, attempt_number=2, status="cancelled")
    request(tmp_path, "Post", 8, attempt_number=2, status="cancelled")
    data = obs.report(obs.freeze(tmp_path, "hu-prueba", "run-1"))
    assert data["estabilidad"]["duplicados"] == 1
    assert data["estabilidad"]["conflictos"] == 1
    assert data["estabilidad"]["reintentos"] == 1
    assert data["totales"]["duracion_intentos_ms"] == 2000
    assert data["totales"]["tokens"]["total_tokens"] == 4


def test_parallel_events_and_cross_story_sessions(tmp_path):
    marker(tmp_path, "start", captura_habilitada=True)
    marker(tmp_path, "bind", sesion="root")
    obs.mark(tmp_path, "hu-otra", "run-2", "start", {"captura_habilitada": True})
    obs.mark(tmp_path, "hu-otra", "run-2", "bind", {"sesion": "other"})
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda n: request(tmp_path, "Post", n,
                    request_id=f"req-{n}", status="completed", token_usage={"total_tokens": 1}), range(12)))
    request(tmp_path, "Post", 15, session_id="other", status="completed", token_usage={"total_tokens": 60})
    assert obs.report(obs.freeze(tmp_path, "hu-prueba", "run-1"))["totales"]["tokens"]["total_tokens"] == 12
    assert obs.report(obs.freeze(tmp_path, "hu-otra", "run-2"))["totales"]["tokens"]["total_tokens"] == 60
    with pytest.raises(ValueError):
        obs.freeze(tmp_path, "../otra", "run-1")


def test_quota_and_cost_require_attributable_evidence():
    samples = [{"bucket": "codex", "window_minutes": 300, "resets_at": reset, "used_pct": pct,
                "at": at, "source": "declarada"}
               for pct, at, reset in [(10, "2026-12-09T11:00:00Z", "2026-12-09T15:00:00Z"),
                                      (15, "2026-12-09T12:00:00Z", "2026-12-09T15:00:00Z")]]
    assert obs.quota({"lecturas": samples})["atribuible_hu_pp"] is None
    assert obs.quota({"lecturas": samples, "evidencia_aislamiento": "docs/hu/hu-prueba/evidencia.md"})["atribuible_hu_pp"] == 5
    samples[1]["resets_at"] = "2026-12-09T17:00:00Z"
    assert obs.quota({"lecturas": samples, "evidencia_aislamiento": "docs/hu/hu-prueba/evidencia.md"})["variacion_cuenta_pp"] is None
    rows = [{"modelo": "gpt-6.2-sol", "at": "2026-12-09T12:00:00.000000+00:00",
             "tokens": dict(input_tokens=100, cached_input_tokens=20, cache_write_input_tokens=10, output_tokens=5)}]
    rate = {"proveedor": "openai", "moneda": "USD", "nivel_servicio": "standard",
            "modelo": "gpt-6.2-sol", "vigente_desde": "2026-12-09T00:00:00Z", "vigente_hasta": "2026-12-10T00:00:00Z",
            "fuente": "docs/hu/hu-prueba/tarifa.json",
            "por_millon": {"entrada": 2, "salida": 8, "cache_lectura": 1, "cache_escritura": 3}}
    assert obs.costs({"tarifa": rate}, rows, "openai")["estimado_api"] == "0.00023"
    assert obs.costs({"tarifa": rate}, rows, "other")["estimado_api"] is None


def test_closing_report_reuses_verified_candidate_and_protects_approved_bytes(tmp_path):
    base = ".crea/diagnosticos/hu-prueba/paquete"
    info = {"plan_id": "plan", "candidate_digest": "candidate"}
    obs.write_atomic(tmp_path, f"{base}/gate.json", obs.canonical({"plan_id": "plan", "status": "passed"}))
    obs.write_atomic(tmp_path, f"{base}/resultados.json", obs.canonical({**info, "records": []}))
    project = {"project": {"name": "MEDALLION"}, "inventory": {"observed_kit_version": "0.1.9"}}
    handoff = {"identity": {"change": "hu-prueba", "hu_id": 11}, "scope": {"candidate_digest": "candidate"},
               "result": {"status": "ready_for_archive"}, "evidence": {"tests": {}}}
    manifest = {**info, "local_path": base, "files": []}
    result = obs.closing_report(tmp_path, project, handoff, manifest)
    case = tmp_path / "docs/hu/hu-prueba"
    saved = (case / "observabilidad.json").read_bytes()
    data = json.loads(saved)
    assert data["calidad"]["gate_local"] == "passed"
    assert data["trazabilidad"]["candidate_digest"] == "candidate"
    assert data["identificacion"]["hu"] == "11"
    with pytest.raises(ValueError, match="OBS_FOREIGN_CANDIDATE_EVIDENCE"):
        obs.closing_report(tmp_path, project, handoff, manifest | {"candidate_digest": "other"})
    other_root = tmp_path / "equivalent-checkout"
    assert obs.emit(other_root, obs.load_cut(tmp_path, result["corte_sha256"])) == result
    marker(tmp_path, "start", captura_habilitada=True)
    marker(tmp_path, "bind", sesion="root")
    request(tmp_path, "Post", 10, status="completed", token_usage={"total_tokens": 12})
    assert obs.closing_report(tmp_path, project, handoff, manifest) == result
    with pytest.raises(ValueError, match="OBS_EXISTING_CUT_REVIEW_REQUIRED"):
        obs.generate(tmp_path, "hu-prueba", evidence={"proyecto": "other"})
    assert (case / "observabilidad.json").read_bytes() == saved

def test_workflow_capture_defaults_on_and_explicit_opt_out_applies_to_events(tmp_path):
    story = "hu-preferencia"
    started = obs.workflow(tmp_path, story, "start", {"sesion": "root", "at": "2026-12-09T12:00:01Z"})
    assert obs.freeze(tmp_path, story)["contexto"]["captura_habilitada"] is True
    assert request(tmp_path, "Post", 2)
    stopped = obs.workflow(tmp_path, story, "start", {
        "sesion": "root", "at": "2026-12-09T12:00:03Z", "captura_habilitada": False})
    assert stopped["run"] == started["run"]
    obs.workflow(tmp_path, story, "start", {"sesion": "root", "at": "2026-12-09T12:00:04Z"})
    assert not request(tmp_path, "Post", 5)
    assert len(obs.freeze(tmp_path, story)["eventos"]) == 1


def test_workflow_migrates_a_legacy_false_from_the_resume_time(tmp_path):
    story = "hu-heredada"
    prefix = f"{obs.STATE}/ejecuciones/{story}"
    obs.write_atomic(tmp_path, f"{prefix}/activa.json", obs.canonical({"run": "original"}))
    obs.write_atomic(tmp_path, f"{prefix}/original/inicio.json",
                     obs.canonical({"change": story, "run": "original", "captura_habilitada": False}))
    obs.mark(tmp_path, story, "original", "bind", {"sesion": "root", "at": "2026-12-09T12:00:01Z"})
    obs.workflow(tmp_path, story, "start", {"sesion": "root", "at": "2026-12-09T12:00:03Z"})
    assert not request(tmp_path, "Post", 2)
    assert request(tmp_path, "Post", 4)
    cut = obs.freeze(tmp_path, story)
    assert cut["contexto"]["captura_habilitada"] is True
    assert [x["at"][11:19] for x in cut["eventos"]] == ["12:00:04"]

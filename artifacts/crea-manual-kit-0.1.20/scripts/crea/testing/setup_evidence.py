"""Produce un expediente público del gate revisado, sin publicar en Git."""
import ast
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import rmtree
from uuid import uuid4
from xml.etree import ElementTree as ET

from . import git_adapter, medallion, workflow
from .common import digest, read, resolve_reference, safe_path
from .evidence_summary import TestSources, collect_cases, public_prose, render_summary, verified_inventory


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("INVALID_PUBLIC_EVIDENCE_LABEL")
    return value


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def public_junit(path, record):
    tree = ET.parse(path)
    suite = ET.Element("testsuite", {
        "name": label(record["check_id"]), "tests": str(record["collected"]),
        "failures": str(record["failed"]), "skipped": str(record["skipped"]),
    })
    for case in tree.iter("testcase"):
        attributes = {}
        for name in ("name", "classname"):
            value = case.get(name, "").split("[", 1)[0]
            if re.fullmatch(r"[A-Za-z0-9_.-]+", value):
                attributes[name] = value
        ET.SubElement(suite, "testcase", attributes)
    return ET.tostring(suite, encoding="utf-8", xml_declaration=True) + b"\n"


def diagnostic(root, change, attempt, technique, ids):
    path = safe_path(root, f".crea/diagnosticos/{change}/attempt-{attempt}/{technique}.json")
    if not path.is_file():
        return None
    try:
        report = read(path)
        original_digest = report.pop("report_digest", None)
        if (report.get("schema_version") != "1.0" or report.get("mode") != "informative"
                or report.get("technique") != technique or digest(report) != original_digest
                or any(report[key] != value for key, value in ids.items())):
            return None
        result = {"schema_version": "1.0", "mode": "informative", "technique": technique,
                  **ids, "status": label(report["status"])}
        if "reason" in report:
            result["reason"] = label(report["reason"])
        if technique == "sast":
            result["targets"] = [relative_path(root, name) for name in report.get("targets", [])]
            result["omitted"] = [
                {"path": relative_path(root, row["path"]), "reason": label(row["reason"])}
                for row in report.get("omitted", [])
            ]
            result["findings"] = [
                {"path": relative_path(root, row["path"]), "rule_id": label(row["rule_id"]),
                 "line": int(row["line"]), "severity": label(row["severity"])}
                for row in report.get("findings", [])
            ]
        if technique == "mutation":
            if "baseline" in report:
                result["baseline"] = label(report["baseline"])
            result["mutants"] = []
            for row in report.get("mutants", []):
                mutant = {key: label(row[key]) for key in ("id", "criterion", "status") if key in row}
                if "path" in row:
                    mutant["path"] = relative_path(root, row["path"])
                if type(row.get("line")) is int and row["line"] > 0:
                    mutant["line"] = row["line"]
                nodeid = row.get("nodeid", "").split("[", 1)[0]
                if re.fullmatch(r"[A-Za-z0-9_./ -]+\.py(?:::[A-Za-z_][A-Za-z0-9_]*)+", nodeid):
                    mutant["nodeid"] = nodeid
                for key in ("public_change", "expected_failure"):
                    if isinstance(row.get(key), str) and row[key].strip():
                        mutant[key] = public_prose(row[key])
                result["mutants"].append(mutant)
        result["source_report_digest"] = original_digest
        return result
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def relative_path(root, name):
    safe_path(root, name)
    if any(not re.fullmatch(r"[A-Za-z0-9_. /-]+", part) for part in Path(name).parts):
        raise ValueError("UNSAFE_PUBLIC_EVIDENCE_PATH")
    return name


OBSERVABILITY_FILES = frozenset({"observabilidad.json", "observabilidad.md"})


def public_evidence_filename(name):
    return re.fullmatch(
        r"README\.md|(?:gate|resultados|sast|mutation|observabilidad)\.json|"
        r"observabilidad\.md|junit-[A-Za-z0-9_.-]+\.xml", name
    ) is not None


def publish_directory(root, directory, files):
    destination = safe_path(root, directory)
    if destination.exists():
        expected = set(files)
        if (not destination.is_dir() or {item.name for item in destination.iterdir()} != expected
                or any(safe_path(root, f"{directory}/{name}").read_bytes() != data
                       for name, data in files.items())):
            raise ValueError("PUBLIC_EVIDENCE_ALREADY_EXISTS_WITH_DIFFERENT_CONTENT")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Inherit the destination parent's ACL. A mode-0700 temporary directory
    # prevents the Windows sandbox from reading the bundle even after rename.
    prepared = destination.parent / (".evidence-" + uuid4().hex[:12])
    prepared.mkdir()
    try:
        for name, data in files.items():
            if not public_evidence_filename(name):
                raise ValueError("INVALID_PUBLIC_EVIDENCE_FILE")
            (prepared / name).write_bytes(data)
        prepared.rename(destination)
    finally:
        if prepared.exists():
            if prepared.resolve() != prepared:
                raise ValueError("UNSAFE_PUBLIC_EVIDENCE_TEMPORARY")
            rmtree(prepared)


def check_unit_documentation(root, base, change):
    prefix = f"tests/hu/{change}/"
    observed = git_adapter.collect(root, base, [])['changes']
    for name in sorted({row['path'] for row in observed if row['path'].startswith(prefix)
                        and row['path'].endswith('.py')}):
        current = safe_path(root, name)
        if not current.is_file():
            continue
        previous_names = {row['old_path'] for row in observed if row['path'] == name and row.get('old_path')}
        previous_name = next(iter(previous_names)) if len(previous_names) == 1 else name
        try:
            prior = git_adapter.git(root, 'show', f'{base}:{previous_name}', '--').decode('utf-8-sig')
        except ValueError:
            prior = ''
        review_test_methods(name, prior, current.read_text(encoding='utf-8-sig'))


def review_test_methods(name, prior, current):
    def functions(source):
        tree = ast.parse(source)
        sections = [(node.name, node.body) for node in tree.body if isinstance(node, ast.ClassDef)]
        sections.append(('', tree.body))
        return {(owner, node.name): node for owner, nodes in sections for node in nodes
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test_')}

    old = functions(prior)
    for key, node in functions(current).items():
        if key in old and ast.dump(old[key]) == ast.dump(node):
            continue
        lines = (ast.get_docstring(node) or '').splitlines()
        if (not lines or not re.fullmatch(r'Resumen:\s+\S.*', lines[0])
                or not any(re.fullmatch(r'Cómo se prueba:\s+\S.*', line.strip()) for line in lines)):
            raise ValueError(f"MEDALLION_UNIT_METHOD_REQUIRED: {name}:{node.lineno}")


def build_package(root, project, handoff, links=None):
    root = Path(root).resolve()
    validation = project["validation"]
    if not validation.get("local_tests_with_quality_handoff"):
        raise ValueError("MEDALLION_LOCAL_POLICY_REQUIRED")
    if handoff["result"]["status"] not in ("passed", "ready_for_archive"):
        raise ValueError("REVIEWED_HANDOFF_REQUIRED")
    refs = handoff["evidence"]["tests"]
    if not refs or not all(ref.get("sha256") for ref in refs.values()):
        raise ValueError("HASHED_TEST_REFERENCES_REQUIRED")
    plan, results = (read(resolve_reference(root, refs[k])) for k in ("plan", "results"))
    identity = plan["provenance"]["execution_resolution"]
    change, attempt = identity["change"], identity["attempt"]
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (change, attempt)):
        raise ValueError("INVALID_EVIDENCE_ATTEMPT")
    case = f"docs/hu/{change}"
    attempt_dir = f"{case}/pruebas/attempt-{attempt}"
    if (change != handoff["identity"]["change"]
            or refs["plan"]["path"] != f"{attempt_dir}/plan.json"
            or refs["results"]["path"] != f"{attempt_dir}/resultados.json"):
        raise ValueError("EVIDENCE_ATTEMPT_PATH_MISMATCH")
    ids = {key: plan[key] for key in ("plan_id", "candidate_digest")}
    if (handoff["scope"]["candidate_digest"] != ids["candidate_digest"]
            or any(results[key] != value for key, value in ids.items())):
        raise ValueError("REVIEWED_CANDIDATE_MISMATCH")
    settings = validation["testing"]
    gate = workflow.gate(root, safe_path(root, settings["policy_path"]),
                         safe_path(root, settings["execution_path"]), plan, results)
    if gate["status"] != "passed" or gate["plan_id"] != ids["plan_id"]:
        raise ValueError("CURRENT_LOCAL_GATE_REQUIRED")

    strict = medallion.closure_controls_enabled(root, project, handoff['scope'].get('base'))
    if strict:
        base = handoff['scope'].get('base')
        if not base:
            raise ValueError('MEDALLION_EVIDENCE_BASE_REQUIRED')
        check_unit_documentation(root, base, change)
    directory = f"{case}/evidencia-publicada/attempt-{attempt}"
    files = {"gate.json": json_bytes(gate)}
    source = TestSources(root)
    public_records = []
    for record in results["records"]:
        name = label(record["check_id"])
        junit_name = f"junit-{name}.xml"
        receipts = [ref for ref in record["evidence"] if ref["path"] == f"{attempt_dir}/{junit_name}"]
        if len(receipts) != 1 or not receipts[0].get("sha256"):
            raise ValueError("VERIFIED_JUNIT_REQUIRED")
        files[junit_name] = public_junit(resolve_reference(root, receipts[0]), record)
        inventory = verified_inventory(root, record, f"{attempt_dir}/inventory-{name}.json")
        public_records.append({
            "check_id": name, "status": label(record["status"]),
            **{key: record[key] for key in ("collected", "executed", "failed", "skipped")},
            "junit": junit_name, "junit_source_sha256": receipts[0]["sha256"],
            "cases": collect_cases(inventory, source),
        })
    files["resultados.json"] = json_bytes({"schema_version": "1.0", **ids, "records": public_records})
    reports = {}
    for technique in ("sast", "mutation"):
        report = diagnostic(root, change, attempt, technique, ids)
        if report is not None:
            if strict and technique == "mutation" and any(
                    not item.get("public_change") or not item.get("expected_failure")
                    for item in report.get("mutants", [])):
                raise ValueError("MEDALLION_MUTATION_METHOD_REQUIRED")
            reports[technique] = report
            files[f"{technique}.json"] = json_bytes(report)
    files["README.md"] = render_summary(attempt, ids, gate, public_records, reports, links).encode("utf-8")
    return directory, files, ids


def package_manifest(directory, files, ids):
    return {"status": "exported", **ids, "path": directory,
            "files": [{"path": f"{directory}/{name}", "sha256": sha256(data).hexdigest()}
                      for name, data in sorted(files.items())]}


def local_directory(published):
    match = re.fullmatch(r"docs/hu/([A-Za-z0-9_-]+)/evidencia-publicada/(attempt-[A-Za-z0-9_-]+)", published)
    if not match:
        raise ValueError("INVALID_PUBLIC_EVIDENCE_PATH")
    change, attempt = match.groups()
    return f".crea/diagnosticos/{change}/evidencia-publicada/{attempt}"


def verify_package(root, local, manifest):
    directory = manifest["path"]
    if local != local_directory(directory):
        raise ValueError("INVALID_LOCAL_EVIDENCE_PATH")
    files = {}
    for row in manifest["files"]:
        name = row["path"].removeprefix(directory + "/")
        if row["path"] != f"{directory}/{name}" or not public_evidence_filename(name) or name in files:
            raise ValueError("INVALID_PUBLIC_EVIDENCE_FILE")
        data = safe_path(root, f"{local}/{name}").read_bytes()
        if sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("PUBLIC_EVIDENCE_HASH_MISMATCH: " + name)
        files[name] = data
    if not {"README.md", "gate.json", "resultados.json"} <= set(files):
        raise ValueError("PUBLIC_EVIDENCE_FILES_REQUIRED")
    gate = json.loads(files["gate.json"])
    results = json.loads(files["resultados.json"])
    if gate.get("plan_id") != manifest["plan_id"] or any(
            results.get(key) != manifest[key] for key in ("plan_id", "candidate_digest")):
        raise ValueError("PUBLIC_EVIDENCE_IDENTITY_MISMATCH")
    observation = manifest.get("observabilidad")
    observed_names = OBSERVABILITY_FILES.intersection(files)
    if observation is not None or observed_names:
        if not observation or observed_names != OBSERVABILITY_FILES:
            raise ValueError("PUBLIC_EVIDENCE_OBSERVABILITY_PAIR_REQUIRED")
        from integrations.observability import format_sections
        data = json.loads(files["observabilidad.json"])
        expected_change = directory.split("/")[2]
        if (observation["files"] != {name: sha256(files[name]).hexdigest() for name in observed_names}
                or data["corte_sha256"] != observation["corte_sha256"]
                or data["calidad_medicion"]["estado_captura"] != observation["estado_captura"]
                or data["identificacion"]["cambio"] != expected_change
                or any(data["trazabilidad"].get(key) != manifest[key] for key in ("plan_id", "candidate_digest"))
                or format_sections(data) != files["observabilidad.md"]):
            raise ValueError("PUBLIC_EVIDENCE_OBSERVABILITY_MISMATCH")
    return files


def transfer_package(root, setup, local, manifest):
    root, setup = Path(root).resolve(), Path(setup).resolve()
    if root == setup or setup.is_relative_to(root) or not setup.is_dir():
        raise ValueError("SEPARATE_SETUP_CHECKOUT_REQUIRED")
    files = verify_package(root, local, manifest)
    publish_directory(setup, manifest["path"], files)


def prepare_local_evidence(root, project, handoff, links=None, render_observability=None):
    directory, files, ids = build_package(root, project, handoff, links)
    local = local_directory(directory)
    observation = None
    if render_observability is not None:
        base_manifest = package_manifest(directory, files, ids)
        reports, observation = render_observability(base_manifest, json.loads(files["gate.json"]),
                                                     json.loads(files["resultados.json"]))
        files.update(reports)
    manifest = {**package_manifest(directory, files, ids), "local_path": local}
    if observation is not None:
        manifest["observabilidad"] = observation
    publish_directory(root, local, files)
    verify_package(root, local, manifest)
    return manifest


def export_setup_evidence(root, setup, project, handoff, links=None):
    root, setup = Path(root).resolve(), Path(setup).resolve()
    if root == setup or setup.is_relative_to(root) or not setup.is_dir():
        raise ValueError("SEPARATE_SETUP_CHECKOUT_REQUIRED")
    directory, files, ids = build_package(root, project, handoff, links)
    publish_directory(setup, directory, files)
    return package_manifest(directory, files, ids)

def resolve_package(root, handoff):
    ref = handoff['evidence'].get('medallion_setup_package')
    if not ref or not ref.get('sha256'):
        raise ValueError('MEDALLION_LOCAL_SETUP_PACKAGE_REQUIRED')
    manifest = read(resolve_reference(root, ref))
    if (ref['path'] != manifest['local_path'] + '.json'
            or not manifest['path'].startswith('docs/hu/' + handoff['identity']['change'] + '/')
            or manifest['candidate_digest'] != handoff['scope']['candidate_digest']):
        raise ValueError('MEDALLION_LOCAL_SETUP_PACKAGE_MISMATCH')
    verified = verify_package(root, manifest['local_path'], manifest)
    plan = read(resolve_reference(root, handoff['evidence']['tests']['plan'], handoff['scope']['moves']))
    identity = plan['provenance']['execution_resolution']
    expected = f"docs/hu/{identity['change']}/evidencia-publicada/attempt-{identity['attempt']}"
    if (manifest['path'] != expected or manifest['plan_id'] != plan['plan_id']
            or plan['candidate_digest'] != manifest['candidate_digest']
            or json.loads(verified['gate.json'])['status'] != 'passed'):
        raise ValueError('MEDALLION_LOCAL_SETUP_PACKAGE_PLAN_MISMATCH')
    return manifest

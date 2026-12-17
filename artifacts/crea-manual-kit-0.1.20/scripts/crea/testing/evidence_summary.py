"""Índice público de resultados y ubicaciones."""
import ast
import re
from urllib.parse import urlencode

from .common import read, resolve_reference, safe_path


def verified_inventory(root, record, path):
    ref = next((item for item in record["evidence"] if item["path"] == path), None)
    return read(resolve_reference(root, ref)) if ref and ref.get("sha256") else {"items": []}


class TestSources:
    def __init__(self, root, read_source=None):
        self.root = root
        self.read_source = read_source or self._read
        self.trees = {}

    def _read(self, path):
        return safe_path(self.root, path).read_text(encoding="utf-8-sig")

    def __call__(self, path):
        if path not in self.trees:
            try:
                self.trees[path] = ast.parse(self.read_source(path))
            except (OSError, SyntaxError, UnicodeError, ValueError):
                self.trees[path] = None
        return self.trees[path]


def definition(tree, names):
    for name in names:
        matches = [node for node in getattr(tree, "body", [])
                   if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name == name]
        tree = matches[0] if len(matches) == 1 else None
    return tree if isinstance(tree, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def collect_cases(inventory, source, descriptions=None):
    sources = source if isinstance(source, TestSources) else TestSources(None, source)
    descriptions = descriptions or {}
    cases = []
    for item in inventory["items"]:
        if item["deselected"]:
            continue
        path, _, name = item["nodeid"].partition("::")
        name = name.split("[", 1)[0]
        if path != item["path"] or not re.fullmatch(r"[A-Za-z0-9_./ -]+\.py", path):
            continue
        names = name.split("::")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in names):
            continue
        function = definition(sources(path), names)
        line = item.get("line") or (function.lineno if function else None)
        summary = descriptions.get(f"{path}::{name}")
        docstring = (ast.get_docstring(function) or "").splitlines() if function else []
        if not summary and docstring and docstring[0].startswith("Resumen: "):
            summary = docstring[0].removeprefix("Resumen: ")
        method = next((line.strip().removeprefix("Cómo se prueba: ").strip()
                       for line in docstring if line.strip().startswith("Cómo se prueba: ")), "")
        if not summary:
            words = names[-1].removeprefix("test_").replace("_", " ")
            summary = f"Comprueba el caso «{words}»."
        phases = item["phases"]
        phases_es = {"setup": "preparación", "call": "ejecución", "teardown": "limpieza"}
        failure = next((step for step in phases_es if phases.get(step) == "failed"), None)
        if failure:
            result = "Falló" if failure == "call" else f"Error en {phases_es[failure]}"
        elif "skipped" in phases.values():
            result = "Omitida"
        else:
            result = "Aprobada" if phases.get("call") == "passed" else "Sin ejecutar"
        cases.append({"name": names[-1], "path": path, "line": line, "summary": summary,
                      "method": public_prose(method),
                      "result": result, "variant": "[" in item["nodeid"]})
    return cases


def public_prose(value):
    value = " ".join(str(value).split())
    if re.search(r"(?i)(?:password|token|secret|api[_-]?key)\s*[:=]|\bBearer\s+\S+", value):
        return "Descripción reservada"
    return value


def text(value):
    return re.sub(r"([\\|<>\[\]])", r"\\\1", public_prose(value).replace(chr(96), ""))


def location(path, line, links=None):
    if not path:
        return "Ubicación sin registrar"
    value = f"{path}:{line}" if line else f"{path} (línea sin registrar)"
    if links:
        url = links(path, line)
        if url:
            return f"[{value}]({url})"
    return chr(96) + value + chr(96)


def azure_file_link(url, revision, path, line):
    args = {"path": f"/{path}", "version": revision, "_a": "contents"}
    if line:
        args.update(line=line, lineEnd=line + 1, lineStartColumn=1, lineEndColumn=1, lineStyle="plain")
    return f"{url}?{urlencode(args)}"


def render_summary(attempt, ids, gate, records, reports, links=None):
    passed = "aprobado" if gate["status"] == "passed" else "bloqueado"
    out = [f"# Evidencia de validación local — intento {attempt}", "",
           "## Resultado general", "",
           f"Gate técnico {passed}. {len(records)} checks, "
           f"{sum(row['executed'] for row in records)} pruebas ejecutadas, "
           f"{sum(row['failed'] for row in records)} fallos y "
           f"{sum(row['skipped'] for row in records)} omisiones.", "",
           f"- Plan: {ids['plan_id']}", f"- Candidato: {ids['candidate_digest']}", "",
           "[Gate](gate.json) · [Resultados por check](resultados.json)", "",
           "## Pruebas por caso", "",
           "La ubicación indica dónde está definida la prueba.", ""]
    for row in records:
        out.extend([f"### {text(row['check_id'])}", "",
                    f"[JUnit]({row['junit']}) · {row['executed']} ejecutadas, "
                    f"{row['failed']} fallos, {row['skipped']} omisiones.", ""])
        if not row["cases"]:
            out.extend(["El intento no tiene inventario verificable por caso.", ""])
            continue
        out.extend(["| Prueba | Qué comprueba | Cómo se prueba | Resultado | Archivo y línea |",
                    "| --- | --- | --- | --- | --- |"])
        for i, case in enumerate(row["cases"], 1):
            suffix = f" (caso {i})" if case["variant"] else ""
            out.append(f"| {text(case['name'])}{suffix} | {text(case['summary'])} | "
                       f"{text(case.get('method') or 'Método sin documentar.')} | "
                       f"{case['result']} | {location(case['path'], case['line'], links)} |")
        out.append("")

    out.extend(["## Hallazgos de SAST", ""])
    sast = reports.get("sast")
    if not sast:
        out.append("Este gate no tiene informe SAST verificable.")
    else:
        findings = sast.get("findings", [])
        out.append(f"[Informe SAST](sast.json) · {len(sast.get('targets', []))} archivos analizados, "
                   f"{len(findings)} hallazgos y {len(sast.get('omitted', []))} omisiones.")
        if sast["status"] == "clean":
            out.append("Semgrep terminó sin hallazgos.")
        elif not findings:
            out.append(f"Estado informado: {text(sast.get('reason', sast['status']))}.")
        if findings:
            out.extend(["", "| Hallazgo | Severidad | Archivo y línea |", "| --- | --- | --- |"])
            for item in findings:
                out.append(f"| {text(item.get('description') or item['rule_id'])} | "
                           f"{text(item['severity'])} | {location(item['path'], item['line'], links)} |")
    out.extend(["", "## Mutaciones", ""])
    mutation = reports.get("mutation")
    if not mutation:
        out.append("Este gate no tiene informe de mutación verificable.")
    else:
        mutants = mutation.get("mutants", [])
        baseline = "aprobado" if mutation.get("baseline") == "passed" else text(mutation.get("baseline", "sin registro"))
        out.append(f"[Informe de mutación](mutation.json) · Caso base {baseline}.")
        if mutants:
            out.extend(["", "| Mutación | Cómo se prueba | Resultado | Archivo y línea modificada |",
                        "| --- | --- | --- | --- |"])
            outcomes = {"killed": "La prueba detectó la mutación", "survived": "La prueba no detectó la mutación",
                        "invalid": "Mutación inválida", "not_run": "Sin ejecutar", "timeout": "Tiempo agotado"}
            for item in mutants:
                result = outcomes.get(item["status"], text(item["status"]))
                if item.get("description"):
                    result += f". {text(item['description'])}"
                method = [item.get("public_change") or "Cambio del mutante sin documentar."]
                if item.get("nodeid"):
                    method.append(f"Caso seleccionado: {item['nodeid']}")
                if item.get("expected_failure"):
                    method.append(f"Fallo esperado: {item['expected_failure']}")
                out.append(f"| {text(item['id'])} | {text(' · '.join(method))} | {result} | "
                           f"{location(item.get('path'), item.get('line'), links)} |")
        else:
            out.append(f"Estado informado: {text(mutation.get('reason', mutation['status']))}.")
    return "\n".join(out) + "\n"

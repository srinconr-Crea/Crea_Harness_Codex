"""Prepare, record and consolidate local HU observability without changing hook trust."""

import argparse
import base64
import json
import hashlib
import os
import subprocess
import tempfile
import shlex
import sys
import tomllib
from pathlib import Path

from aitools_hooks import merge_owned, restore_owned
from entorno_local import binding
from integrations import observability as obs


HOOK_LABEL = "CREA observabilidad"


def hook_proposal(root, interpreter):
    script = str(root / "scripts/crea/observabilidad.py")
    literal = lambda value: "'" + str(value).replace("'", "''") + "'"
    arguments = [str(interpreter), "-B", script, "capturar", "--repo", str(root)]
    powershell = "& " + " ".join(literal(value) for value in arguments)
    windows = "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(
        powershell.encode("utf-16le")).decode("ascii")
    command = " ".join(shlex.quote(arg) for arg in arguments)
    handler = {"type": "command", "command": command, "commandWindows": windows,
               "statusMessage": HOOK_LABEL, "timeout": 3}
    return {"hooks": {event: [{"hooks": [handler]}] for event in obs.EVENTS}}, powershell


def owned(config):
    return {event for event, groups in config.get("hooks", {}).items()
            if any(handler.get("statusMessage", handler.get("status_message")) == HOOK_LABEL
                   for group in groups for handler in group.get("hooks", []))}


def prepare_hooks(root, output=None, receipt=None):
    json_path = obs.path_at(root, ".codex/hooks.json")
    toml_path = obs.path_at(root, ".codex/config.toml")
    previous = obs.read_json(json_path) if json_path.is_file() else {}
    inline = tomllib.loads(toml_path.read_text(encoding="utf-8-sig")) if toml_path.is_file() else {}
    config_path = obs.path_at(root, '.crea/local.json')
    interpreter = binding(root)['python_executable'] if config_path.exists() else sys.executable
    proposal, decoded = hook_proposal(root, interpreter)
    present = owned(previous) | owned(inline)
    expected = proposal["hooks"]
    actual = {}
    for config in (previous, inline):
        for event, groups in config.get("hooks", {}).items():
            for group in groups:
                if any(handler.get("statusMessage", handler.get("status_message")) == HOOK_LABEL
                       for handler in group.get("hooks", [])):
                    actual.setdefault(event, []).append(group)
    equivalent = set(actual) == set(expected) and all(
        actual[event] == expected[event] for event in expected
    )
    state = {"incluido": True, "configurado": equivalent,
             "eventos_configurados": sorted(present), "configuracion_parcial": bool(present) and not equivalent,
             "conflictos": bool(present) and not equivalent,
             "autorizado": "desconocido", "observado": "desconocido"}
    if output is None:
        return {**state, "propuesta": proposal, "comando_windows": decoded}
    if not output.startswith(obs.STATE + "/revision/"):
        raise ValueError("OBS_REVIEW_DIRECTORY_REQUIRED")
    if receipt:
        if not receipt.startswith(obs.STATE + "/revision/"):
            raise ValueError("OBS_REVIEW_DIRECTORY_REQUIRED")
        updated = restore_owned(previous, obs.read_json(obs.path_at(root, receipt))["receipt"])
    else:
        if state["configurado"]:
            return {**state, "sin_cambios": True}
        if present:
            raise ValueError("OBS_OWN_HOOKS_ALREADY_PRESENT_OR_CONFLICT")
        updated, ownership = merge_owned(previous, proposal)
        obs.write_atomic(root, output + ".receipt.json", obs.canonical({
            "receipt": ownership, "original_file_exists": json_path.is_file(),
            "original_sha256": hashlib.sha256(json_path.read_bytes()).hexdigest() if json_path.is_file() else None,
            "inline_sha256": hashlib.sha256(toml_path.read_bytes()).hexdigest() if toml_path.is_file() else None,
            "review_sha256": hashlib.sha256(obs.canonical(updated)).hexdigest(),
        }))
    obs.write_atomic(root, output, obs.canonical(updated))
    return {**state, "destino_revision": output}


def apply_hooks(root, review):
    if not review.startswith(obs.STATE + "/revision/"):
        raise ValueError("OBS_REVIEW_DIRECTORY_REQUIRED")
    reviewed = obs.path_at(root, review)
    receipt = obs.read_json(obs.path_at(root, review + ".receipt.json"))
    destination = obs.path_at(root, ".codex/hooks.json")
    inline = obs.path_at(root, ".codex/config.toml")
    current = hashlib.sha256(destination.read_bytes()).hexdigest() if destination.is_file() else None
    inline_hash = hashlib.sha256(inline.read_bytes()).hexdigest() if inline.is_file() else None
    data = reviewed.read_bytes()
    if hashlib.sha256(data).hexdigest() != receipt['review_sha256']:
        raise ValueError('OBS_REVIEW_CHANGED')
    if current == receipt['review_sha256'] and inline_hash == receipt['inline_sha256']:
        return {'configurado': True, 'confiado': 'desconocido', 'observado': 'no_verificado', 'sin_cambios': True}
    if current != receipt['original_sha256'] or inline_hash != receipt['inline_sha256']:
        raise ValueError('OBS_HOOK_CONFIG_CHANGED')
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=destination.parent, prefix='.hooks-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        if ((hashlib.sha256(destination.read_bytes()).hexdigest() if destination.is_file() else None) != current
                or (hashlib.sha256(inline.read_bytes()).hexdigest() if inline.is_file() else None) != inline_hash):
            raise ValueError('OBS_HOOK_CONFIG_CHANGED')
        os.replace(name, destination)
    finally:
        Path(name).unlink(missing_ok=True)
    return {'configurado': True, 'confiado': 'desconocido', 'observado': 'no_verificado'}


def repository_root(root):
    result = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                            capture_output=True, text=True, encoding='utf-8', check=True)
    return {'raiz': str(Path(result.stdout.strip()).resolve()), 'abierto_en_codex': 'no_verificado'}


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("preview-hooks", "aplicar-hooks", "raiz", "workflow", "marcar", "capturar", "generar", "estado"))
    cli.add_argument("--repo", required=True, type=Path)
    cli.add_argument("--change")
    cli.add_argument("--run")
    cli.add_argument("--session")
    cli.add_argument("--marker")
    cli.add_argument("--review-output")
    cli.add_argument("--restore-receipt")
    cli.add_argument("--cut")
    cli.add_argument("--mediciones", help="JSON de entradas opcionales bajo .crea/observabilidad/")
    return cli


def main():
    args = parser().parse_args()
    root = args.repo.resolve()
    if args.action == "capturar":
        try:
            at = obs.timestamp(None)
            raw = sys.stdin.buffer.read(obs.MAX_RECORD + 1)
            if len(raw) <= obs.MAX_RECORD:
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    obs.capture(root, payload, at=at)
        except (ValueError, TypeError, OSError, UnicodeError):
            pass
        print("{}")
        return 0
    try:
        if args.action == "preview-hooks":
            result = prepare_hooks(root, args.review_output, args.restore_receipt)
        elif args.action == "aplicar-hooks":
            result = apply_hooks(root, args.review_output or '')
        elif args.action == "raiz":
            result = repository_root(root)
        elif args.action == "estado":
            cut = obs.freeze(root, args.change, args.run)
            args.session = args.session or os.environ.get('CODEX_THREAD_ID')
            setting = cut['contexto'].get('captura_habilitada')
            result = {'run': cut['run'], 'captura_habilitada': setting}
            if setting is False:
                result['estado'] = 'desactivada'
            elif any(not args.session or event['sesion'] == obs.alias(args.session)
                     for event in cut['eventos']):
                result['estado'] = 'activa'
                result['tokens_disponibles'] = any(
                    (not args.session or event['sesion'] == obs.alias(args.session))
                    and event.get('tokens', {}).get('total_tokens') is not None for event in cut['eventos'])
            elif setting is None:
                result['estado'] = 'sin_vinculo'
            else:
                try:
                    hooks = prepare_hooks(root)
                    result['estado'] = 'parcial' if not hooks['conflictos'] else 'bloqueada'
                    result['motivo'] = ('configuracion_en_conflicto' if hooks['conflictos'] else
                                        'sin_eventos_atribuibles' if hooks['configurado'] else
                                        'configuracion_local_pendiente')
                except (ValueError, OSError, TypeError, KeyError):
                    result.update(estado='bloqueada', motivo='configuracion_local_no_verificable')
        elif args.action == "workflow":
            markers = json.load(sys.stdin)
            if not isinstance(markers, dict):
                raise ValueError("OBS_MARKER_OBJECT_REQUIRED")
            if args.marker in ("start", "resume", "pause") and not markers.get("sesion"):
                host = args.session or os.environ.get("CODEX_THREAD_ID", "").strip()
                if host:
                    markers["sesion"] = host
            result = obs.workflow(root, args.change, args.marker, markers)
        elif args.action == "marcar":
            markers = json.load(sys.stdin)
            if not isinstance(markers, dict):
                raise ValueError("OBS_MARKER_OBJECT_REQUIRED")
            result = obs.mark(root, args.change, args.run, args.marker, markers)
        elif args.cut:
            result = obs.emit(root, obs.load_cut(root, args.cut))
        else:
            evidence = {}
            if args.mediciones:
                if not args.mediciones.startswith(obs.STATE + "/"):
                    raise ValueError("OBS_LOCAL_MEASUREMENTS_REQUIRED")
                source = obs.read_json(obs.path_at(root, args.mediciones))
                evidence = {key: source[key] for key in ("cuota", "costos") if key in source}
            result = obs.generate(root, args.change, args.run, evidence)
        print(obs.canonical(result).decode("utf-8"), end="")
        return 0
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        print('{"status":"indeterminado","error":"OBS_OPERATION_FAILED"}')
        return 4


if __name__ == "__main__":
    raise SystemExit(main())

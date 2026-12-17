"""Local, advisory Codex observations and deterministic HU reports."""

import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

TOKENS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
          "output_tokens", "reasoning_output_tokens", "total_tokens")
PHASES = ("explore", "propose", "update", "apply", "test", "verify", "sync", "archive", "sin_atribuir")
EVENTS = ("SessionStart", "PreModelRequest", "PostModelRequest", "SubagentStart", "SubagentStop", "Interrupt")
STATUSES = ("completed", "failed", "cancelled")
STATE = ".crea/observabilidad"
MAX_RECORD = 1_000_000
MAX_CUT = 64_000_000
MAX_EVENTS = 100_000


def canonical(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def slug(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value):
        raise ValueError("OBS_INVALID_SLUG")
    return value


def label(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._:/-]{0,99}", value):
        return value
    return None


def ref(value):
    if isinstance(value, str) and re.fullmatch(r"docs/hu/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_.-]+)+", value):
        if all(part not in (".", "..") for part in value.split("/")):
            return value
    return None


def alias(value):
    if isinstance(value, str) and 0 < len(value) <= 512:
        return hashlib.sha256(("medallion-observabilidad:" + value).encode("utf-8")).hexdigest()
    return None


def number(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def timestamp(value):
    current = datetime.fromisoformat(value) if value else datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("OBS_TIMEZONE_REQUIRED")
    return current.astimezone(timezone.utc).isoformat(timespec="microseconds")


def delta_ms(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)) // timedelta(milliseconds=1)


def path_at(root, relative):
    root = Path(root).resolve()
    relative = Path(relative)
    if relative.anchor or ".." in relative.parts:
        raise ValueError("OBS_UNSAFE_PATH")
    result = root / relative
    if not result.is_relative_to(root):
        raise ValueError("OBS_UNSAFE_PATH")
    # Inspect each existing component without resolving a path while concurrent
    # writers create its parents. Reject every Windows reparse point, including
    # junctions, even when its target is inside the repository.
    for part in (result, *result.parents):
        if part == root:
            break
        native = native_path(part)
        try:
            metadata = native.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(metadata.st_mode)
                or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("OBS_UNSAFE_PATH")
    return result


def windows_path(path):
    absolute = str(Path(path).absolute())
    prefix = "\\\\?\\"
    if absolute.startswith(prefix):
        return absolute
    if absolute.startswith("\\\\"):
        return prefix + "UNC\\" + absolute[2:]
    return prefix + absolute


def native_path(path):
    return Path(windows_path(path)) if os.name == "nt" else Path(path)


def write_atomic(root, relative, data):
    path = path_at(root, relative)
    native = native_path(path)
    native.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=native.parent, prefix=".obs-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        try:
            if os.name == "nt":
                # Rename is exclusive on Windows and works with long Unicode paths.
                os.rename(temp, native)
            else:
                os.link(temp, path)
        except FileExistsError:
            if native_path(path_at(root, relative)).read_bytes() != data:
                raise ValueError("OBS_OUTPUT_EXISTS_WITH_DIFFERENT_CONTENT") from None
    finally:
        Path(temp).unlink(missing_ok=True)


def read_json(path, limit=MAX_RECORD):
    with native_path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("OBS_RECORD_TOO_LARGE")
    value = json.loads(raw, parse_constant=invalid_number, object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError("OBS_OBJECT_REQUIRED")
    return value


def invalid_number(_):
    raise ValueError("OBS_INVALID_NUMBER")


def unique_fields(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("OBS_DUPLICATE_FIELD")
    return fields


def capture(root, payload, *, at=None):
    """Keep only allowlisted scalars; native hooks never give workflow direction."""
    name = payload.get("hook_event_name")
    cwd = payload.get("cwd")
    if name not in EVENTS or not isinstance(cwd, str) or Path(cwd).resolve() != Path(root).resolve():
        return False
    session = alias(payload.get("session_id"))
    if session is None:
        return False
    observed_at = timestamp(at)
    bound = [(start, marks) for (start, marks, ended) in executions(root)[0].values()
             if (ended is None or observed_at < ended) and session_link(marks, session, observed_at)]
    if any(not capture_setting(start, marks, observed_at) for start, marks in bound):
        return False
    usage = payload.get("token_usage")
    usage = usage if isinstance(usage, dict) else {}
    event = {
        "evento": name, "at": observed_at, "sesion": session,
        "hilo": alias(payload.get("thread_id")), "turno": alias(payload.get("turn_id")),
        "agente": alias(payload.get("agent_id")), "peticion": alias(payload.get("request_id")),
        "intento": number(payload.get("attempt_number")), "modelo": label(payload.get("model")),
        "resultado": payload.get("status") if payload.get("status") in STATUSES else None,
        "origen": payload.get("source") if payload.get("source") in
        ("startup", "resume", "compact", "clear", "fork") else None,
        "error_presente": payload.get("error") is not None,
        "tokens": {field: number(usage.get(field)) for field in TOKENS},
    }
    write_atomic(root, f"{STATE}/eventos/{session}/{uuid4().hex}.json", canonical(event))
    return True


def mark(root, change, run, operation, fields):
    prefix = f"{STATE}/ejecuciones/{slug(change)}/{slug(run)}"
    state_path = path_at(root, prefix + "/inicio.json")
    if operation == "start":
        enabled = fields.get("captura_habilitada", True)
        if type(enabled) is not bool:
            raise ValueError("OBS_CAPTURE_SETTING_INVALID")
        start = {"change": change, "run": run, "captura_habilitada": enabled,
                 "preferencia_explicita": "captura_habilitada" in fields}
        start.update({key: label(fields.get(key)) for key in
                      ("proyecto", "hu", "desarrollador", "version_harness", "proveedor", "autenticacion")})
        write_atomic(root, prefix + "/inicio.json", canonical(start))
        return start
    read_json(state_path)
    if operation in ("bind", "unbind"):
        session = alias(fields.get("sesion"))
        if not session:
            raise ValueError("OBS_SESSION_REQUIRED")
        value = {"operacion": operation, "sesion": session,
                 "at": timestamp(fields["at"]) if fields.get("at") or operation == "unbind" else None}
    elif operation in ("begin", "end", "approval_requested", "approval_recorded"):
        phase = fields.get("fase")
        role = label(fields.get("rol"))
        if phase not in PHASES[:-1] or not role:
            raise ValueError("OBS_PHASE_ROLE_REQUIRED")
        value = {"operacion": operation, "fase": phase, "rol": role,
                 "intento_fase": slug(fields.get("intento_fase", "1")),
                 "at": timestamp(fields.get("at")), "agente": alias(fields.get("agente")),
                 "sesion": alias(fields.get("sesion")), "hilo": alias(fields.get("hilo")),
                 "esfuerzo": label(fields.get("esfuerzo")), "referencia": ref(fields.get("referencia"))}
    else:
        raise ValueError("OBS_UNKNOWN_MARKER")
    write_atomic(root, f"{prefix}/marcas/{digest(value)}.json", canonical(value))
    return value


def workflow(root, change, operation, fields):
    change = slug(change)
    if operation == 'start' and type(fields.get("captura_habilitada", True)) is not bool:
        raise ValueError("OBS_CAPTURE_SETTING_INVALID")
    pointer = f"{STATE}/ejecuciones/{change}/activa.json"
    path = path_at(root, pointer)
    if path.is_file():
        run = slug(read_json(path)['run'])
    elif operation == 'start':
        run = 'run-' + uuid4().hex
        write_atomic(root, pointer, canonical({'run': run}))
    else:
        raise ValueError('OBS_RUN_NOT_STARTED')
    directory = f"{STATE}/ejecuciones/{change}/{run}"
    if operation != 'finish' and native_path(path_at(root, directory + '/fin.json')).is_file():
        raise ValueError('OBS_RUN_FINISHED')
    if operation in ('pause', 'resume', 'checkpoint'):
        at = timestamp(fields.get('at'))
        session = alias(fields.get('sesion'))
        if operation != 'checkpoint' and session:
            mark(root, change, run, 'unbind' if operation == 'pause' else 'bind',
                 {'sesion': fields['sesion'], 'at': at})
        record = {'at': at, 'operacion': operation, 'sesion': session, 'fase': label(fields.get('fase'))}
        write_atomic(root, f"{directory}/cortes/{digest(record)}.json", canonical(record))
        return {'run': run, 'sesion': ('no_proporcionada' if not session else
                'desvinculada' if operation == 'pause' else 'vinculada' if operation == 'resume' else 'sin_cambio')}
    if operation == 'start':
        start_path = path_at(root, f"{STATE}/ejecuciones/{change}/{run}/inicio.json")
        if not native_path(start_path).is_file():
            mark(root, change, run, 'start', fields)
        else:
            start = read_json(start_path)
            prefix = f"{STATE}/ejecuciones/{change}/{run}/marcas"
            marks, _ = read_directory(root, prefix)
            at = timestamp(fields.get('at'))
            previous = capture_setting(start, marks, at)
            requested = fields.get('captura_habilitada', True)
            has_preference = start.get('preferencia_explicita') or any(
                item['operacion'] == 'capture_setting' and item['at'] <= at for item in marks)
            if previous != requested and (
                    not requested or fields.get('reactivar_captura') is True or not has_preference):
                value = {'operacion': 'capture_setting', 'at': at, 'captura_habilitada': requested}
                write_atomic(root, f"{prefix}/{digest(value)}.json", canonical(value))
    elif operation in ('begin', 'end', 'approval_requested', 'approval_recorded'):
        if fields.get('event_id') is None:
            diagnostic = {'operacion': operation, 'fase': label(fields.get('fase')),
                          'rol': label(fields.get('rol')), 'razon': 'event_id_no_proporcionado'}
            record = f"{STATE}/ejecuciones/{change}/{run}/diagnosticos/{digest(diagnostic)}.json"
            write_atomic(root, record, canonical(diagnostic))
            return {'run': run, 'sesion': 'no_proporcionada' if not fields.get('sesion') else 'no_verificada',
                    'event_id': 'no_proporcionado'}
        event_id = slug(fields['event_id'])
        record = f"{STATE}/ejecuciones/{change}/{run}/eventos-workflow/{event_id}-{operation}.json"
        event_path = path_at(root, record)
        if native_path(event_path).is_file():
            saved = read_json(event_path)
            stable_fields = {k: v for k, v in fields.items() if k != 'at'}
            if saved['fields'] != stable_fields:
                raise ValueError('OBS_WORKFLOW_EVENT_CONFLICT')
            fields = dict(fields, at=saved['at'])
        else:
            fields = dict(fields, at=timestamp(fields.get('at')))
            write_atomic(root, record, canonical({'fields': {k: v for k, v in fields.items() if k != 'at'}, 'at': fields['at']}))
        mark(root, change, run, operation, fields)
    elif operation in ('bind', 'unbind'):
        if not fields.get('at'):
            raise ValueError('OBS_SESSION_TIME_REQUIRED')
        mark(root, change, run, operation, fields)
    elif operation == 'finish':
        end_path = f"{STATE}/ejecuciones/{change}/{run}/fin.json"
        if not native_path(path_at(root, end_path)).is_file():
            write_atomic(root, end_path, canonical({'at': timestamp(fields.get('at'))}))
    else:
        raise ValueError('OBS_UNKNOWN_WORKFLOW_EVENT')
    if fields.get('sesion') and operation == 'start':
        session = alias(fields['sesion'])
        if not session:
            raise ValueError('OBS_SESSION_REQUIRED')
        bind_path = f"{STATE}/ejecuciones/{change}/{run}/vinculos-workflow/{session}.json"
        existing = path_at(root, bind_path)
        if native_path(existing).is_file():
            bind_at = timestamp(read_json(existing)['at'])
            history, _ = read_directory(root, directory + '/marcas')
            now = timestamp(fields.get('at'))
            if session_link(history, session, now) is False:
                bind_at = now
        else:
            bind_at = timestamp(fields.get('at'))
            write_atomic(root, bind_path, canonical({'at': bind_at}))
        mark(root, change, run, 'bind', {'sesion': fields['sesion'], 'at': bind_at})
    return {'run': run, 'sesion': 'vinculada' if fields.get('sesion') else 'no_proporcionada'}


def read_directory(root, rel):
    location = native_path(path_at(root, rel))
    rows = []
    unreadable = 0
    for index, path in enumerate(sorted(location.glob("*.json"))):
        if index >= MAX_EVENTS:
            raise ValueError("OBS_EVENT_LIMIT")
        try:
            rows.append(read_json(path_at(root, f"{rel}/{path.name}")))
        except (ValueError, OSError, UnicodeError):
            unreadable += 1
    return rows, unreadable


def session_link(marks, session, at):
    active = None
    for row in sorted(marks, key=lambda item: (item.get("at") or "", item["operacion"])):
        if row.get("sesion") != session or row["operacion"] not in ("bind", "unbind"):
            continue
        if row["at"] is None or row["at"] <= at:
            active = row["operacion"] == "bind"
    return active


def capture_setting(start, marks, at):
    settings = [row for row in marks if row['operacion'] == 'capture_setting' and row['at'] <= at]
    if not settings:
        return start['captura_habilitada']
    latest = max(row['at'] for row in settings)
    return all(row['captura_habilitada'] for row in settings if row['at'] == latest)


def executions(root):
    base = path_at(root, f"{STATE}/ejecuciones")
    entries = {}
    unreadable = 0
    for path in sorted(native_path(base).glob("*/*/inicio.json")):
        try:
            rel = path.relative_to(native_path(Path(root).resolve())).as_posix()
            start = read_json(path_at(root, rel))
            expected = f"{STATE}/ejecuciones/{slug(start['change'])}/{slug(start['run'])}/inicio.json"
            if rel != expected:
                raise ValueError("OBS_EXECUTION_PATH_MISMATCH")
            prefix = expected.removesuffix("inicio.json")
            marks, omissions = read_directory(root, prefix + "marcas")
            unreadable += omissions
            finish_path = path_at(root, prefix + "fin.json")
            finished_at = timestamp(read_json(finish_path)["at"]) if native_path(finish_path).is_file() else None
            entries[start["change"], start["run"]] = start, marks, finished_at
        except (ValueError, OSError, KeyError, UnicodeError):
            unreadable += 1
    return entries, unreadable


def freeze(root, change, run=None, evidence=None):
    change = slug(change)
    entries, unreadable = executions(root)
    choices = [key for key in entries if key[0] == change]
    if run is None and len(choices) == 1:
        run = choices[0][1]
    if run is not None:
        slug(run)
    start, marks, finished_at = entries.get((change, run), ({}, [], None))
    state = "sin_vinculo" if run or choices else "desactivada"
    if start:
        preferences = [item['at'] for item in marks if item['operacion'] == 'capture_setting']
        at = finished_at or max(preferences, default="")
        enabled = capture_setting(start, marks, at)
        start = dict(start, captura_habilitada=enabled)
        state = "sin_eventos" if enabled else "desactivada"
    events = []
    ambiguous = 0
    if start:
        sessions = {item.get("sesion") for item in marks if item["operacion"] == "bind"}
        for session in sorted(sessions):
            rows, omissions = read_directory(root, f"{STATE}/eventos/{slug(session)}")
            unreadable += omissions
            for event in rows:
                try:
                    if not session_link(marks, session, event["at"]) or (
                            finished_at is not None and event["at"] >= finished_at):
                        continue
                    owners = {key: capture_setting(context, annotations, event["at"])
                              for key, (context, annotations, ended) in entries.items()
                              if (ended is None or event["at"] < ended)
                              and session_link(annotations, session, event["at"])}
                    if not owners.get((change, run)):
                        continue
                    if owners == {(change, run): True} and event["sesion"] == session:
                        events.append(event)
                    else:
                        ambiguous += 1
                except (ValueError, KeyError, TypeError):
                    unreadable += 1
    return {"version": "1.0", "change": change, "run": run, "contexto": start,
            "estado_captura": state, "marcas": sorted(marks, key=canonical),
            "eventos": sorted(events, key=canonical), "ambiguos": ambiguous,
            "ilegibles": unreadable, "evidencia": evidence or {}}


def intervals(marks, begin="begin", end="end"):
    groups = defaultdict(lambda: {begin: [], end: []})
    for mark in marks:
        if mark["operacion"] in (begin, end):
            key = tuple(mark.get(field) for field in ("fase", "rol", "intento_fase", "sesion", "hilo", "agente"))
            groups[key][mark["operacion"]].append(mark)
    rows = []
    for group in groups.values():
        if len(group[begin]) != 1:
            continue
        first = group[begin][0]
        last = group[end][0] if len(group[end]) == 1 else None
        rows.append((first, last))
    return rows


def attribute(event, phases):
    compatible = []
    for start, end in phases:
        if start.get("agente") != event["agente"] or (start.get("sesion") not in (None, event["sesion"])):
            continue
        if start.get("hilo") not in (None, event["hilo"]):
            continue
        if start["at"] <= event["at"] and (end is None or event["at"] < end["at"]):
            compatible.append(start)
    if len(compatible) == 1:
        item = compatible[0]
        return item["fase"], item["rol"], item["esfuerzo"]
    return "sin_atribuir", None, None


def attempts(events, phases):
    by_request = defaultdict(lambda: {"PreModelRequest": [], "PostModelRequest": []})
    diagnostics = Counter(duplicados=0, conflictos=0, pre_sin_post=0, post_sin_pre=0, reintentos=0)
    rows = []
    for event in events:
        if event["evento"] not in ("PreModelRequest", "PostModelRequest"):
            continue
        key = tuple(event[k] for k in ("sesion", "hilo", "peticion", "intento"))
        if None in key:
            if event["evento"] == "PostModelRequest":
                diagnostics["post_sin_pre"] += 1
                rows.append((event, event, None))
            else:
                diagnostics["pre_sin_post"] += 1
            continue
        bucket = by_request[key][event["evento"]]
        if event in bucket:
            diagnostics["duplicados"] += 1
            continue
        bucket.append(event)
    retry_counts = Counter(key[:3] for key in by_request)
    diagnostics["reintentos"] = sum(count - 1 for count in retry_counts.values())
    for group in by_request.values():
        pre, post = group.values()
        if len(pre) > 1 or len(post) > 1:
            diagnostics["conflictos"] += 1
        if not post:
            diagnostics["pre_sin_post"] += 1
        if not pre:
            diagnostics["post_sin_pre"] += 1
        if len(post) != 1:
            continue
        start, end = (pre[0] if len(pre) == 1 else post[0]), post[0]
        duration = delta_ms(start["at"], end["at"]) if len(pre) == 1 else None
        if duration is not None and duration < 0:
            diagnostics["conflictos"] += 1
            duration = None
        rows.append((start, end, duration))
    results = []
    for start, end, duration in rows:
        phase, role, effort = attribute(start, phases)
        agent = f"subagente-{end['agente'][:12]}" if end["agente"] else "principal"
        results.append({**end, "duracion_ms": duration, "fase": phase, "rol": role,
                        "esfuerzo_configurado": effort, "grupo_agente": agent})
    return sorted(results, key=canonical), dict(diagnostics)


def measured_sum(values):
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def metrics(rows):
    return {
        "intentos": len(rows),
        "tokens": {key: measured_sum(row["tokens"][key] for row in rows) for key in TOKENS},
        "cobertura_tokens": {key: sum(row["tokens"][key] is not None for row in rows) for key in TOKENS},
        "duracion_intentos_ms": measured_sum(row["duracion_ms"] for row in rows),
        "intentos_con_duracion": sum(row["duracion_ms"] is not None for row in rows),
        "cuota_5h_consumida_pp": None,
    }


def duration(start, end):
    if end and end["at"] >= start["at"]:
        return delta_ms(start["at"], end["at"])
    return None


def quota(source):
    readings = []
    for item in source.get("lecturas", []):
        percent = item.get("used_pct")
        if (item.get("window_minutes") == 300 and type(percent) in (int, float) and 0 <= percent <= 100
                and label(item.get("bucket")) and label(item.get("source")) and item.get("at") and item.get("resets_at")):
            readings.append({"bucket": item["bucket"], "source": item["source"],
                             "used_pct": percent, "at": timestamp(item["at"]),
                             "resets_at": timestamp(item["resets_at"])})
    readings.sort(key=lambda item: (item["at"], canonical(item)))
    change = None
    if len(readings) == 2:
        first, last = readings
        if (first["bucket"] == last["bucket"] and first["source"] == last["source"]
                and first["resets_at"] == last["resets_at"] and
                datetime.fromisoformat(first["resets_at"]) - timedelta(hours=5) <= datetime.fromisoformat(first["at"]) and
                first["at"] < last["at"] < last["resets_at"] and last["used_pct"] >= first["used_pct"]):
            change = float(Decimal(str(last["used_pct"])) - Decimal(str(first["used_pct"])))
    isolation = ref(source.get("evidencia_aislamiento"))
    return {"ventana_min": 300, "lecturas": readings, "variacion_cuenta_pp": change,
            "atribuible_hu_pp": change if isolation else None, "evidencia_aislamiento": isolation}


def costs(source, rows, provider):
    rate = source.get("tarifa") or {}
    bill = source.get("facturado") or {}
    currency = label(rate.get("moneda"))
    rate_ref = ref(rate.get("fuente"))
    estimate = None
    prices = rate.get("por_millon", {})
    safe_rate = None
    if (provider and rows and rate.get("proveedor") == provider and label(rate.get("modelo")) and
            label(rate.get("nivel_servicio")) and currency and rate_ref and rate.get("vigente_desde") and
            rate.get("vigente_hasta") and all(row["modelo"] == rate["modelo"] for row in rows)):
        try:
            start, end = timestamp(rate["vigente_desde"]), timestamp(rate["vigente_hasta"])
            rates = {key: Decimal(str(prices[key])) for key in ("entrada", "salida", "cache_lectura", "cache_escritura")}
            total = Decimal(0)
            for row in rows:
                inputs, output, cached, writes = (row["tokens"][key] for key in
                    ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens"))
                if (None in (inputs, output, cached, writes) or cached + writes > inputs or
                        not (start <= row["at"] < end) or any(not value.is_finite() or value < 0 for value in rates.values())):
                    raise ValueError("OBS_COST_INCOMPLETE")
                total += (inputs - cached - writes) * rates["entrada"] + output * rates["salida"]
                total += cached * rates["cache_lectura"] + writes * rates["cache_escritura"]
            estimate = format(total / Decimal(1_000_000), "f")
            safe_rate = {"moneda": currency, "proveedor": provider, "modelo": rate["modelo"],
                         "nivel_servicio": rate["nivel_servicio"], "vigente_desde": start,
                         "vigente_hasta": end, "fuente": rate_ref,
                         "por_millon": {key: str(value) for key, value in rates.items()}}
        except (ValueError, KeyError, InvalidOperation):
            pass
    billed = bill.get("importe")
    bill_ref = ref(bill.get("fuente"))
    valid_bill = isinstance(billed, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", billed)
    invoice = {"importe": billed, "moneda": label(bill.get("moneda")), "fuente": bill_ref} if (
        valid_bill and bill_ref and label(bill.get("moneda"))) else None
    return {"estimado_api": estimate, "tarifa": safe_rate, "facturado": invoice}


def report(cut):
    evidence, context = cut["evidencia"], cut["contexto"]
    events, marks = cut["eventos"], cut["marcas"]
    phases = intervals(marks)
    rows, stability = attempts(events, phases)
    stable_count = Counter(row["resultado"] or "desconocido" for row in rows)
    stability.update(resultados=dict(stable_count),
                     interrupciones=sum(event["evento"] == "Interrupt" for event in events),
                     errores_reportados=sum(row["error_presente"] for row in rows))
    totals = metrics(rows)
    by_phase = []
    for phase in PHASES:
        durations = [duration(start, end) for start, end in phases if start["fase"] == phase]
        by_phase.append({"fase": phase, "duracion_fase_ms": measured_sum(durations),
                         **metrics([row for row in rows if row["fase"] == phase])})
    groups = defaultdict(list)
    for row in rows:
        key = (row["fase"], row["grupo_agente"], row["rol"], row["modelo"], row["esfuerzo_configurado"])
        groups[key].append(row)
    cross = [dict(zip(("fase", "agente", "rol", "modelo", "esfuerzo_configurado"), key),
                  **metrics(groups[key]))
             for key in sorted(groups, key=lambda group: tuple(value or "" for value in group))]
    agents = []
    for agent in sorted({row["grupo_agente"] for row in rows}):
        own = [row for row in rows if row["grupo_agente"] == agent]
        durations = [duration(start, end) for start, end in phases if (
            f"subagente-{start['agente'][:12]}" if start["agente"] else "principal") == agent]
        agents.append({"agente": agent, "duracion_agente_ms": measured_sum(durations), **metrics(own)})
    for group in (totals, *by_phase, *agents, *cross):
        points = proportion(group["tokens"]["total_tokens"], totals["tokens"]["total_tokens"])
        group["participacion_tokens_observados_pct"] = points / 100 if points is not None else None
    state = cut["estado_captura"]
    if events and state != "desactivada":
        state = "parcial" if (
            any(totals["cobertura_tokens"][key] < totals["intentos"] for key in ("input_tokens", "output_tokens", "total_tokens"))
            or any(stability[key] for key in ("conflictos", "pre_sin_post", "post_sin_pre"))
            or cut["ambiguos"] or cut["ilegibles"]
        ) else ("observada" if rows else "sin_consumo")
    dates = sorted(event["at"] for event in events)
    waits = [duration(begin, end) for begin, end in intervals(marks, "approval_requested", "approval_recorded")]
    approvals = {mark["referencia"] for mark in marks if mark["operacion"] == "approval_recorded"
                 and mark.get("referencia")}
    return {
        "schema_version": "1.0", "corte_sha256": digest(cut),
        "identificacion": {"cambio": cut["change"], "hu": context.get("hu") or evidence.get("hu"),
                           **{key: context.get(key) or evidence.get(key) for key in
                              ("proyecto", "desarrollador", "version_harness")}},
        "ejecucion": {"id": cut["run"], "cliente": "Codex Desktop Windows" if events else None,
                      "sesiones": sorted({row["sesion"][:12] for row in events}),
                      "inicio_utc": dates[0] if dates else None, "fin_utc": dates[-1] if dates else None,
                      "intervalo_captura_ms": delta_ms(dates[0], dates[-1]) if dates else None},
        "totales": totals, "desgloses": {"por_fase": by_phase, "por_agente": agents, "cruce": cross},
        "rendimiento": {"metodo_intento": "Post menos Pre por sesión, hilo, petición e intento",
                         "intentos": [{key: row[key] for key in ("fase", "grupo_agente", "modelo", "resultado", "duracion_ms")}
                                      for row in rows], "espera_humana_ms": measured_sum(waits)},
        "modelo": {"proveedor_declarado": context.get("proveedor"),
                   "autenticacion_declarada": context.get("autenticacion")},
        "cuota_5h": quota(evidence.get("cuota", {})),
        "costos": costs(evidence.get("costos", {}), rows, context.get("proveedor")),
        "estabilidad": stability,
        "intervencion_humana": {"aprobaciones": evidence.get("aprobaciones", len(approvals) if approvals else None),
                                "correcciones": evidence.get("correcciones"),
                                "espera_ms": measured_sum(waits), "tiempo_activo_ms": None},
        "productividad": {"archivos_modificados": evidence.get("archivos_modificados"),
                           "tareas_openspec_completadas": evidence.get("tareas_completadas")},
        "calidad": {"verify": evidence.get("verify"), "gate_local": evidence.get("gate_local"),
                    "pruebas": evidence.get("pruebas"), "diagnosticos": evidence.get("diagnosticos"),
                    "calidad_databricks": evidence.get("calidad_databricks")},
        "trazabilidad": {"cambio_openspec": cut["change"], "candidate_digest": evidence.get("candidate_digest"),
                         "plan_id": evidence.get("plan_id"), "commit": evidence.get("commit"), "pr": evidence.get("pr"),
                         "fuentes": evidence.get("fuentes", [])},
        "calidad_medicion": {"estado_captura": state, "eventos_observados": len(events),
                              "eventos_ambiguos_excluidos": cut["ambiguos"], "registros_ilegibles": cut["ilegibles"],
                              "cobertura_global": None, "informativa": True},
    }


def fmt(value):
    if value is None:
        return "—"
    if type(value) is int:
        return f"{value:,}".replace(",", ".")
    return str(value).replace("|", "｜").replace("\n", " ")


def proportion(value, total):
    return ((10000 * value + total // 2) // total) if value is not None and total else None


def percent(points):
    return f"{points // 100},{points % 100:02d} %" if points is not None else "—"


def format_sections(data):
    identity, total = data["identificacion"], data["totales"]
    tokens = total["tokens"]["total_tokens"]
    state = data["calidad_medicion"]["estado_captura"].replace("_", " ").capitalize()
    lines = ["# Observabilidad de HU", "", f"**{fmt(identity['proyecto'])}** · {fmt(identity['cambio'])} · Harness {fmt(identity['version_harness'])}",
             "", f"HU {fmt(identity['hu'])} · Usuario {fmt(identity['desarrollador'])} · Ejecución {fmt(data['ejecucion']['id'])}",
             "", "| Tokens observados | Ventana de captura (ms) | Aprobaciones |",
             "| ---: | ---: | ---: |",
             f"| **{fmt(tokens)}** | **{fmt(data['ejecucion']['intervalo_captura_ms'])}** | **{fmt(data['intervencion_humana']['aprobaciones'])}** |",
             "", "| Entrada | Lectura caché | Escritura caché | Salida | Razonamiento |",
             "| ---: | ---: | ---: | ---: | ---: |",
             "| " + " | ".join(fmt(total["tokens"][key]) for key in TOKENS[:-1]) + " |",
             "", "## Consumo por agente", ""]
    agents = sorted(data["desgloses"]["por_agente"], key=lambda row: (-(row["tokens"]["total_tokens"] or 0), row["agente"]))
    if tokens and agents:
        lines.extend(["```mermaid", "---", "config:", "  packet:", "    bitsPerRow: 100", "    showBits: false",
                      "    bitWidth: 6", "    rowHeight: 34", "---", "packet"])
        start = cumulative = 0
        for item in agents:
            value = item["tokens"]["total_tokens"] or 0
            cumulative += value
            stop = (200 * cumulative + tokens) // (2 * tokens)
            if stop > start:
                lines.append(f"{start}-{stop - 1}: \"{item['agente']} {percent(proportion(value, tokens))}\"")
            start = stop
        lines.extend(["```", ""])
    lines.extend(["| Agente | Tokens | Participación | Duración (ms) |", "| --- | ---: | ---: | ---: |"])
    for item in agents:
        value = item["tokens"]["total_tokens"]
        lines.append(f"| {item['agente']} | {fmt(value)} | {percent(proportion(value, tokens))} | {fmt(item['duracion_agente_ms'])} |")
    lines.extend(["", "## Fases OpenSpec y del harness", "", "| Fase | Tokens | Participación | Duración (ms) |",
                  "| --- | ---: | --- | ---: |"])
    for row in data["desgloses"]["por_fase"]:
        value = row["tokens"]["total_tokens"]
        points = proportion(value, tokens)
        share = "—"
        if points is not None:
            length = (points + 250) // 500
            share = "`" + "█" * length + "░" * (20 - length) + "` " + percent(points)
        lines.append(f"| {row['fase']} | {fmt(value)} | {share} | {fmt(row['duracion_fase_ms'])} |")
    lines.extend(["", "## Cruce de fase, agente, modelo y esfuerzo", "",
                  "| Fase | Agente | Rol | Modelo | Esfuerzo configurado | Tokens | Latencia sumada (ms) |",
                  "| --- | --- | --- | --- | --- | ---: | ---: |"])
    for row in data["desgloses"]["cruce"]:
        columns = [row[key] for key in ("fase", "agente", "rol", "modelo", "esfuerzo_configurado")]
        columns += [row["tokens"]["total_tokens"], row["duracion_intentos_ms"]]
        lines.append("| " + " | ".join(map(fmt, columns)) + " |")
    lines.extend(["", "## Calidad de la medición y entrega", "",
                  f"- Captura **{state}** · {data['calidad_medicion']['eventos_observados']} eventos observados. Cobertura informativa.",
                  "- El guion indica dato desconocido. La cuota de cuenta y la participación de tokens son métricas distintas.",
                  f"- Cuota de 5 h atribuible {fmt(data['cuota_5h']['atribuible_hu_pp'])} pp · Costo API estimado {fmt(data['costos']['estimado_api'])}.",
                  f"- Intentos con latencia {total['intentos_con_duracion']} · Latencia sumada {fmt(total['duracion_intentos_ms'])} ms.",
                  f"- Archivos modificados {fmt(data['productividad']['archivos_modificados'])} · Tareas OpenSpec acreditadas {fmt(data['productividad']['tareas_openspec_completadas'])}.",
                  f"- Pruebas locales {fmt(data['calidad']['gate_local'])} · Verify {fmt(data['calidad']['verify'])}.",
                  f"- Candidato {fmt(data['trazabilidad']['candidate_digest'])} · Commit {fmt(data['trazabilidad']['commit'])} · PR {fmt(data['trazabilidad']['pr'])}.", ""])
    return "\n".join(lines).encode("utf-8")


def rendered_reports(cut):
    data = report(cut)
    files = {"observabilidad.json": canonical(data), "observabilidad.md": format_sections(data)}
    metadata = {"corte_sha256": data["corte_sha256"],
                "estado_captura": data["calidad_medicion"]["estado_captura"],
                "files": {name: hashlib.sha256(value).hexdigest() for name, value in sorted(files.items())}}
    return files, metadata


def emit(root, cut):
    files, metadata = rendered_reports(cut)
    case = f"docs/hu/{slug(cut['change'])}"
    current = {name: native_path(path_at(root, f"{case}/{name}")) for name in files}
    if any(path.exists() and path.read_bytes() != files[name] for name, path in current.items()):
        raise ValueError("OBS_EXISTING_CUT_REVIEW_REQUIRED")
    for name, payload in files.items():
        write_atomic(root, f"{case}/{name}", payload)
    return metadata


def generate(root, change, run=None, evidence=None):
    cut = freeze(root, change, run, evidence)
    save_cut(root, cut)
    return emit(root, cut)


def save_cut(root, cut):
    encoded = canonical(cut)
    if len(encoded) > MAX_CUT:
        raise ValueError("OBS_CUT_LIMIT")
    sha = hashlib.sha256(encoded).hexdigest()
    write_atomic(root, f"{STATE}/cortes/{sha}.json", encoded)
    return sha


def load_cut(root, sha):
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("OBS_INVALID_CUT_DIGEST")
    cut = read_json(path_at(root, f"{STATE}/cortes/{sha}.json"), MAX_CUT)
    if digest(cut) != sha:
        raise ValueError("OBS_CUT_HASH_MISMATCH")
    return cut


def closing_report(root, project, handoff, manifest, run=None, measurements=None, developer=None):
    base = manifest["local_path"]
    gate = read_json(path_at(root, f"{base}/gate.json"))
    results = read_json(path_at(root, f"{base}/resultados.json"))
    cut = closing_cut(root, project, handoff, manifest, gate, results, run, measurements, developer)
    return emit(root, cut)


def closing_cut(root, project, handoff, manifest, gate, results, run=None, measurements=None, developer=None):
    """Freeze only evidence bound to the reviewed candidate and plan."""
    identity = handoff["identity"]
    record = handoff["evidence"]
    if (manifest["candidate_digest"] != handoff["scope"]["candidate_digest"] or
            gate["plan_id"] != manifest["plan_id"] or
            any(results[key] != manifest[key] for key in ("plan_id", "candidate_digest"))):
        raise ValueError("OBS_FOREIGN_CANDIDATE_EVIDENCE")
    plan_ref = record["tests"].get("plan")
    changes = None
    if plan_ref and ref(plan_ref.get("path")):
        plan_path = path_at(root, plan_ref["path"])
        if plan_path.is_file() and hashlib.sha256(plan_path.read_bytes()).hexdigest() == plan_ref.get("sha256"):
            plan = read_json(plan_path, MAX_CUT)
            if plan["candidate_digest"] == manifest["candidate_digest"] and plan["plan_id"] == manifest["plan_id"]:
                changes = len({row["path"] for row in plan["changes"]})
    tasks_relative = f"openspec/changes/{slug(identity['change'])}/tasks.md"
    tasks_count = None
    for item in record.get("artifacts", []):
        if item.get("path") == tasks_relative:
            path = path_at(root, tasks_relative)
            if path.is_file():
                content = native_path(path).read_bytes()
                if hashlib.sha256(content).hexdigest() == item.get("sha256"):
                    tasks_count = len(re.findall(rb"(?m)^- \[\s*[xX]\s*\] +\d+\.\d+ ", content))
            break
    evidence = {
        "proyecto": project["project"]["name"],
        "hu": label(str(identity["hu_id"])) if identity.get("hu_id") is not None else None,
        "desarrollador": label(developer),
        "version_harness": project.get("inventory", {}).get("observed_kit_version"),
        "candidate_digest": manifest["candidate_digest"], "plan_id": manifest["plan_id"],
        "verify": label(handoff["result"]["status"]), "gate_local": label(gate["status"]),
        "archivos_modificados": changes,
        "tareas_completadas": tasks_count,
        "pruebas": [{key: row.get(key) for key in ("check_id", "status", "executed", "failed", "skipped")}
                    for row in results["records"]],
        "diagnosticos": sorted(Path(row["path"]).stem for row in manifest["files"]
                              if Path(row["path"]).name in ("sast.json", "mutation.json")),
        "fuentes": sorted([{"path": item["path"], "sha256": item["sha256"]}
                          for item in record["tests"].values()
                          if ref(item.get("path")) and re.fullmatch("[0-9a-f]{64}", item.get("sha256", ""))],
                          key=lambda item: item["path"]),
    }
    if measurements:
        evidence.update({key: measurements[key] for key in ("cuota", "costos") if key in measurements})
    identity_key = digest({"change": identity["change"], "plan_id": manifest["plan_id"],
                           "candidate_digest": manifest["candidate_digest"]})
    pointer = f"{STATE}/cierre/{identity_key}.json"
    pointer_path = path_at(root, pointer)
    if pointer_path.is_file():
        cut = load_cut(root, read_json(pointer_path)["corte_sha256"])
        if cut["evidencia"] != evidence or (run is not None and cut["run"] != run):
            raise ValueError("OBS_EXISTING_CUT_REVIEW_REQUIRED")
    else:
        cut = freeze(root, identity["change"], run, evidence)
        write_atomic(root, pointer, canonical({"corte_sha256": save_cut(root, cut)}))
    return cut

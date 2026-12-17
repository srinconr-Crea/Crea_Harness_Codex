import importlib.util
import json
from pathlib import Path

KIT = Path(__file__).resolve().parents[3]
ASSETS = KIT / '.agents/skills/Crea/crea-pruebas/assets'
spec = importlib.util.spec_from_file_location('crea_contract', ASSETS.parent / 'scripts/contract.py')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
digest = contract.digest
safe_path = contract.safe_path
file_hash = contract.file_hash
canonical_bytes = contract.canonical_bytes


def read(path):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('DUPLICATE_JSON_KEY')
            value[key] = item
        return value
    def invalid_constant(value):
        raise ValueError('NONFINITE_JSON_NUMBER')
    return json.loads(Path(path).read_text(encoding='utf-8-sig'),
                      object_pairs_hook=unique, parse_constant=invalid_constant)


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def error(code):
    raise ValueError(code)


def resolve_reference(root, ref, moves=()):
    path = safe_path(root, ref['path'])
    matches = [row for row in moves if row['from'] == ref['path']]
    if len(matches) > 1:
        raise ValueError('REFERENCE_MOVEMENT_AMBIGUOUS')
    if matches:
        movement = matches[0]
        target = safe_path(root, movement['to'])
        if path.exists() and target.exists():
            raise ValueError('ARCHIVE_SOURCE_AND_DESTINATION_PRESENT')
        path = path if path.exists() else target
        if not path.is_file() or file_hash(path, movement.get('normalization', 'identity')) != movement['sha256']:
            raise ValueError('ARCHIVE_REFERENCE_CONTENT_CHANGED')
    if not path.is_file():
        raise ValueError('REFERENCE_MISSING: ' + ref['path'])
    acceptable = {file_hash(path)}
    if matches:
        acceptable.add(file_hash(path, matches[0].get('normalization', 'identity')))
    if ref.get('sha256') and ref['sha256'] not in acceptable:
        raise ValueError('REFERENCE_CHANGED: ' + ref['path'])
    return path


def advisory_summaries(evidence):
    if 'advisory_local' not in evidence:
        return {}, False
    from .schemas import validate_schema
    schema = read(KIT / 'docs/plantillas/handoff.schema.json')
    try:
        return validate_schema({'$defs': schema['$defs'], '$ref': '#/$defs/local_advisory'}, evidence['advisory_local']), False
    except ValueError:
        return {}, True


def render_handoff(handoff, source, source_hash):
    """Una vista reproducible; nunca un segundo registro de estado."""
    identity = handoff['identity']
    lines = [f'<!-- derived_from: {source} sha256: {source_hash} -->',
             f"HU y fase: {identity['hu_id']} / {identity['change']} / {identity['phase']}",
             'Resultado: ' + handoff['result']['status'],
             'Alcance/candidato: ' + handoff['scope']['objective'] + ' / ' + str(handoff['scope']['candidate_digest']),
             'Reglas y evidencia:']
    for rule in handoff['context']['rules']:
        lines.append(f"- {rule['id']}: {rule['path']} ({rule['revision']})")
    refs = list(handoff['evidence']['artifacts']) + list(handoff['scope']['criteria'])
    if handoff['evidence']['tests']:
        refs += list(handoff['evidence']['tests'].values())
    for ref in refs:
        lines.append('- ' + ref['path'])
    if 'planned_checks' in handoff['scope']:
        for check in sorted(handoff['scope']['planned_checks'], key=lambda row: row['id']):
            criteria = ', '.join(sorted(check['criteria']))
            lines.append(f"- Check previsto {check['id']} ({criteria}): " + ', '.join(sorted(check['future_inputs'])))
    matrix = handoff['scope'].get('medallion_validation')
    if matrix:
        lines.append('- Matriz de controles locales: ' + matrix['path'])
    for criterion, ref in sorted(handoff['evidence'].get('medallion_validation_reviews', {}).items()):
        lines.append(f"- Revisión {criterion}: {ref['path']}#{ref.get('anchor', criterion)}")
    summaries, invalid_advisory = advisory_summaries(handoff['evidence'])
    if invalid_advisory:
        lines.append('- Diagnósticos locales informativos con formato inválido.')
    for name, summary in summaries.items():
        lines.append(f"- {name} (informativo): {summary['status']} · {summary['summary']}")
    lines += ['Bloqueos/pendientes: ' + json.dumps(handoff['pending'], ensure_ascii=False, sort_keys=True),
              'Decisión requerida: ' + json.dumps(handoff['continuation']['decision_required'], ensure_ascii=False, sort_keys=True),
              'Siguiente paso: ' + handoff['continuation']['next_step'],
              'Contrato canónico: ' + source]
    if handoff['evidence']['objects']:
        lines += ['','Inventario de objetos (estados independientes):',
                  json.dumps(handoff['evidence']['objects'], ensure_ascii=False, sort_keys=True, indent=2)]
    if 'management' in handoff['context']:
        lines += ['', 'Contexto lógico aprobado:', json.dumps(handoff['context']['management'], ensure_ascii=False, sort_keys=True),
                  'Impacto y observaciones por fase:', json.dumps(handoff['evidence'].get('context_review'), ensure_ascii=False, sort_keys=True)]
    if handoff['evidence']['delivery']:
        delivery = handoff['evidence']['delivery']
        lines += ['', 'Entrega:']
        if 'push_url' in delivery:
            lines.append('URL efectiva de push: ' + delivery['push_url'])
        lines.append(json.dumps(delivery, ensure_ascii=False, sort_keys=True, indent=2))
    for key,label in [('target_snapshot','Snapshot de destino'),('compatibility','Compatibilidad')]:
        if handoff['evidence'].get(key):
            lines += ['',label+':',json.dumps(handoff['evidence'][key],ensure_ascii=False,sort_keys=True)]
    return '\n'.join(lines) + '\n'

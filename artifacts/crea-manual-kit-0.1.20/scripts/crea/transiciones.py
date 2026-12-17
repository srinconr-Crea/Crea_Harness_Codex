"""Contratos locales Crea. Inspecciona y renderiza; nunca ejecuta suites o publica."""
import argparse
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
from urllib.parse import quote, urlencode, urlparse, parse_qs

DEPENDENCY_ERROR = None
try:
    from testing import git_adapter, schemas, medallion, workflow
    from testing.common import KIT, advisory_summaries, read, safe_path, digest, file_hash, render_handoff, resolve_reference
except ImportError as exc:
    DEPENDENCY_ERROR = type(exc).__name__

TRANSITIONS = ('to_apply', 'to_test', 'to_review', 'to_sync', 'to_archive', 'to_publish', 'to_pr')
PHASES = '(planificacion|implementacion|pruebas|revision|cierre|entrega)'
TECHNICAL = ('to_review', 'to_sync', 'to_archive', 'to_publish', 'to_pr')


def select_rules(root, project, layers, capabilities, not_applicable_reason, reader=None):
    if not layers and not capabilities and not not_applicable_reason:
        raise ValueError('NOT_APPLICABLE_REASON_REQUIRED')
    config = project.get('rules')
    if not config or not config['enabled']:
        return []
    if not safe_path(root, config['index_path']).is_file():
        raise ValueError('RULE_INDEX_MISSING')
    paths = list(config['common'])
    for category, selection in [('layers', layers), ('capabilities', capabilities)]:
        for name in selection:
            if name not in config[category]:
                raise ValueError('RULE_SELECTION_NOT_CONFIGURED: ' + name)
            paths.append(config[category][name])
    result, seen = [], set()
    for name in dict.fromkeys(paths):
        path = safe_path(root, name)
        if not path.is_file():
            raise ValueError('RULE_DOCUMENT_MISSING: ' + name)
        payload = reader(name) if reader else path.read_bytes()
        text = payload.decode('utf-8-sig')
        if not re.search(r'^Estado: active\s*$', text, re.M):
            raise ValueError('RULE_DOCUMENT_NOT_ACTIVE: ' + name)
        revision = re.search(r'^Revisión: (.+)$', text, re.M)
        if not revision:
            raise ValueError('RULE_REVISION_REQUIRED: ' + name)
        blocks = re.split(r'^### ([A-Za-z0-9][A-Za-z0-9_-]+)\s*$', text, flags=re.M)
        if len(blocks) < 3:
            raise ValueError('ACTIVE_RULE_DOCUMENT_EMPTY: ' + name)
        for index in range(1, len(blocks), 2):
            rule_id, body = blocks[index:index+2]
            mode = re.search(r'^Comprobación: (automatic|review|human_decision)\s*$', body, re.M)
            if rule_id in seen or not mode:
                raise ValueError('RULE_ID_OR_CHECK_MODE_INVALID: ' + name)
            seen.add(rule_id)
            result.append({'id': rule_id, 'path': name, 'revision': revision[1].strip(),
                           'sha256': __import__('hashlib').sha256(payload).hexdigest(), 'check_mode': mode[1]})
    return result


def validate_handoff(root, name):
    h = read(safe_path(root, name))
    schemas.validate_schema(read(KIT / 'docs/plantillas/handoff.schema.json'), h)
    delivery = h['evidence'].get('delivery')
    if delivery and 'push_url' in delivery:
        from git_destino import repository_key
        if repository_key(delivery['push_url']) != repository_key(delivery['repository']):
            raise ValueError('PUSH_REPOSITORY_IDENTITY_MISMATCH')
    identity = h['identity']
    expected = f"docs/hu/{identity['change']}/handoffs/{identity['phase']}-{identity['attempt']}.json"
    if name != expected:
        raise ValueError('HANDOFF_IDENTITY_MISMATCH')
    if h['previous_handoff'] and h['previous_handoff']['path'] == name:
        raise ValueError('CIRCULAR_HANDOFF_REFERENCE')
    git_adapter.validate_predecessor(root, h, name)
    return h


def render(root, name):
    h = validate_handoff(root, name)
    return render_handoff(h, name, file_hash(safe_path(root, name)))


def save(root, name, content, change):
    prefix = 'docs/hu/' + change + '/'
    if not name.startswith(prefix):
        raise ValueError('OUTPUT_OUTSIDE_CASE')
    suffix = name[len(prefix):]
    if suffix not in ('resumen.md', 'evidencia.md', 'pr.md', 'pr-title.txt', 'pr-body.md') and not re.fullmatch(
            r'handoffs/' + PHASES + r'-[1-9][0-9]*(?:-(entrada|salida|informe))?\.json', suffix):
        raise ValueError('OUTPUT_ROLE_NOT_ALLOWED')
    path = safe_path(root, name)
    if path.exists():
        raise ValueError('OUTPUT_ALREADY_EXISTS_USE_NEW_ATTEMPT')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(content)
    except FileExistsError as exc:
        raise ValueError('OUTPUT_ALREADY_EXISTS_USE_NEW_ATTEMPT') from exc


def capture_snapshot(root, name, boundary):
    """Record a real Git boundary in the canonical handoff's own directory."""
    match = re.fullmatch(r'docs/hu/([A-Za-z0-9][A-Za-z0-9_.-]*)/handoffs/'
                         + PHASES + r'-[1-9][0-9]*[.]json', name)
    if boundary not in ('entry', 'exit') or not match:
        raise ValueError('CANONICAL_HANDOFF_AND_BOUNDARY_REQUIRED')
    stem = name.removesuffix('.json')
    entry = stem + '-entrada.json'
    target = entry if boundary == 'entry' else stem + '-salida.json'
    if boundary == 'exit':
        schema = read(KIT / 'docs/plantillas/handoff.schema.json')
        schemas.validate_schema({'$defs': schema['$defs'], '$ref': '#/$defs/snapshot'},
                                read(safe_path(root, entry)))
    snapshot = git_adapter.observe(root)
    save(root, target, json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n', match[1])
    return {'path': target, 'sha256': file_hash(safe_path(root, target))}


def transfer(root, name, transition, operation=None):
    """Check once and derive the human view from the same validated handoff."""
    source = safe_path(root, name)
    before = file_hash(source)
    handoff = validate_handoff(root, name)
    view = render_handoff(handoff, name, before)
    report = check(root, name, transition, operation)
    if file_hash(source) != before:
        raise ValueError('HANDOFF_CHANGED_DURING_TRANSFER')
    decision = consume(report, report['exit_code'], report['mode'],
                       report['existing_constraints'] if report['check_status'] == 'completed' else None)
    pending = handoff['result']['status'] in ('blocked', 'needs_changes')
    unresolved = any(item['condition_id'] in ('NO_REQUIRED_BLOCKERS', 'IDENTITY_MATCH')
                     and item['class'] == 'blocking_noncompliance' for item in report['findings'])
    if pending or unresolved:
        decision['can_continue'] = False
    report['continuation'] = decision
    report['handoff_markdown'] = view
    report['drafts'] = {
        kind: {key: handoff['evidence'][field][key] for key in ('title', 'body')}
        for kind, field in (('product', 'delivery'), ('setup', 'medallion_setup_pr'))
        if handoff['evidence'].get(field)
    }
    return report


def reference(root, ref, moves=()):
    return resolve_reference(root, ref, moves)


def delivery_digest(content, setup_pr=None, setup_package=None):
    # The resulting commit is checked separately against the tested candidate. It
    # cannot participate in the digest of the content approved before commit.
    approved = {k: content[k] for k in ('title', 'body', 'repository', 'source_branch', 'target_branch')}
    if 'publication' in content:
        approved['publication'] = {k:v for k,v in content['publication'].items()
                                   if k not in ('setup_head','setup_push','setup_observed')}
    if 'push_url' in content:
        approved['push_url'] = content['push_url']
    if setup_pr is not None:
        approved['setup_pr'] = setup_pr
    if setup_package is not None:
        approved['setup_package'] = setup_package
    return digest(approved)


def handoff_delivery_digest(h):
    evidence = h['evidence']
    return delivery_digest(evidence['delivery'], evidence.get('medallion_setup_pr'), evidence.get('medallion_setup_package'))


def github_form(content):
    repo = urlparse(content['repository'])
    if repo.scheme != 'https' or repo.hostname != 'github.com' or repo.username or repo.password or repo.query or repo.fragment:
        raise ValueError('GITHUB_WEB_REPOSITORY_REQUIRED')
    if len(repo.path.strip('/').removesuffix('.git').split('/')) != 2:
        raise ValueError('GITHUB_WEB_REPOSITORY_REQUIRED')
    query = urlencode({'quick_pull': '1', 'title': content['title'], 'body': content['body']})
    url = content['repository'].removesuffix('.git').rstrip('/') + '/compare/' + quote(content['target_branch'], safe='') + '...' + quote(content['source_branch'], safe='') + '?' + query
    decoded = parse_qs(urlparse(url).query)
    if decoded.get('title') != [content['title']] or decoded.get('body') != [content['body']]:
        raise ValueError('PR_FORM_CONTENT_NOT_CONFIRMED')
    return url


def verify_pr(expected, observed):
    normalize = lambda value: value.replace('\r\n', '\n').removesuffix('\n')
    fields = ('title', 'body', 'repository', 'source_branch', 'target_branch', 'head_sha')
    return bool(observed.get('id') and observed.get('url') and observed.get('state') in ('active', 'draft', 'open')
                and all(isinstance(observed.get(k), str) and normalize(observed[k]) == normalize(expected[k]) for k in fields))


def consume(report, code, mode, existing_constraints=None, blocking_conditions=()):
    """Caller passes independently checked previous controls, especially after exit 4."""
    valid = isinstance(report, dict) and report.get('check_status') == 'completed' and code in (0, 2, 3)
    findings = report.get('findings', []) if isinstance(report, dict) else []
    decision = code == 3 and any(x.get('class') == 'human_decision_pending' for x in findings)
    error = not valid or (code == 2 and mode == 'informative') or (code == 3 and not decision)
    if existing_constraints is None:
        can_continue = None
    else:
        can_continue = not existing_constraints and not decision
        if mode == 'enforcing' and ((error and blocking_conditions)
                or (isinstance(report, dict) and report.get('new_control_effect') == 'block')):
            can_continue = False
    return {'can_continue': can_continue, 'validation': 'undetermined' if error else 'completed',
            'scope': 'requested_transition_only', 'independent_authorized_work': True,
            'existing_constraints': existing_constraints}


def check_compatibility(root, project, handoff):
    """Offline observations do not create a global veto or claim a remote recheck."""
    result = {'findings': [], 'existing_constraints': []}
    if not project['delivery'].get('compatibility', {}).get('enabled'):
        return result
    def finding(reason, classification='blocking_noncompliance', owner='principal'):
        result['findings'].append({'condition_id':'TARGET_COMPATIBILITY_CURRENT', 'class':classification,
                                   'reason':reason, 'owner':owner})
    try:
        from testing.schemas import validate_schema
        ref = handoff['evidence'].get('compatibility')
        if not ref or not ref.get('sha256'):
            raise ValueError('COMPATIBILITY_REFERENCE_REQUIRED')
        value = read(reference(root, ref))
        validate_schema(read(KIT / 'docs/plantillas/compatibilidad.schema.json'), value)
        if value['change'] != handoff['identity']['change']:
            raise ValueError('COMPATIBILITY_STORY_MISMATCH')
        if value['source_sha'] != git_adapter.git(root,'rev-parse','HEAD').decode().strip():
            finding('COMPATIBILITY_SOURCE_CHANGED')
        if value['candidate_digest'] != handoff['scope']['candidate_digest']:
            finding('COMPATIBILITY_CANDIDATE_CHANGED')
        if value['freshness'] != 'current':
            finding('TARGET_SNAPSHOT_NOT_CURRENT')
        fresh = value.get('current_target_ref')
        if fresh:
            current = read(reference(root, fresh))
            validate_schema(read(KIT / 'docs/plantillas/git-target-snapshot.schema.json'), current)
            from git_destino import resolve, repository_key
            settings = resolve(project)
            if (current['status'] != 'verified' or current['target_sha'] != value['target_sha']
                or current['change'] != value['change'] or current['target_branch'] != settings['target_branch']
                or current['remote'] != settings['remote']
                or current['repository'] != list(repository_key(project['project']['repository']['url']))):
                finding('TARGET_RECHECK_CHANGED_OR_UNVERIFIED')
        else:
            finding('TARGET_FINAL_RECHECK_REFERENCE_MISSING', 'warning')
        if value['outcome'] == 'conflict_detected':
            finding('COMPATIBILITY_RECONCILIATION_REQUIRED', 'human_decision_pending', 'reviewer')
        elif value['outcome'] in ('requires_review', 'undetermined'):
            finding('COMPATIBILITY_REVIEW_OR_INFORMATION_PENDING', 'warning', 'reviewer')
        inherited = set(value.get('ranges', {}).get('inherited_commits', []))
        approved = set(handoff['scope'].get('git_delivery', {}).get('approved_inherited_commits', []))
        if inherited - approved:
            finding('INHERITED_DELIVERY_SCOPE_REQUIRES_DECISION','human_decision_pending')
        if value.get('functional_obligations'):
            result['existing_constraints'].append('COMPATIBILITY_PLAN_RECONCILIATION_REQUIRED')
    except (ValueError, OSError, KeyError, TypeError, ImportError) as exc:
        finding(str(exc) if isinstance(exc,ValueError) else 'COMPATIBILITY_INSPECTION_UNAVAILABLE','validator_error')
    return result


def check(root, name, transition, operation=None):
    if transition not in TRANSITIONS:
        raise ValueError('TRANSITION_NOT_SUPPORTED')
    report = {'kind': 'transition_report', 'schema_version': '1.0', 'change': 'unknown', 'handoff': name,
              'transition': transition, 'mode': 'informative', 'check_status': 'completed',
              'new_control_effect': 'allow', 'existing_constraints': [], 'findings': [], 'exit_code': 0, 'observation': None}
    enabled = []
    def finding(condition, reason, owner, correction, classification='blocking_noncompliance', observed=None, recheck=None):
        report['findings'].append({'condition_id': condition, 'class': classification,
          'observed': observed or reason, 'reason': reason, 'transition': transition,
          'correction': correction, 'owner': owner, 'preserved_evidence': ['Artefactos primarios no alterados; sujeto al gate vigente'],
          'recheck': recheck or ['Contrato y condición afectada; no ejecutar suites desde este validador']})
    try:
        project = schemas.validate('project', read(safe_path(root, 'docs/proyecto.json')))
        settings = project['workflow'].get('transitions', {'mode': 'informative', 'blocking_conditions': []})
        report['mode'], enabled = settings['mode'], settings['blocking_conditions']
        if report['mode'] == 'enforcing' and enabled:
            reference(root, {'path': settings['promotion_ref']})
        h = read(safe_path(root, name))
        report['change'] = h.get('identity', {}).get('change', 'unknown')
        try:
            validate_handoff(root, name)
        except ValueError as exc:
            finding('TRANSITION_FIELDS', str(exc), 'principal', 'Corregir el contrato en un nuevo intento sin alterar evidencia primaria')
        delivery = h['evidence'].get('delivery')
        provenance = h['scope'].get('git_delivery')
        if delivery or provenance:
            from git_destino import resolve, validate_feature
            selected_delivery = resolve(project)
            if delivery and delivery['target_branch'] != selected_delivery['target_branch']:
                report['existing_constraints'].append('DELIVERY_TARGET_MISMATCH')
            if provenance:
                current_branch = git_adapter.git(root,'branch','--show-current').decode().strip()
                try:
                    validate_feature(project,current_branch)
                    if current_branch != provenance['source_branch'] or selected_delivery['remote'] != provenance['remote']:
                        raise ValueError('DELIVERY_SOURCE_MISMATCH')
                    if delivery and delivery['source_branch'] != current_branch:
                        raise ValueError('DELIVERY_SOURCE_MISMATCH')
                    git_adapter.git(root,'merge-base','--is-ancestor',provenance['branch_start_sha'],'HEAD')
                except ValueError as exc:
                    report['existing_constraints'].append(str(exc))
        if h['continuation']['transition'] != transition:
            finding('IDENTITY_MATCH', 'REQUESTED_TRANSITION_MISMATCH', 'principal', 'Seleccionar el handoff y transición correspondientes')
        context = h['context']
        context_observation = None
        context_error = None
        if project.get('context_management', {}).get('enabled'):
            try:
                from contexto import inspect as inspect_context
                cm = context.get('management', {})
                context_observation = inspect_context(root, project, h['identity']['change'], h['identity']['sender'],
                    h['identity']['phase'], h['scope']['base'] or 'HEAD', cm.get('components', []), cm.get('triggers', []), rule_context=context,
                    dispositions=h['evidence'].get('context_review', {}).get('documents', []), moves=h['scope']['moves'])
                selected = context_observation['semantic']['rules']
            except (ValueError, OSError, ImportError) as exc:
                context_error = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                selected = context['rules']
        else:
            selected = select_rules(root, project, context['layers'], context['capabilities'], context['not_applicable_reason'])
        if selected != context['rules']:
            finding('REFERENCE_EXISTS', 'RULE_SELECTION_OR_REVISION_CHANGED', 'planner', 'Reconciliar la selección compartida; decidir cambios sustantivos antes de Apply')
        refs = h['scope']['criteria'] + context['functional_decisions'] + h['evidence']['artifacts'] + h['evidence']['decisions']
        if h['previous_handoff']:
            refs.append(h['previous_handoff'])
        if h['evidence']['validation_plan']:
            refs.append(h['evidence']['validation_plan'])
        for rule in context['rules']:
            refs.append({'path': rule['path'], 'sha256': rule['sha256']})
        for obj in h['evidence']['objects']:
            for state in ('implementation', 'deployment', 'verification'):
                refs.extend(obj[state]['references'])
        for ref in refs:
            try:
                reference(root, ref, h['scope']['moves'])
            except (ValueError, OSError) as exc:
                finding('REFERENCE_EXISTS', str(exc) if isinstance(exc, ValueError) else 'REFERENCE_IO_ERROR',
                        h['identity']['sender'], 'Corregir la referencia o aportar evidencia real; no repetir pruebas si el recibo válido ya existe')
        if transition == 'to_apply' and not project['project']['setup_complete']:
            report['existing_constraints'].append('PROJECT_SETUP_INCOMPLETE')
        if transition == 'to_publish' and operation not in ('commit', 'push'):
            report['existing_constraints'].append('PUBLICATION_OPERATION_REQUIRED')
        quality_handoff_required = project['validation'].get('local_tests_with_quality_handoff', False)
        matrix_rows = []
        scope = h['scope']
        closure_controls = bool(medallion.architecture_paths(scope['approved_paths'])) and (
            medallion.closure_controls_enabled(root, project, scope['base'])
        )
        matrix_ref = scope.get('medallion_validation')
        matrix_required = bool(matrix_ref) or medallion.validation_matrix_enabled(root, project, scope['base'])
        if project['validation'].get('medallion_architecture', False):
            try:
                approved = set(scope['approved_paths'])
                product_paths = medallion.architecture_paths(approved, expanded=matrix_required)
                if transition != 'to_apply' and scope['base']:
                    changes = git_adapter.collect(root, scope['base'], [])['changes']
                    observed = medallion.architecture_paths(
                        (path for row in changes for path in (row['path'], row['old_path']) if path),
                        expanded=matrix_required)
                    if observed - approved:
                        raise ValueError('MEDALLION_ARCHITECTURE_SCOPE')
                    product_paths.update(observed)
                if product_paths:
                    path = f"docs/hu/{h['identity']['change']}/arquitectura.json"
                    ref = scope.get('medallion_architecture', {})
                    if path not in approved or ref.get('path') != path or not ref.get('sha256'):
                        raise ValueError('MEDALLION_ARCHITECTURE_REFERENCE_REQUIRED')
                    if transition != 'to_apply' and not scope['base']:
                        raise ValueError('MEDALLION_ARCHITECTURE_BASE_REQUIRED')
                    if project['validation'].get('medallion_split_delivery') and transition != 'to_apply':
                        medallion.check_shared_sources(root, approved)
                    medallion.check_architecture(root, read(reference(root, ref)), product_paths,
                                             implemented=transition != 'to_apply', expanded=matrix_required)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                report['existing_constraints'].append('MEDALLION_ARCHITECTURE_REQUIRED')
                finding('REFERENCE_EXISTS', str(exc), 'planner',
                        'Reconciliar el inventario, las rutas y el candidato MEDALLION antes de continuar')
        if matrix_required and medallion.architecture_paths(scope['approved_paths']):
            try:
                matrix_rows = medallion.read_validation_matrix(
                    root, matrix_ref, h['identity']['change'], scope['approved_paths'], closure=closure_controls
                )
            except (ValueError, OSError, KeyError, TypeError) as exc:
                report['existing_constraints'].append('MEDALLION_VALIDATION_MATRIX_REQUIRED')
                finding('REFERENCE_EXISTS', str(exc), 'planner', 'Registrar y aprobar la matriz de validación local')
        if closure_controls:
            try:
                medallion.check_rule_coverage(matrix_rows, {row['id'] for row in context['rules']},
                                          medallion.closure_requirements(scope['approved_paths']))
                final = transition in TECHNICAL
                if final and not scope['base']:
                    raise ValueError('MEDALLION_CONTEXT_BASE_REQUIRED')
                observed = git_adapter.collect(root, scope['base'], [])['changes'] if final else []
                evidence = h['evidence']
                decisions = medallion.check_context_decisions(
                    root, scope.get('medallion_context_decisions', []), set(scope['approved_paths']), observed, final=final
                )
                if transition in ('to_sync', 'to_archive', 'to_publish', 'to_pr'):
                    medallion.check_context_reviews(root, decisions, evidence.get('medallion_context_reviews', {}), scope['moves'])
                    medallion.check_review_conclusions(root, matrix_rows, evidence.get('medallion_rule_conclusions', {}), scope['moves'])
                    from testing.setup_evidence import resolve_package
                    package = resolve_package(root, h)
                    medallion.check_setup_pr(project, evidence['delivery'], evidence['medallion_setup_pr'],
                                         package, h['identity']['change'])
            except (ValueError, OSError, KeyError, TypeError) as exc:
                report['existing_constraints'].append('MEDALLION_CLOSURE_REQUIREMENTS_UNMET')
                finding('EVIDENCE_CURRENT', str(exc), 'principal', 'Reconciliar matriz, contexto y paquete de cierre')
        from publication import check_stage, effective_delivery
        # Only product-bearing changes use two deliveries. A setup-only
        # checkout has no product PR or Databricks candidate to validate.
        has_product = any(p.startswith(('notebooks_databricks/', 'jobs_databricks/'))
                          for p in scope['approved_paths'])
        split = has_product and project['validation'].get('medallion_split_delivery', False)
        if has_product and scope.get('base') and not split and closure_controls:
            previous = git_adapter.git(root, 'show', scope['base'] + ':docs/proyecto.json', '--')
            if json.loads(previous.decode('utf-8-sig'))['validation'].get('medallion_split_delivery'):
                report['existing_constraints'].append('MEDALLION_SPLIT_DELIVERY_DISABLED')
        if not split and (h['evidence'].get('delivery') or {}).get('publication'):
            report['existing_constraints'].append('UNEXPECTED_PUBLICATION_PROJECTION')
        if split and transition in ('to_sync', 'to_archive', 'to_publish', 'to_pr'):
            try:
                check_stage(root, project, h, transition, reference, verify_pr)
            except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
                report['existing_constraints'].append('MEDALLION_PUBLICATION_BLOCKED')
                finding('EVIDENCE_CURRENT', str(exc), 'principal', 'Verificar etapa, PR, SHA y aval DEV')
        if transition == 'to_apply' and 'planned_checks' in scope:
            preview = workflow.preview_coverage(root, project, h, matrix_rows)
            if preview['status'] == 'blocked':
                report['existing_constraints'].append('PLANNED_CHECK_COVERAGE_REQUIRED')
                for problem in preview['blockers']:
                    finding('NO_REQUIRED_BLOCKERS', problem, 'planner',
                            'Corregir la cobertura prevista; no ejecutar las pruebas de Apply.')
        actions = {'to_apply': ['apply'], 'to_archive': ['archive'], 'to_publish': [operation] if operation in ('commit', 'push') else ['commit', 'push'],
                   'to_pr': ['create_pr'] if 'create_pr' in h['scope']['actions'] else []}.get(transition, [])
        if quality_handoff_required and transition in ('to_sync', 'to_pr'):
            actions = ['sync' if transition == 'to_sync' else 'create_pr']
        authorization = h['continuation']['authorization']
        authorized = not actions
        if actions and authorization:
            try:
                reference(root, authorization['response_ref'], h['scope']['moves'])
                authorized = (not set(actions) - set(authorization['actions'])
                              and authorization['context_digest'] == digest(git_adapter.handoff_context(h))
                              and authorization['candidate_digest'] == h['scope']['candidate_digest'])
                if transition in ('to_publish', 'to_pr') or (closure_controls and transition in ('to_sync', 'to_archive')):
                    authorized = authorized and bool(h['evidence']['delivery']) and authorization['delivery_digest'] == handoff_delivery_digest(h)
            except (ValueError, OSError):
                authorized = False
        if not authorized:
            reason = 'APPLY_AUTHORIZATION_MISSING' if transition == 'to_apply' else 'ACTION_AUTHORIZATION_MISSING_OR_STALE'
            report['existing_constraints'].append(reason)
            finding('AUTHORIZATION_SCOPE', reason, 'principal', 'Obtener o referenciar la respuesta humana aplicable a estas acciones y candidato', 'human_decision_pending')
        decision = h['continuation']['decision_required']
        questions = h['pending']['questions'] + ([decision] if decision else [])
        for question in questions:
            if transition in question['transitions']:
                finding('NO_REQUIRED_BLOCKERS', question['reason'], question['owner'], 'Resolver la decisión y reanudar solo lo dependiente', 'human_decision_pending')
        for blocker in h['pending']['blockers']:
            if transition in blocker['transitions']:
                finding('NO_REQUIRED_BLOCKERS', blocker['reason'], blocker['owner'], 'Corregir el pendiente concreto; preservar trabajo independiente')
        observation = git_adapter.observe(root)
        report['observation'] = observation
        snapshots = {}
        for key in ('entry', 'exit'):
            ref = h['scope'][key]
            if ref:
                baseline = read(reference(root, ref, h['scope']['moves']))
                schema = read(KIT / 'docs/plantillas/handoff.schema.json')
                schemas.validate_schema({'$defs': schema['$defs'], '$ref': '#/$defs/snapshot'}, baseline)
                snapshots[key] = baseline
        def allowed(path):
            if path == '.git/HEAD':
                return 'commit' in h['scope']['actions']
            if path == '.git/branch':
                return 'switch_branch' in h['scope']['actions']
            if path == '.git/index':
                return bool({'stage', 'commit'} & set(h['scope']['actions']))
            return any(fnmatchcase(path, pattern) for pattern in h['scope']['write_paths'])
        if 'entry' in snapshots:
            end = snapshots.get('exit', observation)
            delta = git_adapter.scope_changes(snapshots['entry'], end)
            unexpected = [path for path in delta if not allowed(path)]
            if unexpected:
                finding('WRITE_SCOPE', 'OBSERVED_CHANGES_OUTSIDE_ROLE_SCOPE' if 'exit' in snapshots else 'OPEN_INTERVAL_WRITER_UNCERTAIN',
                        h['identity']['sender'] if 'exit' in snapshots else 'principal',
                        'Resolver esas rutas/acciones o reconciliar la autoría; no reiniciar la HU', observed=', '.join(unexpected))
        if 'exit' in snapshots:
            later = git_adapter.scope_changes(snapshots['exit'], observation)
            registered = {name}
            registered.update(h['scope'][key]['path'] for key in ('entry', 'exit') if h['scope'][key])
            later = [path for path in later if path not in registered]
            if later:
                finding('WRITE_SCOPE', 'POST_HANDOFF_CHANGES_REQUIRE_RECONCILIATION', 'principal',
                        'Contrastar cambios posteriores con su escritor/alcance; no atribuirlos al rol cerrado',
                        'warning', observed=', '.join(later))
        if not h['scope']['entry']:
            finding('WRITE_SCOPE', 'ENTRY_SNAPSHOT_UNAVAILABLE', 'principal', 'Capturar una referencia real antes del siguiente escritor; no inventar autoría', 'warning')
        if quality_handoff_required and transition in TECHNICAL:
            quality_path = f"docs/hu/{h['identity']['change']}/entrega-calidad.md"
            quality_refs = [ref for ref in h['evidence']['artifacts'] if ref['path'] == quality_path]
            try:
                if (quality_path not in h['scope']['approved_paths'] or len(quality_refs) != 1
                        or not quality_refs[0].get('sha256')):
                    raise ValueError('QUALITY_HANDOFF_REFERENCE_REQUIRED')
                quality_file = reference(root, quality_refs[0])
                scenarios = medallion.check_quality(quality_file.read_text(encoding='utf-8'))
                missing = {row['quality_id'] for row in matrix_rows if 'quality_id' in row} - scenarios
                if missing:
                    raise ValueError('MEDALLION_VALIDATION_QUALITY_SCENARIO_MISSING: ' + ', '.join(sorted(missing)))
            except (ValueError, OSError) as exc:
                report['existing_constraints'].append('QUALITY_HANDOFF_REQUIRED')
                finding('REFERENCE_EXISTS', str(exc) if isinstance(exc, ValueError) else 'QUALITY_HANDOFF_UNREADABLE',
                        'principal', 'Consolidar entrega-calidad.md y registrar su referencia exacta con SHA-256')
        if transition in TECHNICAL:
            tests = h['evidence']['tests']
            try:
                if not tests:
                    raise ValueError('REQUIRED_TEST_EVIDENCE_MISSING')
                plan = read(reference(root, tests['plan'], h['scope']['moves']))
                results = read(reference(root, tests['results'], h['scope']['moves']))
                configured = project['validation']['testing']
                policy_path = safe_path(root, configured['policy_path'])
                if matrix_rows:
                    medallion.check_validation_plan(matrix_rows, plan, read(policy_path))
                gate = workflow.gate(root, policy_path, safe_path(root, configured['execution_path']), plan, results)
                if gate['status'] != 'passed':
                    raise ValueError('; '.join(gate['blockers']))
                if h['scope']['candidate_digest'] != plan['candidate_digest']:
                    raise ValueError('HANDOFF_TEST_CANDIDATE_MISMATCH')
            except (ValueError, OSError, KeyError, TypeError) as exc:
                report['existing_constraints'].append('REQUIRED_GATE_NOT_SATISFIED')
                finding('EVIDENCE_CURRENT', str(exc) if isinstance(exc, ValueError) else 'GATE_EVIDENCE_UNAVAILABLE',
                        'principal', 'Reconciliar con plan/run/gate; Tester ejecuta solo lo requerido tras cambios reales')
            else:
                summaries, invalid_advisory = advisory_summaries(h['evidence'])
                if invalid_advisory:
                    finding('EVIDENCE_CURRENT', 'ADVISORY_REPORT_INVALID', 'reviewer',
                            'Corregir el resumen informativo del candidato', 'warning')
                for technique, summary in summaries.items():
                    if (summary['plan_id'], summary['candidate_digest']) != (
                            plan.get('plan_id'), plan['candidate_digest']):
                        finding('EVIDENCE_CURRENT', 'ADVISORY_REPORT_STALE', 'reviewer',
                                'Registrar el diagnóstico como histórico o revisar el candidato actual',
                                'warning', observed=technique)
        if transition in ('to_sync', 'to_archive', 'to_publish', 'to_pr'):
            reviews = h['evidence'].get('medallion_validation_reviews', {})
            for row in matrix_rows:
                if row['method'] != 'review':
                    continue
                criterion = row['criterion_id']
                ref = reviews.get(criterion)
                try:
                    if not ref or ref.get('kind') != 'review' or not ref.get('sha256') or not ref.get('anchor'):
                        raise ValueError('MEDALLION_VALIDATION_REVIEW_REQUIRED: ' + criterion)
                    review = reference(root, ref, h['scope']['moves']).read_text(encoding='utf-8-sig')
                    if ref['anchor'] != criterion or not re.search(rf'^### {re.escape(criterion)}\s*\n[^#\s].+', review, re.M):
                        raise ValueError('MEDALLION_VALIDATION_REVIEW_CONCLUSION_MISSING: ' + criterion)
                except (ValueError, OSError) as exc:
                    report['existing_constraints'].append('MEDALLION_VALIDATION_REVIEW_REQUIRED')
                    finding('EVIDENCE_CURRENT', str(exc), 'reviewer', 'Referenciar la conclusión de revisión por criterio')
            kinds = {ref.get('kind') for ref in h['evidence']['artifacts']}
            if not {'review', 'verify'}.issubset(kinds) or h['result']['status'] in ('blocked', 'needs_changes'):
                report['existing_constraints'].append('FAVORABLE_REVIEW_AND_VERIFY_REQUIRED')
        if transition in ('to_publish', 'to_pr') and not project['delivery']['enabled']:
            report['existing_constraints'].append('DELIVERY_DISABLED')
        publication_paths = authorization.get('publication_paths', h['scope']['approved_paths']) if authorization else h['scope']['approved_paths']
        if transition == 'to_publish' and operation == 'commit':
            git_adapter.verify_index(root, publication_paths)
        if transition == 'to_publish' and operation == 'push':
            from git_destino import verify_push_target
            try:
                verify_push_target(root, project, (delivery or {}).get('push_url'))
            except (ValueError, OSError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else 'PUSH_URL_UNVERIFIED'
                report['existing_constraints'].append(reason)
                finding('AUTHORIZATION_SCOPE', reason, 'principal',
                        'Resolver la URL efectiva y presentar el destino correcto para aprobación antes de publicar')
        if transition == 'to_publish' and operation == 'push' and 'REQUIRED_GATE_NOT_SATISFIED' not in report['existing_constraints']:
            delivery = h['evidence']['delivery']
            head = git_adapter.git(root, 'rev-parse', 'HEAD').decode().strip()
            if not delivery or (not split and delivery['head_sha'] != head):
                report['existing_constraints'].append('LOCAL_COMMIT_NOT_CONFIRMED_BEFORE_PUSH')
            else:
                projection = plan.get('provenance', {}).get('projection')
                if not projection:
                    report['existing_constraints'].append('COMMIT_EQUIVALENCE_NOT_SUPPORTED_FOR_LEGACY_PLAN')
                else:
                    try:
                        view = workflow.observe_plan(root, safe_path(root, configured['policy_path']),
                                                     safe_path(root, configured['execution_path']), plan)
                        if split:
                            from publication import verify_projection
                            verify_projection(root, project, h, plan, view, publication_paths)
                        else:
                            git_adapter.verify_commit(root, plan['base_ref'], head, view, publication_paths)
                    except ValueError as exc:
                        report['existing_constraints'].append('COMMIT_NOT_EQUIVALENT_BEFORE_PUSH')
                        finding('EVIDENCE_CURRENT', str(exc), 'principal', 'Corregir árbol/rango antes de push y volver a comprobar evidencia vigente')
        if transition == 'to_pr':
            delivery = effective_delivery(h) if split else h['evidence']['delivery']
            if not delivery or not delivery.get('push_ref'):
                report['existing_constraints'].append('PUSH_NOT_CONFIRMED')
            else:
                pushed = read(reference(root, delivery['push_ref']))
                if any(pushed.get(k) != delivery[k] for k in ('repository', 'source_branch', 'head_sha')):
                    report['existing_constraints'].append('PUSH_IDENTITY_MISMATCH')
                if not split and git_adapter.git(root, 'rev-parse', 'HEAD').decode().strip() != delivery['head_sha']:
                    report['existing_constraints'].append('PUSHED_COMMIT_NOT_LOCAL_HEAD')
                if 'REQUIRED_GATE_NOT_SATISFIED' not in report['existing_constraints']:
                    projection = plan.get('provenance', {}).get('projection')
                    if projection:
                        view = workflow.observe_plan(root, safe_path(root, configured['policy_path']),
                                                     safe_path(root, configured['execution_path']), plan)
                        if split:
                            from publication import verify_projection
                            verify_projection(root, project, h, plan, view, publication_paths)
                        else:
                            git_adapter.verify_commit(root, plan['base_ref'], delivery['head_sha'], view, publication_paths)
                    elif split:
                        report['existing_constraints'].append('PROJECTION_REQUIRED')
                if delivery['status'] == 'created_verified':
                    if not delivery.get('observed_ref') or not verify_pr(delivery, read(reference(root, delivery['observed_ref']))):
                        report['existing_constraints'].append('PR_CONTENT_OR_IDENTITY_NOT_CONFIRMED')
        if project.get('context_management', {}).get('enabled'):
            try:
                if context_error:
                    raise ValueError(context_error)
                from contexto import check as check_context
                context_report = check_context(root, project, h, context_observation)
                for item in context_report['findings']:
                    finding(item['condition_id'], item['reason'], 'principal',
                            'Reconciliar la selección/impacto con Planner y Reviewer; conservar recibos técnicos vigentes')
            except (ValueError, OSError, ImportError, TypeError, KeyError) as exc:
                context_error = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                finding('CONTEXT_SOURCES_CURRENT', context_error, 'principal',
                        'Resolver la inspección indeterminada; consultar gates previos por separado', 'validator_error')
        lifecycle_error = None
        try:
            from testing import catalog
            policy_path=safe_path(root, project['validation']['testing']['policy_path'])
            opted_in=policy_path.is_file() or 'test_inventory_review' in h['evidence'] or bool(set(enabled)&{'TEST_INVENTORY_RECONCILED','TEST_RETIREMENT_REVIEWED'})
            configured_policy = schemas.validate('policy', read(policy_path)) if opted_in else None
            for item in catalog.review(root, configured_policy, h) if configured_policy is not None else []:
                finding(item['condition_id'], item['reason'], item['owner'],
                        'Reconciliar inventario o decisión de retiro con Reviewer; conservar recibos válidos')
        except (ValueError, OSError, ImportError, KeyError, TypeError) as exc:
            lifecycle_error = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            finding('TEST_INVENTORY_RECONCILED', lifecycle_error, 'principal',
                    'Resolver dependencia/contrato; no instalar ni ejecutar suites', 'validator_error')
        compatibility_error = False
        if transition in ('to_publish','to_pr'):
            from git_alcance import check_scope
            delivery_scope = check_scope(root,project,h)
            for reason in delivery_scope['issues']:
                report['existing_constraints'].append(reason)
                if reason=='INHERITED_DELIVERY_SCOPE_REQUIRES_DECISION':
                    finding('NO_REQUIRED_BLOCKERS',reason,'principal',
                            'Presentar commits heredados y obtener la decisión concreta de alcance','human_decision_pending')
            inspected = check_compatibility(root,project,h)
            report['existing_constraints'].extend(inspected['existing_constraints'])
            for item in inspected['findings']:
                finding(item['condition_id'],item['reason'],item['owner'],
                        'Revalidar snapshot/compatibilidad o reconciliar la decisión concreta; conservar evidencia intacta',item['class'])
                compatibility_error = compatibility_error or item['class']=='validator_error'
        human = any(f['class'] == 'human_decision_pending' for f in report['findings'])
        blocking = report['mode'] == 'enforcing' and any(f['class'] == 'blocking_noncompliance' and f['condition_id'] in enabled for f in report['findings'])
        report['new_control_effect'] = 'block' if blocking else 'report_only' if report['findings'] else 'allow'
        report['exit_code'] = 3 if human else 2 if blocking else 0
        if (context_error or lifecycle_error or compatibility_error) and not human:
            report['check_status'], report['exit_code'] = 'validator_error', 4
            report['new_control_effect'] = 'block' if report['mode'] == 'enforcing' and set(enabled) & {'CONTEXT_SOURCES_CURRENT', 'DOCUMENTATION_IMPACT_RECONCILED','TEST_INVENTORY_RECONCILED','TEST_RETIREMENT_REVIEWED','TARGET_COMPATIBILITY_CURRENT'} else 'undetermined'
    except (ValueError, OSError, KeyError, TypeError, ImportError) as exc:
        report['check_status'], report['new_control_effect'], report['exit_code'] = 'validator_error', 'undetermined', 4
        finding('TRANSITION_FIELDS', str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                'principal', 'Resolver la comprobación no completada y consultar controles previos por sus mecanismos actuales', 'validator_error')
    return report


def main():
    if DEPENDENCY_ERROR:
        print(json.dumps({'check_status': 'validator_error', 'reason': 'DEPENDENCY_UNAVAILABLE',
                          'new_control_effect': 'undetermined', 'exit_code': 4}))
        return 4
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['snapshot', 'transfer', 'check', 'render'])
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--handoff', required=True)
    parser.add_argument('--transition', choices=TRANSITIONS)
    parser.add_argument('--operation', choices=['commit', 'push'], help='Paso de entrega de to_publish; push comprueba el commit antes de publicar')
    parser.add_argument('--out')
    parser.add_argument('--boundary', choices=('entry', 'exit'))
    args = parser.parse_args()
    if args.action in ('check', 'transfer') and not args.transition:
        parser.error('--transition is required for check and transfer')
    if args.action == 'snapshot' and (not args.boundary or args.out):
        parser.error('snapshot requires --boundary and writes to the canonical snapshot path')
    try:
        if args.action == 'snapshot':
            print(json.dumps(capture_snapshot(args.repo, args.handoff, args.boundary), ensure_ascii=False))
            return 0
        if args.action == 'render':
            output = render(args.repo, args.handoff)
            change = validate_handoff(args.repo, args.handoff)['identity']['change']
            code = 0
        else:
            validator = transfer if args.action == 'transfer' else check
            report = validator(args.repo, args.handoff, args.transition, args.operation)
            change, code = report['change'], report['exit_code']
            displayed = {k: v for k, v in report.items() if k != 'observation'} if args.action == 'transfer' else report
            output = json.dumps(displayed, ensure_ascii=False, indent=2) + '\n'
        if args.out:
            # Keep transfer's diagnostic and rendered view on stdout; a persisted
            # report uses the same schema as check and excludes the derived fields.
            if args.action == 'transfer':
                report = {k: v for k, v in report.items() if k not in ('continuation', 'handoff_markdown', 'drafts')}
                save(args.repo, args.out, json.dumps(report, ensure_ascii=False, indent=2) + '\n', change)
            else:
                save(args.repo, args.out, output, change)
        print(output, end='')
        return code
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({'check_status': 'validator_error', 'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}))
        return 4


if __name__ == '__main__':
    raise SystemExit(main())

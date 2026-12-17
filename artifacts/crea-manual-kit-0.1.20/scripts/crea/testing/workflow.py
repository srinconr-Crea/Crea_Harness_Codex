"""Acciones separadas plan/run/gate. Planificar nunca ejecuta suites."""
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
import json
import platform
import re

from . import execution, git_adapter, reports, schemas, catalog, attempts, medallion
from .common import ASSETS, KIT, contract, digest, file_hash, read, safe_path, write


def load(policy_path, settings_path, root=None):
    policy = schemas.validate('policy', read(policy_path))
    settings = schemas.validate('execution', read(settings_path))
    if 'local_environment_path' in settings:
        from entorno_local import resolve
        if root is None:
            root = next((p for p in Path(settings_path).resolve().parents
                         if (p / 'docs/proyecto.json').is_file()), None)
        if root is None:
            raise ValueError('EXPLICIT_ENVIRONMENT_ROOT_REQUIRED')
        settings = resolve(root, settings)
    contract.validate_policy(policy)
    git_adapter.validate_outputs(settings['outputs'])
    project_file = Path(root) / 'docs/proyecto.json' if root is not None else None
    if project_file and project_file.is_file():
        project = read(project_file)
        if project.get('validation', {}).get('local_tests_with_quality_handoff'):
            if any(check['kind'] != 'pytest' or check['environment'] != 'local'
                   or check['effect'] != 'local_execution' for check in policy['checks']):
                raise ValueError('MEDALLION_TEST_POLICY_MUST_BE_LOCAL')
            for check in policy['checks']:
                unit_criterion = any(item.startswith('MEDALLION-UNIT-') for item in check['criteria'])
                if unit_criterion or check['id'].startswith('medallion-unit-'):
                    validate_medallion_unit(check)
    for check in policy['checks']:
        for output in settings['outputs']:
            if any(fnmatchcase(output, pat) for pat in check['inputs']):
                raise ValueError('GENERATED_OUTPUT_IS_A_CHECK_INPUT')
    return policy, settings


def validate_medallion_unit(check):
    argv = check['argv']
    runner = 'scripts/crea/run_pytest.py'
    index = argv.index(runner) if runner in argv else 0
    arguments = argv[index + 1:]
    nodeid = re.compile(r'tests/hu/[a-zA-Z0-9_-]+/test_[\w-]+\.py::[^\r\n]+')
    if '-p' in arguments:
        plugin = arguments.index('-p')
        if arguments[plugin:plugin + 2] == ['-p', 'no:cacheprovider']:
            arguments = arguments[:plugin] + arguments[plugin + 2:]
    if (not check['id'].startswith('medallion-unit-')
            or not check['criteria'] or any(not item.startswith('MEDALLION-UNIT-') for item in check['criteria'])
            or tuple(argv[:index]) not in (
                ('python',), ('python', '-B'), ('python', '-B', '-X', 'utf8'))
            or arguments.count('--medallion-unit-local') != 1
            or not any(nodeid.fullmatch(arg) for arg in arguments)
            or any(not (nodeid.fullmatch(arg) or arg in ('-q', '--medallion-unit-local')
                        or arg.startswith(('--junitxml=', '--crea-inventory='))) for arg in arguments)):
        raise ValueError('MEDALLION_UNIT_SELECTION_REQUIRES_OFFLINE_NODEIDS')


def adapter_digest(context=False):
    paths = sorted((KIT / 'scripts/crea/testing').glob('*.py'))
    paths += sorted(ASSETS.glob('*.schema.json'))
    paths += [ASSETS.parent / 'scripts/contract.py', KIT / 'scripts/crea/pruebas.py', KIT / 'scripts/crea/run_pytest.py']
    paths += [KIT / 'docs/plantillas/handoff.schema.json', KIT / 'docs/plantillas/validaciones-locales.schema.json',
              KIT / 'scripts/crea/transiciones.py']
    if context:
        paths += [KIT / 'scripts/crea/contexto.py']
    paths += [p for p in (KIT / 'scripts/crea').glob('*.py')
              if p.name in ('entorno_local.py', 'team_common.py', 'entrega.py', 'compatibilidad.py',
                            'git_destino.py', 'git_alcance.py')]
    return digest({p.relative_to(KIT).as_posix(): file_hash(p) for p in paths})


def environment_provenance(settings_path, settings):
    source = read(settings_path)
    if 'local_environment_path' not in source:
        return {}
    return {'local_environment': {'schema_version': '1.0', 'source_digest': digest(source),
                                 'python_executable': settings['python_executable']}}


def projection_for(root, project, settings):
    if not project or 'transitions' not in project['workflow']:
        return None
    import re
    changes = {m[1] for path in settings['outputs']
               if (m := re.match(r'docs/hu/([a-zA-Z0-9_-]+)/pruebas/', path))}
    if len(changes) != 1:
        return None
    change = next(iter(changes))
    parent = Path(root) / 'docs/hu' / change / 'handoffs'
    paths = [p for p in parent.glob('planificacion-*.json')
             if re.fullmatch(r'planificacion-[1-9][0-9]*\.json', p.name)]
    if not paths:
        return None
    source = max(paths, key=lambda p: int(p.stem.split('-')[1]))
    h = schemas.validate_schema(read(KIT / 'docs/plantillas/handoff.schema.json'), read(source))
    if h['identity']['change'] != change:
        raise ValueError('HANDOFF_IDENTITY_MISMATCH')
    if 'management' in h['context']:
        from contexto import validate_logical
        validate_logical(project, h['context']['management'])
    context = git_adapter.handoff_context(h)
    history = {}
    for draft in ('pr-title.txt', 'pr-body.md'):
        path = parent.parent / draft
        if path.is_file():
            history[path.relative_to(Path(root)).as_posix()] = file_hash(path)
    if project.get('validation', {}).get('medallion_split_delivery') and any(
            name.startswith('openspec/changes/' + change + '/') for name in h['scope']['approved_paths']):
        moves = {m['from'] for m in h['scope']['moves']}
        required = {name for name in h['scope']['approved_paths']
                    if name.startswith('openspec/changes/' + change + '/')}
        if not required <= moves:
            raise ValueError('MEDALLION_ARCHIVE_MAP_INCOMPLETE')
        if any('/specs/' in name for name in required) and not h['scope']['sync']:
            raise ValueError('MEDALLION_SYNC_MAP_REQUIRED')
    for prior in parent.glob('*.json'):
        if re.fullmatch(git_adapter.PHASE_PATTERN + r'-[1-9][0-9]*\.json', prior.name):
            data = schemas.validate_schema(read(KIT / 'docs/plantillas/handoff.schema.json'), read(prior))
            if data['identity']['change'] != change:
                raise ValueError('HANDOFF_HISTORY_IDENTITY_MISMATCH')
            history[prior.relative_to(Path(root)).as_posix()] = file_hash(prior)
    version = 'content-v3' if any(key in h['scope'] for key in ('git_delivery', 'compatibility_artifacts')) else 'content-v2'
    result = {'version': version, 'change': change, 'context': context, 'history': history,
              'moves': h['scope']['moves'], 'sync': h['scope']['sync'], 'git_inputs': h['scope']['git_inputs']}
    if version == 'content-v3':
        result['compatibility_artifacts'] = h['scope'].get('compatibility_artifacts', [])
        for row in result['compatibility_artifacts']:
            target = safe_path(root, row['path'])
            if target.is_file():
                history[row['path']] = file_hash(target)
    return result


def candidate_receipt(root, base, policy, settings, projection, history=()):
    inputs = [pattern for check in policy['checks'] for pattern in check['inputs']]
    if projection:
        return git_adapter.content_view(root, base, settings['outputs'], projection, inputs, history)
    if any(fnmatchcase(name, pattern) for name in history for pattern in inputs):
        raise ValueError('GENERATED_OUTPUT_IS_A_CHECK_INPUT')
    return git_adapter.collect(root, base, settings['outputs'], history)


def preview_coverage(root, project, handoff, rows, criteria=()):
    """Select from proposed paths without treating future checks as executable."""
    scope = handoff['scope']
    policy_path = project['validation']['testing']['policy_path']
    policy = schemas.validate('policy', read(safe_path(root, policy_path)))
    required = set(criteria) | {row['criterion_id'] for row in rows if row['method'] == 'check'}
    planned = scope.get('planned_checks', [])
    known = {check['id']: check for check in policy['checks']}
    approved = set(scope['approved_paths'])
    blockers, declared, deferred, future_paths = [], set(), set(), set()
    for check in planned:
        check_id = check['id']
        if check_id in declared or check_id in known:
            blockers.append('PLANNED_CHECK_ID_ALREADY_REGISTERED_OR_DUPLICATE: ' + check_id)
        declared.add(check_id)
        deferred.update(check['criteria'])
        for name in check['future_inputs']:
            target = safe_path(root, name)
            if name not in approved or any(character in name for character in '*?[]') or target.exists():
                blockers.append('PLANNED_INPUT_MUST_BE_NEW_AND_APPROVED: ' + name)
            else:
                future_paths.add(name)
    # New test files may need a rule alongside the new check. The final plan
    # reclassifies every actual path against the reviewed policy after Apply.
    changes = [{'path': name, 'status': 'M' if safe_path(root, name).is_file() else 'A'}
               for name in sorted(approved)]
    existing_criteria = required - deferred
    ids = set(project['validation']['required_checks'])
    ids.update(check['id'] for check in known.values() if existing_criteria.intersection(check['criteria']))
    plan = contract.build_plan(root, policy, changes, scope['base'], existing_criteria,
                               required_check_ids=ids)
    blockers.extend(reason for reason in plan['blockers']
                    if reason not in {'UNCLASSIFIED_PATH: ' + name for name in future_paths})
    return {'status': 'blocked' if blockers else 'preview_ready', 'executable': False,
            'existing_checks': [check['check_id'] for check in plan['selected']],
            'planned_checks': planned, 'required_criteria': sorted(required | deferred),
            'blockers': sorted(set(blockers))}


def materialized_checks(root, policy, context):
    registered = {check['id']: check for check in policy['checks']}
    planned = context.get('planned_checks', [])
    for expected in planned:
        name = expected['id']
        check = registered.get(name)
        if (not check or not check['configured'] or not check['argv']
                or check['environment'] != 'local' or check['effect'] != 'local_execution'
                or set(expected['criteria']) - set(check['criteria'])):
            raise ValueError('PLANNED_CHECK_NOT_MATERIALIZED: ' + name)
        for path in expected['future_inputs']:
            if not safe_path(root, path).is_file() or not any(fnmatchcase(path, pattern) for pattern in check['inputs']):
                raise ValueError('PLANNED_CHECK_INPUT_NOT_MATERIALIZED: ' + name + ': ' + path)
    return {check['id'] for check in planned}


def make_plan(root, policy_path, settings_path, base, criteria, projection=None, change=None, attempt=None, revalidating=False):
    policy, settings = load(policy_path, settings_path, root)
    original_policy, original_settings = policy, settings
    project_path = Path(root) / 'docs/proyecto.json'
    project = schemas.validate('project', read(project_path)) if project_path.is_file() else None
    history = attempts.historical_outputs(root, policy, settings, change, attempt)
    resolution = None
    if 'attempt_templates' in settings:
        if projection is None and change:
            planning = projection_for(root, project, {'outputs': [f'docs/hu/{change}/pruebas/plan.json']})
            if planning and 'medallion_validation' in planning['context']:
                projection = planning
        context = (projection or {}).get('context', {})
        # Metadata Git plus pure selection; neither stage imports a client suite.
        raw = candidate_receipt(root, base, policy, {**settings, 'outputs': []}, None, history)
        changed_paths = {name for row in raw['changes'] for name in (row['path'], row['old_path']) if name}
        matrix_required = (project and medallion.architecture_paths(changed_paths)
                           and medallion.validation_matrix_enabled(root, project, raw['base_sha']))
        closure = bool(matrix_required and medallion.closure_controls_enabled(root, project, raw['base_sha']))
        if matrix_required or 'medallion_validation' in context:
            approved = context.get('approved_paths', ())
            rows = medallion.read_validation_matrix(root, context.get('medallion_validation'), change, approved, closure=closure)
            if closure:
                medallion.check_rule_coverage(rows, {rule['id'] for rule in context.get('rules', [])},
                                          medallion.closure_requirements(approved))
                medallion.check_context_decisions(root, context.get('medallion_context_decisions', []),
                                              set(approved), raw['changes'], final=True)
            criteria = sorted(set(criteria) | {row['criterion_id'] for row in rows if row['method'] == 'check'})
        required = materialized_checks(root, policy, context)
        preliminary = contract.build_plan(root, policy, raw['changes'], raw['base_sha'], criteria,
                                          required_check_ids=required)
        policy, settings, resolution = attempts.resolve(root, policy, settings, change, attempt,
                                                       {c['check_id'] for c in preliminary['selected']})
    projection = projection or projection_for(root, project, settings)
    if projection and 'history' not in projection:
        # Freeze existing contracts once, never future hashes or a growing list.
        projection = {**projection, 'history': {}}
        parent = Path(root) / 'docs/hu' / projection['change'] / 'handoffs'
        import re
        for draft in ('pr-title.txt', 'pr-body.md'):
            path = parent.parent / draft
            if path.is_file():
                projection['history'][path.relative_to(Path(root)).as_posix()] = file_hash(path)
        for path in parent.glob('*.json'):
            if re.fullmatch(git_adapter.PHASE_PATTERN + r'-[1-9][0-9]*\.json', path.name):
                projection['history'][path.relative_to(Path(root)).as_posix()] = file_hash(path)
        if projection.get('version') == 'content-v3':
            for row in projection.get('compatibility_artifacts', []):
                target = safe_path(root, row['path'])
                if target.is_file():
                    projection['history'][row['path']] = file_hash(target)
    receipt = candidate_receipt(root, base, policy, settings, projection, history)
    provenance = {'git_input_digest': receipt['input_digest'], 'execution_digest': digest(settings),
                  'adapter_digest': adapter_digest(bool(project and project.get('context_management', {}).get('enabled'))), 'project_digest': digest(project)}
    provenance.update(environment_provenance(settings_path, settings))
    if projection:
        provenance['projection'] = projection
    required = sorted(set(project['validation']['required_checks'] if project else [])
                      | materialized_checks(root, original_policy, (projection or {}).get('context', {})))
    if resolution:
        # Required project checks participate even when no path/criterion selected them.
        selection = contract.build_plan(root, original_policy, receipt['changes'], receipt['base_sha'], criteria, required_check_ids=required)
        policy, settings, resolution = attempts.resolve(root, original_policy, original_settings, change, attempt,
                                                       {c['check_id'] for c in selection['selected']})
        receipt = candidate_receipt(root, base, policy, settings, projection, history)
        provenance['git_input_digest'] = receipt['input_digest']
        provenance['execution_digest'] = digest(settings)
        provenance['execution_resolution'] = resolution
    if 'lifecycle' in policy:
        selection = contract.build_plan(root, policy, receipt['changes'], receipt['base_sha'], criteria, required_check_ids=required)
        obligations = catalog.expected(policy, [c['check_id'] for c in selection['selected']])
        for name, expectation in (projection or {}).get('context', {}).get('test_inventory_expected', {}).items():
            if name not in obligations: raise ValueError('EXPECTED_TEST_CHECK_NOT_SELECTED')
            for key in ('files','nodeids','complete_files'):
                obligations[name][key] = sorted(set(obligations[name][key]+expectation[key]))
        provenance['test_inventory'] = {'schema_version':'1.0','expected':obligations}
        reconciled = catalog.reconcile(root, policy, base, settings['outputs'],(projection or {}).get('moves',[]))
        for row in reconciled['rows']:
            if row['git_status'] == 'D': continue
            for name in row['check_ids']:
                if name in obligations:
                    obligations[name]['files'] = sorted(set(obligations[name]['files'] + [row['path']]))
        if any(set(row['check_ids']).intersection(required) for row in policy['lifecycle']['test_inventory'] if row['state']=='retired'):
            raise ValueError('RETIRED_CHECK_STILL_REQUIRED')

    plan = contract.build_plan(root, policy, receipt['changes'], receipt['base_sha'], criteria, provenance, required)
    if any(row['check_id'] in medallion.PRODUCT_CHECKS for row in plan['selected']):
        context = (projection or {}).get('context', {})
        matrix = (medallion.read_validation_matrix(root, context['medallion_validation'], projection['change'],
                                               context['approved_paths'])
                  if 'medallion_validation' in context else ())
        scope = medallion.product_scope(Path(root).resolve(), receipt['changes'], matrix)
        provenance['medallion_product_scope'] = {
            name: {path: evidence for path, evidence in scope.items()
                   if Path(path).suffix in medallion.PRODUCT_CHECK_SUFFIXES[name]
                   and path.startswith(medallion.JOB_ROOT if name == 'medallion-job-json' else medallion.BUSINESS_ROOT)}
            for row in plan['selected'] if (name := row['check_id']) in medallion.PRODUCT_CHECKS
        }
        plan = contract.build_plan(root, policy, receipt['changes'], receipt['base_sha'],
                                   criteria, provenance, required)
    if projection and any(c['check_id'] not in projection['git_inputs'] for c in plan['selected']):
        raise ValueError('GIT_INPUTS_DECLARATION_REQUIRED: use [] only after reviewing independence')
    if project and not project['project']['setup_complete']:
        raise ValueError('PROJECT_SETUP_INCOMPLETE')
    if resolution and not revalidating and any(safe_path(root,name).exists() for name in settings['outputs']):
        raise ValueError('ATTEMPT_ALREADY_EXISTS_USE_NEW_PLAN_AND_OUTPUT_PATHS')
    schemas.validate('plan', plan)
    return plan


def resolved_settings(root, policy_path, settings_path, plan):
    policy, settings = load(policy_path, settings_path, root)
    identity = plan.get('provenance', {}).get('execution_resolution')
    if identity:
        policy, settings, observed = attempts.resolve(root, policy, settings, identity['change'], identity['attempt'], {c['check_id'] for c in plan['selected']})
        if observed != identity: raise ValueError('EXECUTION_RESOLUTION_CHANGED')
    return policy, settings


def observe_plan(root, policy_path, settings_path, plan):
    policy, settings = load(policy_path, settings_path, root)
    provenance = plan.get('provenance', {})
    identity = provenance.get('execution_resolution')
    history = ()
    if identity:
        change, attempt = identity['change'], identity['attempt']
        history = attempts.historical_outputs(root, policy, settings, change, attempt)
        policy, settings, resolution = attempts.resolve(
            root, policy, settings, change, attempt, {row['check_id'] for row in plan['selected']})
        if resolution != identity:
            raise ValueError('EXECUTION_RESOLUTION_CHANGED')
    return candidate_receipt(root, plan['base_ref'], policy, settings, provenance.get('projection'), history)


def current(root, policy_path, settings_path, plan):
    schemas.validate('plan', plan)
    # A historical plan must never silently adopt the new projection.
    projection = plan.get('provenance', {}).get('projection')
    if (not projection and not plan.get('provenance', {}).get('execution_resolution')
            and not any(c['check_id'] in medallion.PRODUCT_CHECKS for c in plan['selected'])
            and 'lifecycle' not in read(policy_path)):
        policy, settings = load(policy_path, settings_path, root)
        receipt = git_adapter.collect(root, plan['base_ref'], settings['outputs'])
        project_path = Path(root) / 'docs/proyecto.json'
        project = schemas.validate('project', read(project_path)) if project_path.is_file() else None
        provenance = {'git_input_digest': receipt['input_digest'], 'execution_digest': digest(settings),
                      'adapter_digest': adapter_digest(bool(project and project.get('context_management', {}).get('enabled'))), 'project_digest': digest(project)}
        provenance.update(environment_provenance(settings_path, settings))
        rebuilt = contract.build_plan(root, policy, receipt['changes'], receipt['base_sha'],
                                      plan['required_criteria'], provenance,
                                      project['validation']['required_checks'] if project else [])
        return rebuilt == plan
    identity = plan.get('provenance', {}).get('execution_resolution', {})
    return make_plan(root, policy_path, settings_path, plan['base_ref'], plan['required_criteria'], projection, identity.get('change'), identity.get('attempt'), revalidating=True) == plan


def environment(settings):
    python = Path(settings['python_executable'] or '')
    if not python.is_absolute() or not python.is_file():
        raise ValueError('INTERPRETER_NOT_CONFIGURED')
    # Include the environment installation, not only the executable launcher.
    prefix = python.parent.parent
    metadata = {}
    for site in (prefix / 'Lib/site-packages', prefix / 'lib'):
        if site.exists():
            for entry in sorted(site.rglob('*.dist-info/METADATA')):
                metadata[entry.relative_to(prefix).as_posix()] = file_hash(entry)
    return digest({'interpreter': file_hash(python), 'location': str(python.resolve()),
                   'platform': platform.platform(), 'packages': metadata})


def report_files(root, config, outputs):
    names = [config['junit_path']]
    if config['coverage_path']:
        names.append(config['coverage_path'])
    if config.get('inventory_path'):
        names.append(config['inventory_path'])
    if any(name not in outputs for name in names):
        raise ValueError('REPORT_NOT_DECLARED_AS_OUTPUT')
    return [safe_path(root, name) for name in names]


def summarize(root, check, config, expected=None):
    data = reports.junit(safe_path(root, config['junit_path']), config['assertion_tests'])
    coverage_data = None
    if config['coverage_path']:
        coverage_data = reports.coverage(safe_path(root, config['coverage_path']),
                                         config['coverage_files'], config['coverage_minimum'])
        data['assertions']['coverage.minimum'] = 'passed' if coverage_data['passed'] else 'failed'
    obligation = expected or {'files':[],'nodeids':[],'complete_files':[]}
    if config.get('inventory_path'):
        data['inventory'] = reports.inventory(safe_path(root, config['inventory_path']), safe_path(root, config['junit_path']), obligation)
    elif any(obligation.values()):
        raise ValueError('REQUIRED_TEST_INVENTORY_ADAPTER_MISSING')
    return data, coverage_data


def run(root, policy_path, settings_path, plan):
    source_policy, settings = load(policy_path, settings_path, root)
    policy = source_policy
    identity = plan.get('provenance', {}).get('execution_resolution')
    if identity:
        policy, settings, resolution = attempts.resolve(root, policy, settings, identity['change'], identity['attempt'], {x['check_id'] for x in plan['selected']})
        if resolution != identity: raise ValueError('EXECUTION_RESOLUTION_CHANGED')
    if not current(root, policy_path, settings_path, plan) or plan['status'] != 'ready':
        raise ValueError('STALE_OR_BLOCKED_PLAN')
    records = []
    catalog = {x['id']: x for x in policy['checks']}
    # Validate every write target before executing the first check; preserve attempts.
    for selected in plan['selected']:
        name = selected['check_id']
        if not all(c.isalnum() or c in '_-' for c in name):
            raise ValueError('CHECK_ID_NOT_PATH_SAFE')
        config = settings['checks'].get(name)
        if config:
            paths = report_files(root, config, settings['outputs'])
            parent = paths[0].parent
            paths += [parent / ('receipt-' + name + '.json'), parent / ('stdout-' + name + '.log'), parent / ('stderr-' + name + '.log')]
            if any(p.relative_to(Path(root).resolve()).as_posix() not in settings['outputs'] for p in paths):
                raise ValueError('UNDECLARED_EVIDENCE_OUTPUT')
            if any(p.exists() for p in paths):
                raise ValueError('ATTEMPT_ALREADY_EXISTS_USE_NEW_PLAN_AND_OUTPUT_PATHS')
    for selected in plan['selected']:
        name = selected['check_id']
        check = catalog[name]
        now = execution.utc()
        record = {'check_id': name, 'input_digest': selected['input_digest'], 'status': 'blocked',
                  'exit_code': None, 'collected': 0, 'executed': 0, 'failed': 0, 'skipped': 0,
                  'assertions': {}, 'evidence': [], 'started_at': now, 'finished_at': now,
                  'environment_id': 'unavailable', 'authorization_ref': None,
                  'reason': 'LOCAL_EXECUTION_NOT_STARTED'}
        config = settings['checks'].get(name)
        try:
            if check['environment'] != 'local' or check['effect'] != 'local_execution' or check['kind'] != 'pytest':
                raise ValueError('CAPABILITY_INACTIVE_REQUIRES_AUTHORIZED_ADAPTER')
            if settings['reviewed_policy_digest'] != digest(source_policy):
                raise ValueError('CATALOG_NOT_REVIEWED')
            if not config:
                raise ValueError('CHECK_REPORT_ADAPTER_NOT_CONFIGURED')
            if set(check['required_assertions']) - set(config['assertion_tests']) - {'coverage.minimum'}:
                raise ValueError('ASSERTION_TEST_MAPPING_MISSING')
            if 'coverage.minimum' in check['required_assertions'] and not config['coverage_path']:
                raise ValueError('COVERAGE_REPORT_REQUIRED')
            record['environment_id'] = environment(settings)
            files = report_files(root, config, settings['outputs'])
            for p in files:
                p.parent.mkdir(parents=True, exist_ok=True)
            options = {}
            if name in medallion.PRODUCT_CHECKS:
                scope = plan['provenance']['medallion_product_scope'][name]
                options['medallion_scope'] = json.dumps(scope, ensure_ascii=True).encode('ascii')
            outcome = execution.run_process(root, check['argv'], settings['python_executable'],
                                            check['timeout_seconds'], **options)
            record.update({key: outcome[key] for key in ('exit_code', 'started_at', 'finished_at')})
            parent = files[0].parent
            for stream in ('stdout', 'stderr'):
                path = parent / (stream + '-' + name + '.log')
                path.write_text(outcome[stream], encoding='utf-8')
                files.append(path)
            detail, coverage_data = {}, None
            try:
                detail, coverage_data = summarize(root, check, config, plan.get('provenance', {}).get('test_inventory', {}).get('expected', {}).get(name))
                record.update({key: detail[key] for key in ('collected', 'executed', 'failed', 'skipped', 'assertions')})
                passed = (outcome['exit_code'] == 0 and not outcome['timed_out']
                          and record['executed'] >= check['min_tests'] and record['skipped'] == 0
                          and record['failed'] == 0
                          and all(record['assertions'].get(a) == 'passed' for a in check['required_assertions']))
                record['status'] = 'passed' if passed else 'failed'
                record['reason'] = 'STRUCTURED_LOCAL_REPORT' if passed else 'SUITE_OR_ASSERTION_FAILED'
            except (ValueError, OSError, KeyError, TypeError):
                record['reason'] = 'MISSING_OR_INVALID_STRUCTURED_REPORT'
            receipt = {'schema_version': '1.0', 'plan_id': plan['plan_id'],
                       'candidate_digest': plan['candidate_digest'], 'check_id': name,
                       'input_digest': selected['input_digest'], 'environment_id': record['environment_id'],
                       'process': {k: v for k, v in outcome.items() if k not in ('stdout', 'stderr')},
                       'report': detail, 'coverage': coverage_data,
                       'files': [{'path': f.relative_to(Path(root).resolve()).as_posix(), 'sha256': file_hash(f)}
                                 for f in files if f.is_file()]}
            receipt_path = parent / ('receipt-' + name + '.json')
            write(receipt_path, receipt)
            record['evidence'] = receipt['files'] + [{'path': receipt_path.relative_to(Path(root).resolve()).as_posix(),
                                                      'sha256': file_hash(receipt_path)}]
        except (ValueError, OSError) as exc:
            record['reason'] = str(exc) if isinstance(exc, ValueError) else 'LOCAL_PROCESS_IO_ERROR'
        records.append(record)
    result = {'schema_version': '1.0', 'plan_id': plan['plan_id'],
              'candidate_digest': plan['candidate_digest'], 'records': records}
    schemas.validate('results', result)
    return result


def gate(root, policy_path, settings_path, plan, result):
    source_policy, settings = load(policy_path, settings_path, root)
    policy = source_policy
    identity = plan.get('provenance', {}).get('execution_resolution')
    if identity:
        policy, settings, resolution = attempts.resolve(root, policy, settings, identity['change'], identity['attempt'], {x['check_id'] for x in plan['selected']})
        if resolution != identity: raise ValueError('EXECUTION_RESOLUTION_CHANGED')
    schemas.validate('plan', plan)
    schemas.validate('results', result)
    verdict = contract.evaluate(root, policy, plan, result)
    blockers = list(verdict['blockers'])
    try:
        unchanged = current(root, policy_path, settings_path, plan)
    except (ValueError, OSError):
        unchanged = False
        blockers.append('CANDIDATE_REVALIDATION_FAILED')
    if not unchanged:
        blockers.append('GIT_OR_CONFIGURATION_CHANGED')
    catalog = {x['id']: x for x in policy['checks']}
    for record in result['records']:
        name = record['check_id']
        try:
            check, config = catalog[name], settings['checks'][name]
            if check['kind'] != 'pytest' or check['environment'] != 'local' or check['effect'] != 'local_execution':
                raise ValueError('CAPABILITY_INACTIVE')
            if record['environment_id'] != environment(settings):
                raise ValueError('ENVIRONMENT_CHANGED')
            finish = datetime.fromisoformat(record['finished_at'].replace('Z', '+00:00'))
            age = (datetime.now(timezone.utc) - finish).total_seconds()
            if not 0 <= age <= settings['max_evidence_age_seconds']:
                raise ValueError('EVIDENCE_EXPIRED_OR_FUTURE')
            receipt_path = safe_path(root, config['junit_path']).parent / ('receipt-' + name + '.json')
            receipt = read(receipt_path)
            for key in ('plan_id', 'candidate_digest'):
                if receipt[key] != plan[key]:
                    raise ValueError('FOREIGN_RECEIPT')
            for key in ('check_id', 'input_digest', 'environment_id'):
                if receipt[key] != record[key]:
                    raise ValueError('RECEIPT_RECORD_MISMATCH')
            if receipt['process']['argv'] != check['argv'] or receipt['process']['timed_out']:
                raise ValueError('PROCESS_RECEIPT_INVALID')
            for key in ('started_at', 'finished_at', 'exit_code'):
                if receipt['process'][key] != record[key]:
                    raise ValueError('PROCESS_RECORD_MISMATCH')
            detail, cov = summarize(root, check, config, plan.get('provenance', {}).get('test_inventory', {}).get('expected', {}).get(name))
            if detail != receipt['report'] or cov != receipt['coverage']:
                raise ValueError('STRUCTURED_REPORT_CHANGED')
            for key in ('collected', 'executed', 'failed', 'skipped', 'assertions'):
                if detail[key] != record[key]:
                    raise ValueError('REPORT_RECORD_MISMATCH')
            expected = receipt['files'] + [{'path': receipt_path.relative_to(Path(root).resolve()).as_posix(),
                                            'sha256': file_hash(receipt_path)}]
            if expected != record['evidence']:
                raise ValueError('PRIMARY_EVIDENCE_MISMATCH')
        except (KeyError, ValueError, TypeError, OSError):
            blockers.append('INVALID_OR_UNAVAILABLE_LOCAL_RECEIPT: ' + name)
    verdict['blockers'] = sorted(set(blockers))
    verdict['status'] = 'blocked' if blockers else 'passed'
    return verdict

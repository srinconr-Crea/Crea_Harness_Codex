"""Controles locales del contrato de desarrollo MEDALLION."""
import json
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath

from .common import file_hash, read, safe_path
from . import git_adapter, schemas


BUSINESS_ROOT = 'notebooks_databricks/business_layer/'
JOB_ROOT = 'jobs_databricks/'
AREA = BUSINESS_ROOT + r'bi_[^/]+/'
SILVER_PATH = re.compile(AREA + r'silver_(?:raw|business)/')
GOLD_PATH = re.compile(AREA + r'gold/')
SHARED_PATH = re.compile(AREA + r'shared/')
DIMENSION_ROOT = BUSINESS_ROOT + 'conformed/conf_dim/'
ROLES = {
    'silver_raw': AREA + r'silver_raw/30_silver_raw_[^/]+_nb\.py',
    'silver_business': AREA + r'silver_business/30_silver_business_[^/]+_nb\.py',
    'silver_orchestrator': AREA + r'silver_raw/30_silver_[^/]+_orch\.py',
    'gold': AREA + r'gold/[^/]+\.(?:py|ipynb)',
    'gold_support': AREA + r'gold/(?:[^/]+/)*[^/]+\.(?:json|sql|toml|ya?ml)',
    'dimension': DIMENSION_ROOT + r'[^/]+\.(?:py|ipynb|json|sql|toml|ya?ml)',
    'shared_module': AREA + r'shared/(?:[^/]+/)*[^/]+\.py',
    'shared_config': AREA + r'shared/(?:[^/]+/)*[^/]+\.(?:json|sql|toml|ya?ml)',
    'job': JOB_ROOT + r'[^/]+\.json',
}
QUALITY_HEADINGS = (
    '## Identificación', '## Qué cambió', '## Evidencia local', '## Requisitos para Calidad',
    '## Escenarios de Calidad', '## Estado del traspaso',
)


def check_quality(text):
    lines = text.splitlines()
    if any(heading not in lines for heading in QUALITY_HEADINGS):
        raise ValueError('QUALITY_HANDOFF_SECTIONS_MISSING')
    start = lines.index('## Escenarios de Calidad')
    end = lines.index('## Estado del traspaso')
    entries = []
    for line in lines[start + 1:end]:
        if line.startswith('|') and line.endswith('|'):
            cells = [cell.strip() for cell in line.strip('|').split('|')]
            if cells[0] == 'ID' or set(cells[0]) <= {'-', ':'}:
                continue
            entries.append(cells)
    if any(not re.fullmatch(r'QA-[0-9]+', row[0]) or len(row) != 8
           or row[-1] != 'Pendiente de Calidad'
           or any(not cell or re.fullmatch(r'<[^>]+>', cell) for cell in row) for row in entries):
        raise ValueError('QUALITY_SCENARIOS_INCOMPLETE')
    if len({row[0] for row in entries}) != len(entries):
        raise ValueError('QUALITY_SCENARIOS_DUPLICATED')
    no_aplica = any(re.fullmatch(r'No aplica:\s+[^<\s].{4,}', line.strip(), re.I)
                    for line in lines[start + 1:end])
    if bool(entries) == no_aplica:
        raise ValueError('QUALITY_SCENARIOS_REQUIRED')
    return {row[0] for row in entries}


def notebook_targets(job):
    if not isinstance(job, dict):
        raise ValueError('MEDALLION_JOB_DOCUMENT_INVALID')
    settings = job.get('settings', job)
    if not isinstance(settings, dict):
        raise ValueError('MEDALLION_JOB_SETTINGS_INVALID')
    tasks = settings.get('tasks', [])
    if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
        raise ValueError('MEDALLION_JOB_TASKS_INVALID')
    targets = set()
    for task in [settings, *tasks]:
        if 'notebook_task' in task:
            notebook = task['notebook_task']
            path = notebook.get('notebook_path') if isinstance(notebook, dict) else None
            if not isinstance(path, str) or not path:
                raise ValueError('MEDALLION_JOB_NOTEBOOK_PATH_INVALID')
            targets.add(path)
    return targets


def matches_job_target(target, dependency):
    """Allow a pending prefix while checking the declared area and notebook."""
    if targets_path(target, dependency):
        return True
    parts = target.removesuffix('.py').removesuffix('.ipynb').split('/')
    expected = PurePosixPath(dependency)
    return (len(parts) >= 3 and parts[-3] in ('{{DOMAIN}}', expected.parent.parent.name)
            and parts[-2:] == [expected.parent.name, expected.stem])


def targets_path(target, path):
    target = target.removeprefix('./').removesuffix('.py').removesuffix('.ipynb')
    expected = path.removesuffix('.py').removesuffix('.ipynb')
    return target == expected or target.endswith('/' + expected)


PRODUCT_CHECK_SUFFIXES = {
    'medallion-notebook-static': frozenset(('.py', '.ipynb', '.yaml', '.yml', '.json', '.toml')),
    'medallion-job-json': frozenset(('.json',)),
    'medallion-sql-static': frozenset(('.py', '.ipynb', '.sql')),
}
PRODUCT_CHECKS = frozenset(PRODUCT_CHECK_SUFFIXES)
PRODUCT_SUFFIXES = frozenset(('.py', '.ipynb', '.sql', '.yaml', '.yml', '.json', '.toml'))


def product_scope(root, changes, rows=()):
    """Freeze product inputs and explain why each existing file was selected."""
    def notebook(name):
        return name.startswith(BUSINESS_ROOT) and PurePosixPath(name).suffix in PRODUCT_SUFFIXES

    def job(name):
        return name.startswith(JOB_ROOT) and name.endswith('.json')

    touched = {name for row in changes for name in (row['path'], row['old_path'])
               if name and (notebook(name) or job(name))}
    scope = {}

    def include(name, reason):
        source = safe_path(root, name)
        if name not in scope and source.is_file():
            scope[name] = {'reason': reason, 'sha256': file_hash(source)}

    for name in sorted(touched):
        include(name, 'cambio_hu')
    for row in rows:
        if row['method'] != 'check' or row['criterion_id'].lower() not in PRODUCT_CHECKS:
            continue
        for name in row['paths']:
            if notebook(name) or job(name):
                if name not in touched and not safe_path(root, name).is_file():
                    raise ValueError('MEDALLION_SCOPE_DEPENDENCY_MISSING: ' + name)
                include(name, 'matriz:' + row['criterion_id'])

    # Reverse lookup also checks references to renamed/deleted notebook paths.
    changed_notebooks = sorted(name for name in touched if notebook(name))
    if changed_notebooks:
        for file in sorted(safe_path(root, JOB_ROOT.rstrip('/')).rglob('*.json')):
            name = file.relative_to(root).as_posix()
            try:
                targets = notebook_targets(read(safe_path(root, name)))
            except (ValueError, OSError):
                continue  # An unrelated, malformed job is not a HU input.
            reference = next((path for path in changed_notebooks
                              if any(targets_path(target, path) for target in targets)), None)
            if reference:
                include(name, 'referencia:' + reference)
    # Resolve explicit job-to-notebook references without guessing workspace paths.
    for name in sorted(scope):
        if not job(name):
            continue
        try:
            targets = notebook_targets(read(safe_path(root, name)))
        except (ValueError, OSError):
            continue  # The selected job check reports malformed JSON/settings.
        for target in sorted(targets):
            if BUSINESS_ROOT not in target:
                continue
            relative = BUSINESS_ROOT + target.split(BUSINESS_ROOT, 1)[1]
            for candidate in (relative, relative + '.py', relative + '.ipynb'):
                if notebook(candidate):
                    include(candidate, 'referencia:' + name)
    return dict(sorted(scope.items()))


def architecture_paths(paths, *, expanded=True):
    return {path for path in paths if SILVER_PATH.match(path) or path.startswith(JOB_ROOT)
            or (expanded and (GOLD_PATH.match(path) or SHARED_PATH.match(path) or path.startswith(DIMENSION_ROOT)))}


def validation_matrix_enabled(root, project, base):
    flag = 'medallion_local_validation_matrix'
    if not project['validation'].get(flag) or not base:
        return project['validation'].get(flag, False)
    try:
        sha = git_adapter.git(root, 'rev-parse', '--verify', '--end-of-options', f'{base}^{{commit}}').decode().strip()
        previous = git_adapter.git(root, 'show', f'{sha}:docs/proyecto.json', '--')
        return json.loads(previous.decode('utf-8-sig')).get('validation', {}).get(flag, False)
    except ValueError:
        # A base without tracked setup does not qualify for historical compatibility.
        return True


def closure_controls_enabled(root, project, base):
    flag = 'medallion_closure_controls'
    if not project['validation'].get(flag) or not base:
        return project['validation'].get(flag, False)
    sha = git_adapter.git(root, 'rev-parse', '--verify', '--end-of-options', f'{base}^{{commit}}').decode().strip()
    try:
        prior = git_adapter.git(root, 'show', f'{sha}:docs/proyecto.json', '--')
    except ValueError:
        return True
    return json.loads(prior.decode('utf-8-sig')).get('validation', {}).get(flag, False)


def closure_requirements(paths):
    """Map existing source documents to the criteria required by the planned artifacts."""
    requirements = {
        ('docs/plantillas/validaciones-locales.schema.json', 'controls'),
        ('docs/plantillas/tareas-openspec.md', 'Planificación — Planner'),
        ('docs/plantillas/tareas-openspec.md', 'Revisión — Reviewer'),
        ('docs/plantillas/handoff.schema.json', 'scope'),
        ('docs/plantillas/entrega-calidad.md', 'Escenarios de Calidad'),
        ('docs/plantillas/pr.md', 'Descripcion para copiar'),
        ('docs/pruebas/README.md', 'Método en el README generado'),
    }
    if any(path.endswith(('.py', '.ipynb', '.sql')) and path.startswith(BUSINESS_ROOT)
           and not SHARED_PATH.match(path) for path in paths):
        guide = 'docs/buenas-practicas/databricks.md'
        requirements.update((guide, section) for section in (
            'titula las celdas de código',
            'Antes de cada celda de código',
            'Describe junto al código las reglas de negocio',
        ))
    if any(SHARED_PATH.match(path) and path.endswith('.py') for path in paths):
        requirements.update({
            ('docs/buenas-practicas/python.md', 'Módulos compartidos'),
            ('docs/buenas-practicas/python.md', 'Usa docstrings'),
            ('docs/buenas-practicas/python.md', 'comentarios junto al código para decisiones'),
            ('docs/contexto-proyecto.md', 'Modularización del código'),
        })
    if any(p.startswith(JOB_ROOT) for p in paths):
        requirements.add(('docs/buenas-practicas/orquestadores-medallion.md', 'Jobs de producto'))
    return requirements

def check_rule_coverage(rows, rules, sources):
    selected = {rule for row in rows for rule in row.get('rule_ids', [])}
    unknown = selected - rules
    if unknown:
        raise ValueError('MEDALLION_RULE_UNKNOWN: ' + ', '.join(sorted(unknown)))
    missing = rules - selected
    if missing:
        raise ValueError('MEDALLION_RULE_NOT_PLANNED: ' + ', '.join(sorted(missing)))
    planned_sources = {(source['path'], source['section']) for row in rows for source in row.get('sources', [])}
    if sources - planned_sources:
        missing_sections = ', '.join(f'{path}#{section}' for path, section in sorted(sources - planned_sources))
        raise ValueError('MEDALLION_TEMPLATE_OR_GUIDE_NOT_PLANNED: ' + missing_sections)


CONTEXT_DOCUMENTS = {'docs/contexto-proyecto.md', 'docs/proyecto.json'}


def check_context_decisions(root, rows, approved, observed, *, final):
    by_path = {row['path']: row for row in rows}
    if len(by_path) != len(rows) or CONTEXT_DOCUMENTS - by_path.keys():
        raise ValueError('MEDALLION_CONTEXT_DECISIONS_REQUIRED')
    structural = any(row['status'] in ('A', 'D', 'R') and any(
        path.startswith(JOB_ROOT) or re.fullmatch(ROLES['silver_orchestrator'], path)
        for path in (row['path'], row.get('old_path')) if path
    ) for row in observed)
    if structural and by_path['docs/contexto-proyecto.md']['decision'] != 'update':
        raise ValueError('MEDALLION_CONTEXT_STRUCTURAL_CHANGE: docs/contexto-proyecto.md')
    changed = {path for row in observed for path in (row['path'], row.get('old_path')) if path}
    for path, row in by_path.items():
        safe_path(root, path)
        if row['decision'] == 'update':
            if path not in approved:
                raise ValueError('MEDALLION_CONTEXT_OUTSIDE_APPROVED_SCOPE: ' + path)
            if final and path not in changed:
                raise ValueError('MEDALLION_CONTEXT_UPDATE_MISSING: ' + path)
        elif path in changed:
            raise ValueError('MEDALLION_CONTEXT_CHANGE_NOT_RECONCILED: ' + path)
    return by_path


def check_pr_body(body, *, kind):
    headings = ('Cambio', 'Validación local', 'Diagnósticos', 'Calidad')
    if any(not re.search(rf'^## {heading}\s*$', body, re.M) for heading in headings):
        raise ValueError('MEDALLION_PR_SECTIONS_REQUIRED: ' + kind)
    artifact = 'README.md' if kind == 'setup' else 'entrega-calidad.md'
    if not re.search(r'\[[^\]\n]+\]\(https?://[^)\s]*' + re.escape(artifact) + r'[^)\s]*\)', body, re.I):
        raise ValueError('MEDALLION_PR_LINK_REQUIRED: ' + artifact)
    if not re.search(r'\bHU\s+#?[A-Za-z0-9][A-Za-z0-9_-]*\b', body, re.I) or not re.search(
            r'(?:archive/|changes%2[fF]archive%2[fF])', body, re.I
    ):
        raise ValueError('MEDALLION_PR_HU_AND_OPENSPEC_REQUIRED: ' + kind)
    for heading in headings:
        section = re.search(rf'^## {heading}[ \t]*\n(.*?)(?=^## |\Z)', body, re.M | re.S)
        if not section or not section[1].strip():
            raise ValueError('MEDALLION_PR_SECTION_EMPTY: ' + heading)


def check_review_conclusions(root, rows, conclusions, moves=()):
    from .common import resolve_reference

    expected = {}
    for row in rows:
        for rule in row.get('rule_ids', []):
            expected.setdefault(rule, []).append(row)
        for source in row.get('sources', []):
            key = f"{row['criterion_id']}:{source['path']}#{source['section']}"
            expected[key] = [row]
    if set(expected) != set(conclusions):
        missing = set(expected) - set(conclusions)
        raise ValueError('MEDALLION_RULE_REVIEW_MISSING_OR_EXTRA: ' + ', '.join(sorted(missing)))
    for key, related in expected.items():
        result = conclusions[key]
        rows_by_id = {row['criterion_id']: row for row in related}
        if set(result['criteria']) != set(rows_by_id):
            raise ValueError('MEDALLION_RULE_REVIEW_CRITERIA_MISMATCH: ' + key)
        status = result['status']
        if (status == 'failed'
                or (status == 'not_applicable') != all(row['method'] == 'not_applicable' for row in related)
                or (status == 'pending_quality' and (not result.get('quality_id')
                    or result['quality_id'] not in {row.get('quality_id') for row in related}))):
            raise ValueError('MEDALLION_RULE_REVIEW_NOT_FAVORABLE: ' + key)
        for ref in result['references']:
            if not ref.get('sha256'):
                raise ValueError('MEDALLION_RULE_REVIEW_HASH_REQUIRED: ' + key)
            resolve_reference(root, ref, moves)

def read_validation_matrix(root, ref, change, approved_paths, *, closure=False):
    from .common import KIT, resolve_reference

    expected = f'docs/hu/{change}/validaciones-locales.json'
    if not ref or ref.get('path') != expected or not ref.get('sha256') or expected not in approved_paths:
        raise ValueError('MEDALLION_VALIDATION_REFERENCE_REQUIRED')
    matrix = read(resolve_reference(root, ref))
    schema = read(KIT / 'docs/plantillas/validaciones-locales.schema.json')
    rows = schemas.validate_schema(schema, matrix)['controls']
    if closure and matrix['schema_version'] != '1.1':
        raise ValueError('MEDALLION_CLOSURE_MATRIX_VERSION_REQUIRED')
    if closure:
        for row in rows:
            if not row.get('rule_ids') and not row.get('sources'):
                raise ValueError('MEDALLION_CRITERION_SOURCE_REQUIRED: ' + row['criterion_id'])
            for source in row.get('sources', []):
                path = safe_path(root, source['path'])
                text = path.read_text(encoding='utf-8-sig')
                if ' '.join(source['section'].casefold().split()) not in ' '.join(text.casefold().split()):
                    raise ValueError('MEDALLION_GUIDE_SECTION_NOT_FOUND: ' + source['path'])
    required = set(schema['$defs']['row']['properties']['control']['enum'])
    if required != {row['control'] for row in rows}:
        raise ValueError('MEDALLION_VALIDATION_CONTROLS_INCOMPLETE')
    if len({row['criterion_id'] for row in rows}) != len(rows):
        raise ValueError('MEDALLION_VALIDATION_CRITERION_DUPLICATE')
    for row in rows:
        for path in row['paths']:
            safe_path(root, path)
    return rows


def check_validation_plan(rows, plan, policy):
    required = {row['criterion_id'] for row in rows if row['method'] == 'check'}
    selected = {check['check_id'] for check in plan['selected']}
    covered = {criterion for check in policy['checks'] if check['id'] in selected for criterion in check['criteria']}
    declared = set(plan['required_criteria'])
    missing = required - (covered & declared)
    if missing:
        raise ValueError('MEDALLION_VALIDATION_CHECK_MISSING: ' + ', '.join(sorted(missing)))


def check_orchestrator_source(file, item):
    """Contrast direct references and leave computed paths to the code review."""
    source = file.read_text(encoding='utf-8-sig')
    refs = []
    for line in source.splitlines():
        line = line.strip()
        magic = re.match(r'(?:# MAGIC\s+)?%run\s+([^\s]+)', line)
        if magic:
            refs.append(magic[1].strip('"\''))
        elif not line.startswith('#'):
            refs.extend(re.findall(r"""["']([^"']+?_nb(?:\.py)?)["']""", line))
    names = [PurePosixPath(ref).stem for ref in refs]
    expected = [PurePosixPath(ref).stem for ref in item['depends_on']]
    known = [name for name in dict.fromkeys(names) if name in expected]
    if known == expected:
        return
    dynamic = item.get('dynamic_reference_review')
    if (not isinstance(dynamic, str) or not dynamic.strip()
            or not re.search(r'^\s*[^#\s][^\n]*\(', source, re.M)
            or known != [name for name in expected if name in known]):
        raise ValueError('MEDALLION_ARCHITECTURE_SILVER_SOURCE: ' + item['path'])


def check_shared_sources(root, paths):
    """Comprobar imports directos y llamadas auxiliares sin ejecutar código."""
    import ast
    graph = {}
    modules = {PurePosixPath(p).stem for p in paths if SHARED_PATH.match(p) and p.endswith('.py')}
    for path in paths:
        if not path.endswith('.py'):
            continue
        test = 'tests' in PurePosixPath(path).parts or PurePosixPath(path).name.startswith('test_')
        if not test and not SHARED_PATH.match(path):
            continue
        source = safe_path(root, path)
        if not source.is_file():
            continue
        try:
            tree = ast.parse(source.read_text(encoding='utf-8-sig'))
        except SyntaxError as exc:
            raise ValueError('MEDALLION_INVALID_SOURCE: ' + path) from exc
        if not test:
            functions = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            for call in ast.walk(tree):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                        and call.func.id in functions and not call.func.id.startswith('_')):
                    raise ValueError('MEDALLION_SHARED_PRIVATE_HELPER: ' + path)
        edges = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            names = ([node.module or ''] if isinstance(node, ast.ImportFrom)
                     else [alias.name for alias in node.names])
            if isinstance(node, ast.ImportFrom) and (node.level or 'shared' in names[0].split('.')):
                names.extend(alias.name for alias in node.names)
            for name in names:
                parts = name.split('.')
                if test and ('shared' in parts or parts[-1] in modules):
                    raise ValueError('MEDALLION_TEST_SHARED_DEPENDENCY: ' + path)
                if not test and parts[-1] in modules:
                    edges.add(parts[-1])
        if not test:
            graph[PurePosixPath(path).stem] = edges
    for origin, deps in graph.items():
        if origin in deps or any(graph.get(dep) for dep in deps):
            raise ValueError('MEDALLION_SHARED_CASCADE_OR_CYCLE: ' + origin)


def check_architecture(root, inventory, approved_paths, *, implemented, expanded=True):
    artifacts = inventory.get('artifacts') if isinstance(inventory, dict) else None
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError('MEDALLION_ARCHITECTURE_ARTIFACTS_REQUIRED')
    by_path = {}
    for item in artifacts:
        if not isinstance(item, dict):
            raise ValueError('MEDALLION_ARCHITECTURE_ARTIFACT_INVALID')
        path, role, deps = item.get('path'), item.get('role'), item.get('depends_on')
        if (not isinstance(path, str) or not isinstance(role, str) or role not in ROLES
                or not re.fullmatch(ROLES[role], path)):
            raise ValueError('MEDALLION_ARCHITECTURE_ROLE_PATH')
        safe_path(root, path)
        if (path in by_path or not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps)
                or len(set(deps)) != len(deps) or path in deps
                or not isinstance(item.get('remove', False), bool)):
            raise ValueError('MEDALLION_ARCHITECTURE_ARTIFACT_INVALID')
        by_path[path] = item

    required = architecture_paths(approved_paths, expanded=expanded)
    active = {path: item for path, item in by_path.items() if not item.get('remove')}
    if not required.issubset(by_path) or any(path not in required for path in by_path.keys() - active.keys()):
        raise ValueError('MEDALLION_ARCHITECTURE_SCOPE')
    if any(dep not in active for item in active.values() for dep in item['depends_on']):
        raise ValueError('MEDALLION_ARCHITECTURE_DEPENDENCY_MISSING')
    for path, item in active.items():
        if item['role'] == 'shared_module':
            for dep in item['depends_on']:
                if active[dep]['role'] == 'shared_module' and any(
                        active[n]['role'] == 'shared_module' for n in active[dep]['depends_on']):
                    raise ValueError('MEDALLION_SHARED_CASCADE: ' + path)
    if any(item['role'] == 'silver_raw' and any(active[dep]['role'] == 'silver_business'
           for dep in item['depends_on']) for item in active.values()):
        raise ValueError('MEDALLION_ARCHITECTURE_SILVER_RAW_DEPENDENCY')
    try:
        TopologicalSorter({path: item['depends_on'] for path, item in active.items()}).prepare()
    except CycleError as exc:
        raise ValueError('MEDALLION_ARCHITECTURE_DEPENDENCY_CYCLE') from exc

    silver_areas = {path.split('/')[2] for path in by_path if SILVER_PATH.match(path)}
    for area in silver_areas:
        area_paths = {path: item for path, item in active.items() if path.startswith(f'{BUSINESS_ROOT}{area}/')}
        if not any(SILVER_PATH.match(path) for path in area_paths):
            continue
        orchestrators = [path for path, item in area_paths.items() if item['role'] == 'silver_orchestrator']
        if len(orchestrators) != 1:
            raise ValueError('MEDALLION_ARCHITECTURE_SILVER_CHAIN')
        orchestrator = orchestrators[0]
        phases_paths = [path for path in active[orchestrator]['depends_on']
                        if active[path]['role'] not in ('shared_module', 'shared_config')]
        phases = [area_paths.get(path, {}).get('role') for path in phases_paths]
        if (not phases or 'silver_raw' not in phases or 'silver_business' not in phases
                or any(role not in ('silver_raw', 'silver_business') for role in phases)
                or 'silver_raw' in phases[phases.index('silver_business'):]
                or set(phases_paths) != {
                    path for path, item in area_paths.items() if item['role'] in ('silver_raw', 'silver_business')
                }
                or not any(item['role'] == 'job' and orchestrator in item['depends_on'] for item in active.values())):
            raise ValueError('MEDALLION_ARCHITECTURE_SILVER_CHAIN')

    if implemented:
        config = Path(root) / 'docs/proyecto.json'
        strict = config.is_file() and read(config).get('validation', {}).get('medallion_split_delivery')
        if strict:
            check_shared_sources(root, set(approved_paths) | set(active))
        for path, item in by_path.items():
            file = safe_path(root, path)
            if file.is_file() == item.get('remove', False):
                raise ValueError('MEDALLION_ARCHITECTURE_ARTIFACT_STATE: ' + path)
            if item['role'] == 'silver_orchestrator' and path in active:
                phases = [dep for dep in item['depends_on'] if active[dep]['role'] in ('silver_raw', 'silver_business')]
                check_orchestrator_source(file, {**item, 'depends_on': phases})
            if item['role'] == 'job' and path in active:
                job = read(file)
                if strict and path in required:
                    from job_medallion import check
                    check(job)
                targets = notebook_targets(job)
                pending = {t for t in targets if t.endswith('_NOTEBOOK}}')}
                if strict:
                    targets -= pending
                expected = set(item['depends_on'])
                if (any(active[dep]['role'] not in ('silver_orchestrator', 'gold') for dep in expected)
                        or (expanded and any(active[dep]['role'] == 'gold' and not PurePosixPath(dep).stem.endswith('_orch')
                                             for dep in expected))
                        or any(not any(matches_job_target(t, dep) for t in targets)
                               and not (strict and any('/' + PurePosixPath(dep).parent.name + '/' in t
                                                       for t in pending)) for dep in expected)
                        or any('/silver_raw/' in t or '/silver_business/' in t or (expanded and '/gold/' in t)
                               for t in targets if not any(matches_job_target(t, dep) for dep in expected))):
                    raise ValueError('MEDALLION_ARCHITECTURE_JOB_TARGET: ' + path)

def check_context_reviews(root, decisions, reviews, moves=()):
    from .common import resolve_reference
    if set(decisions) != set(reviews):
        raise ValueError('MEDALLION_CONTEXT_REVIEW_REQUIRED')
    for path, decision in decisions.items():
        review = reviews[path]
        resolve_reference(root, review['reference'], moves)
        if decision['decision'] == 'update':
            document = review.get('document')
            if not document or document['path'] != path:
                raise ValueError('MEDALLION_CONTEXT_DOCUMENT_REFERENCE_REQUIRED: ' + path)
            resolve_reference(root, document, moves)


def check_setup_pr(project, product, setup, manifest, change):
    from urllib.parse import parse_qs, unquote, urlsplit

    check_pr_body(product['body'], kind='product')
    check_pr_body(setup['body'], kind='setup')
    if (setup['source_branch'] != product['source_branch'] + '-setup'
            or setup['target_branch'] != project['delivery']['setup_branch']):
        raise ValueError('MEDALLION_SETUP_PR_BRANCHES_MISMATCH')
    remote = urlsplit(project['project']['repository']['url'])
    destinations = ((product['body'], f'docs/hu/{change}/entrega-calidad.md'),
                    (setup['body'], manifest['path'] + '/README.md'))
    for body, target in destinations:
        links = [urlsplit(link) for link in re.findall(r'\]\((https?://[^)\s]+)\)', body)]
        if not any(link.netloc.casefold() == remote.netloc.casefold()
                   and unquote(link.path).rstrip('/').casefold() == unquote(remote.path).rstrip('/').casefold()
                   and parse_qs(link.query).get('path') == ['/' + target]
                   and parse_qs(link.query).get('version') == ['GB' + setup['source_branch']]
                   for link in links):
            raise ValueError('MEDALLION_PR_EXPECTED_ARTIFACT_LINK: ' + target)

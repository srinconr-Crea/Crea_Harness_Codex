"""Diagnósticos locales separados de los resultados y del gate técnico."""
import fnmatch
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import time
from xml.etree import ElementTree

from . import execution
from .common import KIT, safe_path


SAST_RULES = 'docs/pruebas/sast-reglas.yml'
SEMGREP_ENTRY = 'from semgrep.console_scripts.entrypoint import main; main()'
MAX_MUTANTS = 3
MUTATION_BUDGET = 120
CASE_TIMEOUT = 30


def sast_targets(changes, approved):
    targets, omitted = set(), {}
    for row in changes:
        path, status = row['path'], row['status']
        if not path.endswith('.py'):
            continue
        if path in approved and status in ('A', 'M', 'R', 'T'):
            targets.add(path)
        else:
            omitted[path] = 'NOT_APPROVED' if path not in approved else 'NOT_SCANNABLE_CHANGE'
    return sorted(targets), [{'path': path, 'reason': omitted[path]} for path in sorted(omitted.keys() - targets)]


def scan_findings(report, targets):
    if not isinstance(report, dict) or report.get('errors') or not isinstance(report.get('results'), list):
        raise ValueError('SAST_TOOL_OUTPUT_ERROR')
    findings = []
    for item in report['results']:
        path = item['path'].replace('\\', '/')
        if path not in targets:
            raise ValueError('SAST_TARGET_OUTSIDE_SCOPE')
        findings.append({'path': path, 'rule_id': item['check_id'],
                         'line': item['start']['line'], 'severity': item['extra']['severity']})
    return findings


def scanner_installed(root, python):
    probe = execution.run_process(root, ['python', '-I', '-B', '-c',
        "from importlib.util import find_spec; raise SystemExit(0 if find_spec('semgrep') else 1)"], python, 10)
    return probe['exit_code'] == 0 and not probe['timed_out']


def run_sast(root, python, targets, omitted):
    if not targets:
        return {'status': 'not_applicable', 'targets': [], 'omitted': omitted}
    if not scanner_installed(root, python):
        return {'status': 'not_run', 'reason': 'SEMGREP_NOT_INSTALLED', 'targets': [], 'omitted': omitted}
    for target in targets:
        safe_path(root, target)
    with TemporaryDirectory(prefix='medallion-sast-') as directory:
        settings = Path(directory) / 'settings.yml'
        output = Path(directory) / 'result.json'
        result = execution.run_process(root, ['python', '-I', '-B', '-c', SEMGREP_ENTRY,
            'scan', '--config', SAST_RULES, '--json', '--output', str(output), '--metrics=off',
            '--disable-version-check', '--no-git-ignore', '--oss-only', '--jobs=1', '--', *targets],
            python, 90, scanner_settings=settings)
        if result['timed_out']:
            return {'status': 'error', 'reason': 'SAST_TIMEOUT', 'targets': [], 'omitted': omitted}
        if result['exit_code'] != 0:
            return {'status': 'error', 'reason': 'SAST_TOOL_FAILED', 'targets': [], 'omitted': omitted}
        try:
            report = json.loads(output.read_text(encoding='utf-8-sig'))
            findings = scan_findings(report, targets)
            scanned = {name.replace('\\', '/') for name in report['paths']['scanned']}
            if not scanned <= set(targets):
                raise ValueError('SAST_TARGET_OUTSIDE_SCOPE')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {'status': 'error', 'reason': 'SAST_TOOL_OUTPUT_ERROR', 'targets': [], 'omitted': omitted}
    skipped = [{'path': path, 'reason': 'NOT_SCANNED_BY_TOOL'} for path in sorted(set(targets) - scanned)]
    status = 'findings' if findings else 'partial' if skipped else 'clean'
    return {'status': status, 'targets': sorted(scanned), 'omitted': omitted + skipped, 'findings': findings}


def validate_mutation(spec, checks, changed_approved):
    files, mutants = spec['files'], spec['mutants']
    if not isinstance(files, list) or not files or not isinstance(mutants, list) or not 1 <= len(mutants) <= MAX_MUTANTS:
        raise ValueError('MUTATION_SELECTION_INVALID')
    if any(not isinstance(path, str) or Path(path).suffix not in ('.py', '.json', '.csv', '.yaml', '.yml')
           or any(part.startswith('.') for part in path.split('/')) for path in files):
        raise ValueError('MUTATION_SCOPE_INVALID_FILE')
    if len(set(files)) != len(files):
        raise ValueError('MUTATION_SELECTION_INVALID')
    matched = []
    required = {'id', 'path', 'criterion', 'before', 'after', 'nodeid', 'expected_failure'}
    for item in mutants:
        if (not required <= set(item) <= required | {'public_change'}
                or any(not isinstance(value, str) or not value.strip() or '\n' in value or '\r' in value
                       for value in item.values())
                or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', item['id'])
                or item['before'] == item['after']):
            raise ValueError('MUTATION_SELECTION_INVALID')
        path, nodeid = item['path'], item['nodeid']
        test_path, separator, _ = nodeid.partition('::')
        if (path not in changed_approved or not path.endswith('.py') or path.startswith('tests/') or path not in files
                or not separator or test_path not in files or not test_path.startswith('tests/hu/')):
            raise ValueError('MUTATION_SCOPE_NOT_APPROVED')
        candidates = [check for check in checks if item['criterion'] in check['criteria']
                      and nodeid in check['argv'] and all(any(fnmatch.fnmatchcase(file, pattern)
                          for pattern in check['inputs']) for file in (path, test_path))]
        if not candidates:
            raise ValueError('MUTATION_SCOPE_TEST_NOT_SELECTED')
        matched.extend(candidates)
    if len({item['id'] for item in mutants}) != len(mutants):
        raise ValueError('MUTATION_SELECTION_INVALID')
    if any(not any(fnmatch.fnmatchcase(path, pattern) for check in matched for pattern in check['inputs'])
           for path in files):
        raise ValueError('MUTATION_SCOPE_UNDECLARED_DEPENDENCY')


def mutation_pytest(directory, python, nodeids, timeout):
    junit = directory / 'diagnostic-junit.xml'
    outcome = execution.run_process(directory, ['python', '-I', '-B', str(KIT / 'scripts/crea/run_pytest.py'),
        '--medallion-unit-local', '-q', '-p', 'no:cacheprovider', f'--junitxml={junit}',
        '--crea-inventory=diagnostic-inventory.json', *nodeids], python, timeout)
    if outcome['timed_out']:
        return 'timeout', []
    try:
        cases = ElementTree.parse(junit).getroot().findall('.//testcase')
    except (OSError, ElementTree.ParseError):
        return 'invalid', []
    failures = [failure for case in cases for failure in case.findall('failure')]
    if not cases or any(case.find('error') is not None or case.find('skipped') is not None for case in cases):
        return 'invalid', []
    if not failures and outcome['exit_code'] == 0:
        return 'passed', []
    if outcome['exit_code'] == 1 and failures:
        return 'failed', [failure.get('message', '') for failure in failures]
    return 'invalid', []


def run_mutations(root, python, files, mutants):
    deadline = time.monotonic() + MUTATION_BUDGET
    locations = {}

    def compare(nodeids, mutant=None):
        remaining = int(deadline - time.monotonic())
        if remaining < 1:
            return 'not_run'
        with TemporaryDirectory(prefix='medallion-mutation-') as name:
            directory = Path(name)
            for file in files:
                source = safe_path(root, file)
                target = safe_path(directory, file)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            if mutant:
                source = safe_path(directory, mutant['path'])
                original = source.read_text(encoding='utf-8-sig')
                if original.count(mutant['before']) != 1:
                    return 'invalid'
                modified = original.replace(mutant['before'], mutant['after'], 1)
                try:
                    compile(modified, mutant['path'], 'exec')
                except (SyntaxError, ValueError):
                    return 'invalid'
                locations[mutant['id']] = original.count('\n', 0, original.index(mutant['before'])) + 1
                source.write_text(modified, encoding='utf-8')
            status, failures = mutation_pytest(directory, python, nodeids, min(remaining, CASE_TIMEOUT))
            if not mutant:
                return status
            if status == 'passed':
                return 'survived'
            if status == 'failed':
                return 'killed' if all(mutant['expected_failure'] in failure for failure in failures) else 'invalid'
            return status

    results = [{key: item[key] for key in ('id', 'criterion', 'path', 'nodeid',
                                         'expected_failure', 'public_change') if key in item}
               for item in mutants]
    baseline = compare(sorted({item['nodeid'] for item in mutants}))
    if baseline != 'passed':
        return {'status': 'not_run', 'reason': 'BASELINE_FAILED', 'baseline': baseline,
                'mutants': [{**result, 'status': 'not_run'} for result in results]}
    for item, result in zip(mutants, results, strict=True):
        result['status'] = compare([item['nodeid']], item)
        if item['id'] in locations:
            result['line'] = locations[item['id']]
    return {'status': 'completed', 'baseline': baseline, 'mutants': results}

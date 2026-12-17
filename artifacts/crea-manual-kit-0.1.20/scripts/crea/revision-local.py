"""Ejecuta diagnósticos consultivos contra un candidato con gate local vigente."""
import argparse
import json
from pathlib import Path
import re

from testing import advisory, workflow
from testing.common import digest, read, safe_path


def run(root, technique, plan_name, results_name):
    project = read(safe_path(root, 'docs/proyecto.json'))
    validation = project['validation']
    if not validation.get('local_tests_with_quality_handoff'):
        raise ValueError('MEDALLION_LOCAL_POLICY_REQUIRED')
    config = validation['testing']
    policy_path = safe_path(root, config['policy_path'])
    execution_path = safe_path(root, config['execution_path'])
    capability = read(safe_path(root, config['capabilities_path']))['adapters'][technique]
    if not capability['enabled']:
        return {'status': 'not_run', 'reason': 'ADVISORY_CAPABILITY_DISABLED'}
    plan = read(safe_path(root, plan_name))
    provenance = plan['provenance']
    identity = provenance['execution_resolution']
    change, attempt = identity['change'], identity['attempt']
    if any(not re.fullmatch(r'[A-Za-z0-9_-]+', name) for name in (change, attempt)):
        raise ValueError('ADVISORY_ATTEMPT_INVALID')
    evidence_dir = f'docs/hu/{change}/pruebas/attempt-{attempt}'
    if (plan_name, results_name) != (evidence_dir + '/plan.json', evidence_dir + '/resultados.json'):
        raise ValueError('ADVISORY_ATTEMPT_PATH_MISMATCH')
    receipt = read(safe_path(root, results_name))
    if workflow.gate(root, policy_path, execution_path, plan, receipt)['status'] != 'passed':
        return {'status': 'not_run', 'reason': 'CURRENT_LOCAL_GATE_REQUIRED'}
    projection = provenance.get('projection')
    if not projection or projection['change'] != change:
        return {'status': 'not_run', 'reason': 'APPROVED_SCOPE_UNAVAILABLE'}

    location = f'.crea/diagnosticos/{change}/attempt-{attempt}/{technique}.json'
    report_path = safe_path(root, location)
    if report_path.exists():
        previous = read(report_path)
        if (previous['plan_id'], previous['candidate_digest']) != (plan['plan_id'], plan['candidate_digest']):
            raise ValueError('ADVISORY_REPORT_EXISTS_FOR_OTHER_CANDIDATE')
        stored_digest = previous.pop('report_digest', None)
        if ((previous.get('mode'), previous.get('technique')) != ('informative', technique)
                or digest(previous) != stored_digest):
            raise ValueError('ADVISORY_REPORT_INTEGRITY_ERROR')
        return {**previous, 'report_digest': stored_digest, 'report_path': location}
    approved = set(projection['context']['approved_paths'])
    targets, omitted = advisory.sast_targets(plan['changes'], approved)
    policy, settings = workflow.resolved_settings(root, policy_path, execution_path, plan)
    python = settings['python_executable']
    try:
        if technique == 'sast':
            payload = advisory.run_sast(root, python, targets, omitted)
        else:
            name = f'docs/hu/{change}/mutacion-local.json'
            if name not in approved:
                payload = {'status': 'not_applicable', 'reason': 'MUTATION_CASES_NOT_PLANNED'}
            else:
                spec = read(safe_path(root, name))
                selected = {row['check_id'] for row in plan['selected']}
                unit_checks = [check for check in policy['checks'] if check['id'] in selected
                               and check['id'].startswith('medallion-unit-')]
                advisory.validate_mutation(spec, unit_checks, set(targets))
                payload = advisory.run_mutations(root, python, spec['files'], spec['mutants'])
    except (ValueError, OSError, TypeError, KeyError) as exc:
        code = str(exc)
        reason = code if re.fullmatch(r'[A-Z][A-Z0-9_]+', code) else 'ADVISORY_EXECUTION_ERROR'
        payload = {'status': 'error', 'reason': reason}
    # Diagnostic outputs must leave the tested candidate intact, including its scope and input hashes.
    if not workflow.current(root, policy_path, execution_path, plan):
        return {'status': 'error', 'reason': 'CANDIDATE_CHANGED_DURING_ADVISORY'}
    report = {'schema_version': '1.0', 'mode': 'informative', 'technique': technique,
              'plan_id': plan['plan_id'], 'candidate_digest': plan['candidate_digest'], **payload}
    report['report_digest'] = digest(report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    return {**report, 'report_path': location}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('technique', choices=('sast', 'mutation'))
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--results', required=True)
    args = parser.parse_args()
    try:
        report = run(args.repo.resolve(), args.technique, args.plan, args.results)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        code = str(exc)
        report = {'status': 'error', 'reason': code if re.fullmatch(r'[A-Z][A-Z0-9_]+', code)
                  else 'ADVISORY_INPUT_ERROR'}
    print(json.dumps({'mode': 'informative', 'technique': args.technique, **report}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

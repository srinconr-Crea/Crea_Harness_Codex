"""Inspeccionar y publicar entregas con autorización y destino verificados."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import re
from subprocess import SubprocessError

from team_common import (CONTRACTS, digest, file_hash, git, git_result, hu_export, identity, process,
                         read, safe_path, utc, validate_data)
# Mantener los nombres importables de entrega para consumidores existentes.
from git_alcance import check_scope, delta, ranges
from git_destino import (branch, push_target, repository_key, resolve, validate_feature,
                        verified_remote, verify_push_target)
from testing.git_adapter import tree
from testing.common import KIT
from testing.evidence_summary import azure_file_link


def push(root, project, handoff_name):
    from transiciones import check, validate_handoff

    handoff_path = safe_path(root, handoff_name)
    approved_hash = file_hash(handoff_path)
    handoff = validate_handoff(root, handoff_name)
    report = check(root, handoff_name, 'to_publish', operation='push')
    if report['check_status'] != 'completed' or report['exit_code'] or report['existing_constraints']:
        return {'status': 'blocked', 'transition': report}
    if file_hash(handoff_path) != approved_hash:
        raise ValueError('DELIVERY_HANDOFF_CHANGED')

    from publication import effective_delivery
    # The transition already rejects missing publication for split projects.
    # Legacy validated receipts retain the current-branch push contract.
    split = 'publication' in handoff['evidence']['delivery'] and project['validation'].get('medallion_split_delivery', False)
    delivery = effective_delivery(handoff) if split else handoff['evidence']['delivery']
    feature = validate_feature(project, delivery['source_branch'])
    head = git(root, 'rev-parse', '--verify', (delivery['head_sha'] if split else 'HEAD') + '^{commit}')
    if (head != delivery['head_sha'] or
            (not split and git(root, 'branch', '--show-current') != feature)):
        raise ValueError('CANDIDATE_CHANGED_BEFORE_PUSH')
    target = verify_push_target(root, project, delivery.get('push_url'))
    remote = target['remote']
    if split:
        if delivery['publication']['stage'] == 'setup':
            product = handoff['evidence']['delivery']
            observed, state = remote_sha(root, remote, product['source_branch'])
            if state != 'verified' or observed != product['head_sha']:
                raise ValueError('PRODUCT_SHA_CHANGED')
        destination, state = remote_sha(root, remote, delivery['target_branch'])
        if state != 'verified' or destination != delivery['publication']['target_sha']:
            raise ValueError('MEDALLION_DESTINATION_CHANGED')
    pushed = git_result(root, 'push', '--no-follow-tags', '--recurse-submodules=no',
                        remote, head + ':refs/heads/' + feature)
    if pushed.returncode:
        raise ValueError('PUSH_NOT_CONFIRMED_CHECK_REMOTE')
    actual, state = remote_sha(root, remote, feature)
    if state != 'verified' or actual != head:
        raise ValueError('PUSH_REMOTE_SHA_NOT_CONFIRMED')
    return {'status': 'verified', 'repository': delivery['repository'], 'source_branch': feature,
            'head_sha': head, 'push_url': target['push_url']}


def inspect_local(root, project, feature, expected_sha=None):
    settings = verified_remote(root, project)
    validate_feature(project, feature)
    issues = []
    if Path(git(root, 'rev-parse', '--show-toplevel')).resolve() != Path(root).resolve():
        issues.append('NOT_REPOSITORY_ROOT')
    current = git(root, 'branch', '--show-current')
    head = git(root, 'rev-parse', '--verify', 'HEAD^{commit}')
    if current != feature:
        issues.append('CURRENT_BRANCH_MISMATCH')
    if expected_sha and head != expected_sha:
        issues.append('CANDIDATE_SHA_CHANGED')
    if git(root, 'status', '--porcelain=v1', '--untracked-files=all'):
        issues.append('DIRTY_CHECKOUT')
    return {'schema_version':'1.0', **settings, 'source_branch':feature, 'head_sha':head,
            'issues':issues, 'ready':not issues}


def product_origin(root, project, combined):
    """Recover the Base revision included in the reviewed combined checkout."""
    settings = resolve(project)
    from actualizar_harness import tracked_ref
    ref = tracked_ref(root, settings['remote'], branch(settings['base_branch']))
    upstream = git(root, 'rev-parse', '--verify', ref + '^{commit}')
    common = git(root, 'merge-base', '--all', combined, upstream).splitlines()
    if len(common) != 1:
        raise ValueError('MEDALLION_PRODUCT_BASE_AMBIGUOUS')
    return common[0]


def check_product_integration(root, target, candidate):
    """Run the isolated Git simulation without checking out or merging either ref."""
    from compatibilidad import simulate
    parent = safe_path(root, '.crea/tmp')
    parent.mkdir(parents=True, exist_ok=True)
    snapshot = {'target_sha': target, 'status': 'verified', 'objects_available': True,
                'change': 'publication'}
    with TemporaryDirectory(prefix='pr-', dir=parent) as directory:
        result = simulate(root, candidate, snapshot, Path(directory).resolve() / 'simulation')
    if result['status'] == 'conflict':
        raise ValueError('MEDALLION_PRODUCT_CONFLICT: ' + ', '.join(result['conflict_paths']))
    if result['status'] != 'clean' or result['limits']:
        raise ValueError('MEDALLION_PRODUCT_INTEGRATION_UNVERIFIED: ' + ', '.join(result['limits']))


def verify_medallion_candidate(root, reviewed_base, reviewed_head, target, candidate, kind, paths,
                           evidence=None, *, project=None):
    """Compare the complete publication delta with explicitly approved paths."""
    if kind not in ('product', 'setup') or not (paths or evidence) or not all(
            (reviewed_base, reviewed_head, target, candidate)):
        raise ValueError('MEDALLION_CANDIDATE_ARGUMENTS_REQUIRED')
    base, reviewed, destination, proposed = [
        git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
        for ref in (reviewed_base, reviewed_head, target, candidate)
    ]
    if kind == 'setup':
        config = Path(root) / 'docs/proyecto.json'
        if config.is_file():
            project = read(config)
            setup = project['delivery'].get('setup_branch')
            if setup is not None:
                remote = resolve(project)['remote']
                ref = f"refs/remotes/{remote}/{branch(setup)}"
                configured = git(root, 'rev-parse', '--verify', ref + '^{commit}')
                if configured != destination:
                    raise ValueError('MEDALLION_SETUP_TARGET_MISMATCH')
    origin = destination
    if kind == 'product':
        project = project or read(safe_path(root, 'docs/proyecto.json'))
        origin = product_origin(root, project, base)
    for ancestor, descendant, error in (
        (base, reviewed, 'MEDALLION_REVIEWED_BASE_NOT_ANCESTOR'),
        (origin, proposed, 'MEDALLION_PRODUCT_BASE_NOT_ANCESTOR' if kind == 'product'
         else 'MEDALLION_CANDIDATE_NOT_BASED_ON_TARGET'),
    ):
        result = git_result(root, 'merge-base', '--is-ancestor', ancestor, descendant)
        if result.returncode == 1:
            raise ValueError(error)
        if result.returncode:
            raise ValueError('MEDALLION_ANCESTRY_UNAVAILABLE')

    if kind == 'product':
        # The PR's three-dot diff must start at Base, never at an imported develop commit.
        if git(root, 'merge-base', '--all', destination, proposed).splitlines() != [origin]:
            raise ValueError('MEDALLION_PRODUCT_PR_BASE_MISMATCH')
        commits = git(root, 'rev-list', '--parents', origin + '..' + proposed).splitlines()
        if not commits or any(len(row.split()) != 2 for row in commits):
            raise ValueError('PUBLICATION_HISTORY_INVALID')
        for row in commits:
            changed = git_result(root, 'diff-tree', '-r', '--no-renames', '--name-only',
                                 '--no-commit-id', '-z', row.split()[0])
            if changed.returncode or set(filter(None, changed.stdout.decode().split(chr(0)))) - set(paths or []):
                raise ValueError('UNAPPROVED_PRODUCT_HISTORY')

    product_roots = ('notebooks_databricks/', 'jobs_databricks/')
    paths = paths or []
    for name in paths:
        parts = name.split('/')
        approved_shared_location = (len(parts) >= 5 and parts[2].startswith('bi_')
                                    and parts[3] == 'shared' and 'shared' not in parts[4:-1])
        product_path = (name == 'README.md' or name.startswith('jobs_databricks/')
                        or (name.startswith('notebooks_databricks/business_layer/')
                            and ('shared' not in parts[:-1] or approved_shared_location)))
        allowed = product_path if kind == 'product' else not name.startswith(product_roots)
        if not allowed:
            raise ValueError('MEDALLION_PUBLICATION_PATH_NOT_ALLOWED: ' + name)

    base_tree, reviewed_tree, origin_tree, proposed_tree = [
        tree(root, ref) for ref in (base, reviewed, origin, proposed)
    ]
    actual = {name for name in origin_tree.keys() | proposed_tree.keys()
              if origin_tree.get(name) != proposed_tree.get(name)}
    published = {}
    if evidence is not None:
        from testing.setup_evidence import OBSERVABILITY_FILES, public_evidence_filename

        directory = evidence.get('path', '')
        if (kind != 'setup' or evidence.get('status') != 'exported'
                or not re.fullmatch(r'docs/hu/[A-Za-z0-9_-]+/evidencia-publicada/attempt-[A-Za-z0-9_-]+', directory)
                or not evidence.get('files')):
            raise ValueError('INVALID_MEDALLION_SETUP_EVIDENCE_MANIFEST')
        for item in evidence['files']:
            name = item['path']
            safe_path(root, name)
            if (name in published or name in paths or not name.startswith(directory + '/')
                    or not public_evidence_filename(name.removeprefix(directory + '/'))
                    or not re.fullmatch(r'[0-9a-f]{64}', item['sha256'])):
                raise ValueError('INVALID_MEDALLION_SETUP_EVIDENCE_MANIFEST')
            published[name] = item['sha256']
        if not {f'{directory}/{name}' for name in ('README.md', 'gate.json', 'resultados.json')} <= published.keys():
            raise ValueError('INVALID_MEDALLION_SETUP_EVIDENCE_MANIFEST')
        observed = {name for name in OBSERVABILITY_FILES if f'{directory}/{name}' in published}
        if observed or 'observabilidad' in evidence:
            if observed != OBSERVABILITY_FILES or evidence.get('observabilidad', {}).get('files') != {
                    name: published[f'{directory}/{name}'] for name in observed}:
                raise ValueError('INVALID_MEDALLION_SETUP_EVIDENCE_MANIFEST')
    if actual != set(paths) | published.keys():
        raise ValueError('MEDALLION_CANDIDATE_PATHS_DIFFER')
    if kind == 'setup' and any(name.startswith(product_roots) for name in proposed_tree):
        raise ValueError('MEDALLION_SETUP_CONTAINS_PRODUCT')
    for name, checksum in published.items():
        if name in origin_tree or proposed_tree[name]['mode'] != '100644':
            raise ValueError('MEDALLION_SETUP_EVIDENCE_DIFFERS: ' + name)
        blob = git_result(root, 'cat-file', 'blob', proposed_tree[name]['oid'])
        if blob.returncode or sha256(blob.stdout).hexdigest() != checksum:
            raise ValueError('MEDALLION_SETUP_EVIDENCE_DIFFERS: ' + name)
    for name in paths:
        if (origin_tree.get(name), proposed_tree.get(name)) != (
                base_tree.get(name), reviewed_tree.get(name)):
            raise ValueError('MEDALLION_CANDIDATE_CONTENT_DIFFERS: ' + name)

    integration = {}
    if kind == 'product':
        check_product_integration(root, destination, proposed)
        integration = {'product_base_sha': origin, 'integration': 'clean'}
    return {**integration, 'status': 'verified', 'kind': kind, 'reviewed_base_sha': base,
            'reviewed_head_sha': reviewed, 'target_sha': destination,
            'candidate_sha': proposed, 'paths': sorted(actual)}


def remote_sha(root, remote, target):
    result = git_result(root, 'ls-remote', '--exit-code', '--heads', remote, 'refs/heads/' + branch(target))
    if result.returncode == 2:
        return None, 'missing'
    if result.returncode:
        error = result.stderr.decode('utf-8', errors='replace').lower()
        state = 'access_denied' if any(x in error for x in ['authentication failed','permission denied','access denied','403','401']) else 'connection_error'
        return None, state
    lines = result.stdout.decode('utf-8').splitlines()
    if len(lines) != 1:
        return None, 'unverified'
    fields = lines[0].split()
    if len(fields) != 2 or fields[1] != 'refs/heads/' + target or not re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}',fields[0]):
        return None, 'unverified'
    return fields[0], 'verified'


def snapshot(root, project, change, attempt):
    identity(change); identity(attempt)
    settings = verified_remote(root, project)
    sha, state = remote_sha(root, settings['remote'], settings['target_branch'])
    value = {'schema_version':'1.0', 'kind':'git_target_snapshot', 'change':change, 'attempt':attempt,
             'repository':list(repository_key(project['project']['repository']['url'])), **settings,
             'target_sha':sha, 'observed_at':utc(), 'status':state, 'objects_available':False,
             'git_version':git(root,'--version'), 'limits':[]}
    if sha:
        ref = 'refs/crea/snapshots/' + change + '/' + attempt
        if git_result(root,'show-ref','--verify','--quiet',ref).returncode == 0:
            raise ValueError('SNAPSHOT_REF_OCCUPIED')
        result = git_result(root,'-c','core.hooksPath=' + os.devnull,
                            'fetch','--no-tags','--no-write-fetch-head','--recurse-submodules=no',settings['remote'],
                            'refs/heads/'+settings['target_branch']+':'+ref)
        if result.returncode or git(root,'rev-parse',ref) != sha:
            value['status']='unverified'; value['limits'].append('REMOTE_CHANGED_OR_FETCH_FAILED')
        else:
            latest, latest_state = remote_sha(root,settings['remote'],settings['target_branch'])
            if latest_state != 'verified' or latest != sha:
                value['status']='unverified'; value['limits'].append('REMOTE_CHANGED_DURING_SNAPSHOT')
            else:
                value['objects_available']=True
    validate_data(root,'docs/plantillas/git-target-snapshot.schema.json',value)
    return value


def freshness(root, project, observation):
    settings = verified_remote(root,project)
    sha, state = remote_sha(root,settings['remote'],settings['target_branch'])
    return {**observation,'target_sha':sha,'observed_at':utc(), 'status':state,
            'objects_available':bool(sha and git_result(root,'cat-file','-e',sha+'^{commit}').returncode==0),
            'limits':[] if state=='verified' else ['FINAL_REMOTE_RECHECK_UNVERIFIED']}


def export_setup_evidence(*args, **kwargs):
    from testing.setup_evidence import export_setup_evidence as export
    return export(*args, **kwargs)


def setup_checkout(root, setup, project, feature):
    verified_remote(root, project)
    verified_remote(setup, project)
    if Path(git(setup, 'rev-parse', '--show-toplevel')).resolve() != setup:
        raise ValueError('EXPLICIT_SETUP_CHECKOUT_REQUIRED')
    if (git(setup, 'branch', '--show-current') != feature
            or git(setup, 'ls-files', '--', 'notebooks_databricks', 'jobs_databricks')):
        raise ValueError('EXPECTED_MEDALLION_SETUP_CANDIDATE')


def package_links(project, product, setup):
    repository = project['project']['repository']
    if repository['provider'] != 'azure_devops':
        return None

    def links(path, line):
        source = product if path.startswith(('notebooks_databricks/', 'jobs_databricks/')) else setup
        return azure_file_link(repository['url'], 'GB' + source, path, line)
    return links


def observability_renderer(root, project, handoff, run=None, measurements_path=None):
    from integrations.observability import STATE, closing_cut, path_at, read_json, rendered_reports

    measurements = None
    if measurements_path:
        if not measurements_path.startswith(STATE + '/'):
            raise ValueError('OBS_LOCAL_MEASUREMENTS_REQUIRED')
        measurements = read_json(path_at(root, measurements_path))
    alias = git_result(root, 'config', '--get', 'user.name')
    developer = alias.stdout.strip() if alias.returncode == 0 else None
    def render(manifest, gate, results):
        return rendered_reports(closing_cut(root, project, handoff, manifest, gate, results,
                                            run, measurements, developer))

    return render


def readme_for_review(manifest):
    return {
        'path': f"{manifest['local_path']}/README.md",
        'sha256': next(row['sha256'] for row in manifest['files']
                       if row['path'] == f"{manifest['path']}/README.md"),
    }


def prepare_setup_package(root, project, handoff, feature, observability_run=None, measurements_path=None):
    from team_common import exclusive
    from testing.setup_evidence import prepare_local_evidence

    if not feature:
        raise ValueError('EXPLICIT_PRODUCT_FEATURE_REQUIRED')
    product = validate_feature(project, feature)
    auxiliary = validate_feature(project, product + '-setup')
    if handoff['identity']['sender'] != 'reviewer' or handoff['identity']['phase'] != 'revision':
        raise ValueError('REVIEWED_HANDOFF_REQUIRED')
    verified_remote(root, project)
    render = observability_renderer(root, project, handoff, observability_run, measurements_path)
    manifest = prepare_local_evidence(root, project, handoff, package_links(project, product, auxiliary), render)
    relative = manifest['local_path'] + '.json'
    output = safe_path(root, relative)
    if output.exists():
        if read(output) != manifest:
            raise ValueError('SETUP_PACKAGE_MANIFEST_CHANGED')
    else:
        exclusive(root, relative, manifest, '.crea/diagnosticos/')
    return {**manifest, 'manifest': relative, 'manifest_sha256': file_hash(output),
            'readme': readme_for_review(manifest)}


def copy_setup_package(root, setup, project, handoff):
    from transiciones import handoff_delivery_digest, reference
    from testing import git_adapter, medallion
    from testing.setup_evidence import resolve_package, transfer_package

    evidence, scope = handoff['evidence'], handoff['scope']
    authorization = handoff['continuation']['authorization'] or {}
    package = resolve_package(root, handoff)
    if ('commit' not in authorization.get('actions', [])
            or authorization.get('context_digest') != digest(git_adapter.handoff_context(handoff))
            or authorization.get('candidate_digest') != scope['candidate_digest']
            or authorization.get('delivery_digest') != handoff_delivery_digest(handoff)
            or {row['path'] for row in package['files']} - set(authorization.get('publication_paths', scope['approved_paths']))):
        raise ValueError('MEDALLION_SETUP_PACKAGE_AUTHORIZATION_REQUIRED')
    reference(root, authorization['response_ref'], scope['moves'])
    medallion.check_setup_pr(project, evidence['delivery'], evidence['medallion_setup_pr'], package,
                         handoff['identity']['change'])
    settings = project['validation']['testing']
    from testing import workflow
    plan, result = (read(reference(root, evidence['tests'][key], scope['moves'])) for key in ('plan', 'results'))
    verdict = workflow.gate(root, safe_path(root, settings['policy_path']),
                            safe_path(root, settings['execution_path']), plan, result)
    if verdict['status'] != 'passed' or verdict['plan_id'] != package['plan_id']:
        raise ValueError('CURRENT_LOCAL_GATE_REQUIRED')
    feature = validate_feature(project, evidence['medallion_setup_pr']['source_branch'])
    setup_checkout(root, setup, project, feature)
    transfer_package(root, setup, package['local_path'], package)
    return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['inspect','snapshot','freshness','scope','push-target','push','verify-medallion-candidate','prepare-setup-evidence','copy-setup-evidence'],nargs='?')
    parser.add_argument('--describe-contracts',action='store_true')
    parser.add_argument('--repo',type=Path); parser.add_argument('--feature'); parser.add_argument('--sha')
    parser.add_argument('--change'); parser.add_argument('--attempt'); parser.add_argument('--out'); parser.add_argument('--snapshot')
    parser.add_argument('--handoff')
    parser.add_argument('--setup-checkout', type=Path)
    parser.add_argument('--setup-evidence-manifest')
    parser.add_argument('--observability-run')
    parser.add_argument('--observability-measurements')
    parser.add_argument('--reviewed-base'); parser.add_argument('--reviewed-head')
    parser.add_argument('--target'); parser.add_argument('--candidate')
    parser.add_argument('--kind', choices=['product', 'setup'])
    parser.add_argument('--path', action='append', dest='paths')
    args=parser.parse_args()
    if args.describe_contracts: print(json.dumps(CONTRACTS)); return 0
    try:
        if not args.repo or not args.action: raise ValueError('EXPLICIT_REPO_AND_ACTION_REQUIRED')
        root=args.repo.resolve(); project=read(safe_path(root,'docs/proyecto.json'))
        if args.action=='snapshot': value=snapshot(root,project,args.change,args.attempt)
        elif args.action=='freshness': value=freshness(root,project,read(safe_path(root,args.snapshot)))
        elif args.action=='scope': value=check_scope(root,project,read(safe_path(root,args.handoff)))
        elif args.action=='push-target': value=push_target(root,project)
        elif args.action=='verify-medallion-candidate':
            if args.out:
                raise ValueError('MEDALLION_CANDIDATE_REQUIRES_STDOUT')
            value = verify_medallion_candidate(root, args.reviewed_base, args.reviewed_head,
                                           args.target, args.candidate, args.kind, args.paths,
                                           read(safe_path(root, args.setup_evidence_manifest))
                                           if args.setup_evidence_manifest else None, project=project)
        elif args.action in ('prepare-setup-evidence', 'copy-setup-evidence'):
            from transiciones import validate_handoff
            from testing.medallion import closure_controls_enabled
            if not args.handoff or args.out:
                raise ValueError('SETUP_EVIDENCE_REQUIRES_HANDOFF_AND_STDOUT')
            handoff = validate_handoff(root, args.handoff)
            if args.action == 'copy-setup-evidence':
                if not args.setup_checkout:
                    raise ValueError('SEPARATE_SETUP_CHECKOUT_REQUIRED')
                value = copy_setup_package(root, args.setup_checkout.resolve(), project, handoff)
            elif args.setup_checkout:
                if closure_controls_enabled(root, project, handoff['scope']['base']):
                    raise ValueError('USE_LOCAL_SETUP_PACKAGE_THEN_AUTHORIZED_COPY')
                setup = args.setup_checkout.resolve()
                feature = validate_feature(project, git(setup, 'branch', '--show-current'))
                if not feature.endswith('-setup'):
                    raise ValueError('EXPECTED_MEDALLION_SETUP_CANDIDATE')
                setup_checkout(root, setup, project, feature)
                product = validate_feature(project, args.feature or git(root, 'branch', '--show-current'))
                from testing.setup_evidence import prepare_local_evidence, transfer_package
                render = observability_renderer(root, project, handoff, args.observability_run,
                                                args.observability_measurements)
                local = prepare_local_evidence(root, project, handoff, package_links(project, product, feature), render)
                transfer_package(root, setup, local['local_path'], local)
                value = {key: local[key] for key in local if key != 'local_path'}
                value['readme'] = readme_for_review(local)
            else:
                value = prepare_setup_package(root, project, handoff, args.feature, args.observability_run,
                                              args.observability_measurements)
        elif args.action=='push':
            if not args.handoff or args.out:
                raise ValueError('PUSH_REQUIRES_HANDOFF_AND_STDOUT')
            value=push(root,project,args.handoff)
        else: value=inspect_local(root,project,args.feature,args.sha)
        if args.out: hu_export(root,args.out,value,args.change)
        print(json.dumps(value,ensure_ascii=False))
        return 2 if args.action=='push' and value['status']=='blocked' else 0
    except (ValueError,OSError,KeyError,TypeError,SubprocessError) as exc:
        print(json.dumps({'status':'undetermined','error':str(exc) if isinstance(exc,ValueError) else type(exc).__name__})); return 4


if __name__=='__main__':
    raise SystemExit(main())

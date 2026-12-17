"""Entrega dividida. El expediente permanece en el checkout combinado."""
from datetime import datetime
import re

from team_common import git, read, safe_path
from git_destino import resolve, branch
from testing import git_adapter


def effective_delivery(h):
    product = h['evidence']['delivery']
    spec = product['publication']
    if spec['stage'] == 'product':
        return product
    return {**product, **h['evidence']['medallion_setup_pr'],
            'head_sha': spec.get('setup_head'), 'push_ref': spec.get('setup_push'),
            'observed_ref': spec.get('setup_observed'),
            'status': 'created_verified' if spec.get('setup_observed') else 'draft'}


def check_stage(root, project, h, transition, reference, verify_pr):
    product = h['evidence']['delivery']
    spec = product['publication']
    setup = spec['stage'] == 'setup'
    if not setup:
        if any(spec.get(k) for k in ('dev_validation','setup_head','setup_push','setup_observed')):
            raise ValueError('STAGE_MISMATCH')
        if transition in ('to_sync', 'to_archive'):
            raise ValueError('PRODUCT_PR_AND_DEV_REQUIRED')
        return
    if product['status'] != 'created_verified' or not product.get('push_ref', {}).get('sha256'):
        raise ValueError('PRODUCT_PR_REQUIRED')

    def receipt(name):
        ref = spec[name]
        if not ref.get('sha256'):
            raise ValueError('RECEIPT_HASH_REQUIRED')
        return read(reference(root, ref))

    push = read(reference(root, product['push_ref']))
    if any(push.get(key) != product[key] for key in ('source_branch','repository','head_sha')):
        raise ValueError('PRODUCT_PUSH_MISMATCH')
    observed = receipt('product_pr')
    if not verify_pr(product, observed):
        raise ValueError('PRODUCT_PR_CHANGED')
    dev = receipt('dev_validation')
    if (dev['result'] != 'passed' or dev['environment'] != 'DEV'
            or dev['head_sha'] != product['head_sha'] or dev['pr_id'] != observed['id']
            or not dev['developer'].strip() or not dev['scenarios']
            or datetime.fromisoformat(dev['at']).tzinfo is None
            or not dev['evidence'].get('sha256')):
        raise ValueError('DEV_APPROVAL_MISSING_OR_STALE')
    reference(root, dev['evidence'])
    if transition in ('to_archive', 'to_publish', 'to_pr'):
        from team_common import file_hash
        for sync in h['scope']['sync']:
            if file_hash(safe_path(root, sync['path'])) != sync['after_sha256']:
                raise ValueError('SYNC_NOT_CONFIRMED')
    if transition in ('to_publish', 'to_pr'):
        moves = h['scope']['moves']
        change = h['identity']['change']
        if (not moves or not any(m['from'] == f'openspec/changes/{change}/tasks.md' for m in moves)
                or any(safe_path(root, m['from']).exists() or not safe_path(root, m['to']).is_file()
                       for m in moves)):
            raise ValueError('ARCHIVE_REQUIRED_BEFORE_SETUP')


def verify_projection(root, project, h, plan, view, allowed):
    from entrega import verify_medallion_candidate
    from testing.setup_evidence import resolve_package
    delivery = effective_delivery(h)
    spec = delivery['publication']
    kind, paths = spec['stage'], spec['paths']
    target, head = spec['target_sha'], delivery['head_sha']
    if not re.fullmatch('[0-9a-f]{40}', head or ''):
        raise ValueError('INVALID_PUBLICATION_COMMIT')
    settings = resolve(project)
    expected = settings['target_branch'] if kind == 'product' else project['delivery']['setup_branch']
    remote_ref = 'refs/remotes/' + settings['remote'] + '/' + branch(expected)
    if delivery['target_branch'] != expected or git(root, 'rev-parse', remote_ref) != target:
        raise ValueError('PUBLICATION_TARGET_OR_HISTORY_CHANGED')
    if kind == 'setup':
        if git(root, 'rev-list', '--parents', '-1', head).split() != [head, target]:
            raise ValueError('SETUP_HISTORY_INVALID')
    if not set(paths) <= set(allowed):
        raise ValueError('UNAPPROVED_PUBLICATION_PATH')
    reviewed = git(root, 'rev-parse', 'HEAD')
    git_adapter.verify_commit(root, plan['base_ref'], reviewed, view, allowed)
    if kind == 'product':
        required = {p for p in h['scope']['approved_paths']
                    if p.startswith(('notebooks_databricks/', 'jobs_databricks/'))}
        if not required <= set(paths):
            raise ValueError('PRODUCT_PATH_MISSING')
    manifest = resolve_package(root, h) if kind == 'setup' else None
    return verify_medallion_candidate(root, plan['base_ref'], reviewed, target, head, kind, paths, manifest, project=project)

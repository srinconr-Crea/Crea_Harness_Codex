"""Consultas Git sobre los cambios y el alcance de entrega de una HU."""
from git_destino import repository_key, validate_feature, verified_remote
from team_common import file_hash, git, git_result, read, safe_path
from testing.common import KIT
from testing.git_adapter import parse_diff


def delta(root, before, after):
    raw = git_result(root, 'diff', '--no-ext-diff', '--no-textconv', '--name-status', '-z', '-M', before, after, '--')
    if raw.returncode:
        raise ValueError('GIT_DIFF_UNAVAILABLE')
    return parse_diff(raw.stdout)


def ranges(root, birth, head, target):
    b = git(root, 'rev-parse', '--verify', birth + '^{commit}')
    h = git(root, 'rev-parse', '--verify', head + '^{commit}')
    q = git(root, 'rev-parse', '--verify', target + '^{commit}')
    git(root, 'merge-base', '--is-ancestor', b, h)
    common = git(root, 'merge-base', '--all', b, q).splitlines()
    if len(common) != 1:
        raise ValueError('HISTORY_REQUIRES_REVIEW')
    m = common[0]
    return {'branch_start_sha':b, 'source_sha':h, 'target_sha':q, 'merge_bases':common,
            'story_changes':delta(root,b,h), 'target_changes':delta(root,m,q),
            'inherited_changes':delta(root,m,b),
            'inherited_commits':git(root,'rev-list',q+'..'+b).splitlines(),
            'pr_commits':git(root,'rev-list',q+'..'+h).splitlines()}


def check_scope(root, project, handoff):
    """Delivery scope is mandatory for the new target even without advisory compatibility."""
    provenance=handoff['scope'].get('git_delivery')
    required=project['delivery'].get('pr_target_branch') is not None or provenance is not None
    result={'required':required,'issues':[]}
    if not required:return result
    if not provenance:
        result['issues'].append('DELIVERY_SOURCE_PROVENANCE_REQUIRED');return result
    ref=handoff['evidence'].get('target_snapshot')
    if not ref or not ref.get('sha256'):
        result['issues'].append('DELIVERY_SCOPE_SNAPSHOT_REQUIRED');return result
    try:
        settings=verified_remote(root,project)
        current=git(root,'branch','--show-current');validate_feature(project,current)
        if current!=provenance['source_branch'] or provenance['remote']!=settings['remote']:
            raise ValueError('DELIVERY_SOURCE_MISMATCH')
        path=safe_path(root,ref['path'])
        if file_hash(path)!=ref['sha256']:raise ValueError('DELIVERY_SNAPSHOT_CHANGED')
        snapshot=read(path)
        from testing.schemas import validate_schema
        validate_schema(read(KIT/'docs/plantillas/git-target-snapshot.schema.json'),snapshot)
        if (snapshot['change']!=handoff['identity']['change'] or snapshot['status']!='verified'
            or not snapshot['objects_available'] or snapshot['target_branch']!=settings['target_branch']
            or snapshot['remote']!=settings['remote']
            or snapshot['repository']!=list(repository_key(project['project']['repository']['url']))):
            raise ValueError('DELIVERY_SCOPE_DESTINATION_NOT_VERIFIED')
        computed=ranges(root,provenance['branch_start_sha'],'HEAD',snapshot['target_sha'])
        result['ranges']=computed
        accepted=set(provenance.get('approved_inherited_commits',[]))
        if set(computed['inherited_commits'])-accepted:
            result['issues'].append('INHERITED_DELIVERY_SCOPE_REQUIRES_DECISION')
    except (ValueError,OSError,KeyError,TypeError) as exc:
        result['issues'].append(str(exc) if isinstance(exc,ValueError) else 'DELIVERY_SCOPE_UNVERIFIED')
    return result

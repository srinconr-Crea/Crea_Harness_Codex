"""Identidad del repositorio, ramas y destino de publicación."""
from pathlib import Path
import re
from urllib.parse import urlsplit

from team_common import git, process


def branch(name):
    if not isinstance(name, str) or not name or name.startswith('-') or any(c in name for c in '\n\r\0'):
        raise ValueError('BRANCH_NAME_INVALID')
    if process(['git', 'check-ref-format', 'refs/heads/' + name]).returncode:
        raise ValueError('BRANCH_NAME_INVALID')
    return name


def resolve(project):
    delivery = project['delivery']
    base = branch(project['project']['base_branch'])
    configured_target = delivery.get('pr_target_branch')
    target = branch(base if configured_target is None else configured_target)
    remote = delivery['remote']
    if not isinstance(remote, str) or not re.fullmatch(r'[A-Za-z0-9_./-]+', remote) or remote.startswith('-'):
        raise ValueError('REMOTE_NAME_INVALID')
    branch('remotes/' + remote + '/probe')
    return {'base_branch': base, 'target_branch': target, 'remote': remote}


def validate_feature(project, feature):
    settings = resolve(project)
    denied = set(project['delivery'].get('protected_branches', []))
    denied.update([settings['base_branch'], settings['target_branch']])
    if project['delivery'].get('pr_target_branch') or project['delivery'].get('compatibility', {}).get('enabled'):
        denied.update(['quality', 'test'])
    branch(feature)
    if feature in denied or not feature.startswith(project['delivery']['branch_prefix']):
        raise ValueError('FEATURE_BRANCH_NOT_ALLOWED')
    return feature


def repository_key(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('REPOSITORY_URL_REQUIRED')
    if any(c in value for c in '\r\n\0'):
        raise ValueError('REPOSITORY_URL_INVALID')
    if re.match(r'^[^/@:]+@[^/:]+:', value):
        host, path = value.split('@', 1)[1].split(':', 1)
    elif '://' in value:
        parsed = urlsplit(value)
        public_azure_user = (parsed.hostname == 'dev.azure.com' and parsed.username
                             and parsed.username.casefold() == parsed.path.strip('/').split('/')[0].casefold())
        if parsed.password or (parsed.username and parsed.scheme != 'ssh' and not public_azure_user) or parsed.query or parsed.fragment:
            raise ValueError('CREDENTIALS_IN_REPOSITORY_URL')
        host, path = parsed.hostname, parsed.path
        if not host:
            raise ValueError('REPOSITORY_URL_INVALID')
    else:
        return ('local', str(Path(value).resolve()).casefold())
    path = path.strip('/').removesuffix('.git')
    if host.lower() == 'ssh.dev.azure.com' and path.startswith('v3/'):
        return ('azure', *path[3:].lower().split('/'))
    if host.lower() == 'dev.azure.com':
        return ('azure', *path.replace('/_git/', '/').lower().split('/'))
    if host.lower().endswith('.visualstudio.com'):
        return ('azure', host.lower().removesuffix('.visualstudio.com'), *path.replace('/_git/', '/').lower().split('/'))
    return (host.lower(), path.casefold())


def verified_remote(root, project):
    settings = resolve(project)
    actual = git(root, 'remote', 'get-url', settings['remote'])
    if repository_key(actual) != repository_key(project['project']['repository']['url']):
        raise ValueError('REPOSITORY_IDENTITY_MISMATCH')
    return settings


def push_target(root, project):
    settings = verified_remote(root, project)
    urls = git(root, 'remote', 'get-url', '--push', '--all', settings['remote']).splitlines()
    if len(urls) != 1:
        raise ValueError('PUSH_URL_NOT_UNIQUE')
    url = urls[0]
    if repository_key(url) != repository_key(project['project']['repository']['url']):
        raise ValueError('PUSH_REPOSITORY_IDENTITY_MISMATCH')
    return {**settings, 'push_url': url}


def verify_push_target(root, project, approved_url):
    if not approved_url:
        raise ValueError('PUSH_URL_APPROVAL_REQUIRED')
    target = push_target(root, project)
    if target['push_url'] != approved_url:
        raise ValueError('PUSH_URL_CHANGED')
    return target

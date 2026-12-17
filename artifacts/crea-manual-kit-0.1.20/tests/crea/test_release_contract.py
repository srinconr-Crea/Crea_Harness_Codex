"""Regresión del flujo general de entrega."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'scripts/crea'
sys.path.insert(0, str(SCRIPTS))
from integrations import observability as obs
from job_medallion import check, render
from publication import check_stage, effective_delivery
from testing.medallion import check_shared_sources
from transiciones import delivery_digest, verify_pr


def test_session_cli(tmp_path):
    def run(marker):
        return subprocess.run([sys.executable, '-B', str(SCRIPTS / 'observabilidad.py'),
                               'workflow', '--repo', str(tmp_path), '--change', 'example', '--marker', marker],
                              env=dict(os.environ, CODEX_THREAD_ID='host-private'), text=True,
                              input='{}', capture_output=True)
    run_id = json.loads(run('start').stdout)['run']
    for marker in ('checkpoint', 'pause', 'resume', 'finish'):
        assert run(marker).returncode == 0
    assert run('start').returncode != 0
    files = [obs.native_path(p) for p in tmp_path.rglob('*.json')]
    assert all('host-private' not in p.read_text() for p in files)
    marks = [json.loads(p.read_text()) for p in files if p.parent.name == 'marcas']
    assert [m['operacion'] for m in sorted(marks, key=lambda m:m['at'])] == ['bind','unbind','bind']
    assert all(m['sesion'] == obs.alias('host-private') for m in marks)
    for m in marks:
        obs.capture(tmp_path, {'cwd':str(tmp_path), 'hook_event_name':'SessionStart',
                               'session_id':'host-private'}, at=m['at'])
    assert len(obs.freeze(tmp_path, 'example', run_id)['eventos']) == 2


def test_job():
    job = render({})
    report = check(job)
    assert len(report['pending']) == 14
    assert check(render({key:'value' for key in report['pending']}))['ready']
    job['settings']['tasks'][2]['depends_on'] = []
    with pytest.raises(ValueError):
        check(job)


def test_stage(tmp_path):
    product = dict(title='x',body='body',repository='repo',source_branch='feature/test',
                   target_branch='develop',head_sha='a'*40,status='created_verified')
    spec = product['publication'] = dict(stage='product',paths=['example'],target_sha='b'*40)
    h = {'evidence': {'delivery':product, 'medallion_setup_pr':{'target_branch':'example/setup'}}}
    def validate():
        check_stage(tmp_path, {}, h, 'to_sync', lambda root,ref: root / ref['path'], verify_pr)
    first = delivery_digest(product)
    with pytest.raises(ValueError,match='PRODUCT_PR'):
        validate()
    ref = lambda path: dict(path=path,sha256='c'*64)
    product['push_ref'] = ref('pr')
    spec.update(stage='setup',product_pr=ref('pr'),dev_validation=ref('dev'))
    assert delivery_digest(product) != first
    assert effective_delivery(h)['target_branch'] == 'example/setup'
    (tmp_path/'pr').write_text(json.dumps(dict(product,id=1,url='url',state='active')))
    dev = dict(result='passed',environment='DEV',head_sha=product['head_sha'],pr_id=1,
               developer='test',scenarios=['ok'],at='2026-01-01T00:00:00Z',evidence=ref('proof'))
    (tmp_path/'dev').write_text(json.dumps(dev))
    validate()
    dev['head_sha'] = 'd'*40
    (tmp_path/'dev').write_text(json.dumps(dev))
    with pytest.raises(ValueError,match='STALE'):
        validate()


def test_shared(tmp_path):
    shared = 'notebooks_databricks/business_layer/bi_example/shared/'
    files = [shared + key + '.py' for key in 'abcd']
    (tmp_path/shared).mkdir(parents=True)
    for name in files:
        (tmp_path/name).write_text('')
    (tmp_path/files[0]).write_text('import b')
    check_shared_sources(tmp_path, files)
    (tmp_path/files[1]).write_text('import c')
    with pytest.raises(ValueError,match='CASCADE'):
        check_shared_sources(tmp_path, files)
    (tmp_path/'test_example.py').write_text('from shared import a')
    with pytest.raises(ValueError,match='TEST_SHARED'):
        check_shared_sources(tmp_path, ['test_example.py'])


def test_private_helper(tmp_path):
    name = 'notebooks_databricks/business_layer/bi_example/shared/helper.py'
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    code = 'def helper(): return 1\ndef public(): return helper() + 1'
    path.write_text(code)
    with pytest.raises(ValueError, match='PRIVATE_HELPER'):
        check_shared_sources(tmp_path, [name])
    path.write_text(code.replace('helper', '_helper'))
    check_shared_sources(tmp_path, [name])


def test_rule_dependencies(tmp_path):
    from transiciones import select_rules
    project = json.loads((ROOT / 'docs/proyecto.json').read_text(encoding='utf8'))
    assert select_rules(ROOT, project, ['silver','gold'], [], None) == []
    import shutil
    shutil.copytree(ROOT/'docs/constituciones', tmp_path/'docs/constituciones')
    project['rules']['enabled'] = True
    for layer in ('silver', 'gold'):
        name = f'docs/constituciones/capas/{layer}.md'
        project['rules']['layers'][layer] = name
        path = tmp_path/name
        path.write_text(path.read_text(encoding='utf8').replace('Estado: template', 'Estado: active'), encoding='utf8')
    rules = select_rules(tmp_path, project, ['silver','gold'], [], None)
    assert {'S-048','S-049','G-009','G-010'} <= {r['id'] for r in rules}


def test_clean_projection(tmp_path):
    from publication import verify_projection
    from testing.git_adapter import observe
    def git(*args):
        return subprocess.check_output(['git','-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
                                        *args], cwd=tmp_path, text=True).strip()
    git('init','-q')
    git('commit','-qm','target','--allow-empty')
    target = git('rev-parse','HEAD')
    git('update-ref','refs/remotes/origin/develop',target)
    git('update-ref','refs/remotes/origin/example/product',target)
    (tmp_path/'setup.md').write_text('setup')
    git('add','setup.md')
    git('commit','-qm','combined')
    base = git('rev-parse','HEAD')
    path = 'jobs_databricks/example.json'
    (tmp_path/'jobs_databricks').mkdir()
    (tmp_path/path).write_text('{}')
    git('add',path)
    git('commit','-qm','reviewed')
    reviewed = git('rev-parse','HEAD')
    git('switch','-q','--detach',target)
    git('restore','--source',reviewed,'--staged','--worktree',path)
    git('commit','-qm','projected')
    head = git('rev-parse','HEAD')
    git('switch','-q','--detach',reviewed)
    delivery = dict(target_branch='develop',head_sha=head,
                    publication=dict(stage='product',target_sha=target,paths=[path]))
    h = {'scope':{'approved_paths':[path]},'evidence':{'delivery':delivery}}
    view = dict(observation=observe(tmp_path),excluded=[])
    config = json.loads((ROOT/'docs/proyecto.json').read_text(encoding='utf8'))
    config['project']['base_branch'] = 'example/product'
    config['delivery']['pr_target_branch'] = 'develop'
    def verify():
        return verify_projection(tmp_path, config, h, {'base_ref':base}, view, [path])
    assert verify()['status'] == 'verified'
    # A was integrated after B branched from Base. B must stay independent.
    git('switch','-q','--detach',target)
    (tmp_path/'other.txt').write_text('A')
    git('add','other.txt')
    git('commit','-qm','A integrated into develop')
    develop = git('rev-parse','HEAD')
    git('update-ref','refs/remotes/origin/develop',develop)
    git('switch','-q','--detach',reviewed)
    with pytest.raises(ValueError,match='PUBLICATION_TARGET_OR_HISTORY_CHANGED'):
        verify()
    delivery['publication']['target_sha'] = develop
    result = verify()
    assert result['target_sha'] == develop and result['product_base_sha'] == target
    assert result['integration'] == 'clean' and result['paths'] == [path]
    assert git('merge-base',develop,head) == target
    assert git('ls-tree','--name-only',head,'other.txt') == ''
    assert git('rev-parse','HEAD') == reviewed

    git('switch','-q','--detach',develop)
    (tmp_path/path).parent.mkdir(exist_ok=True)
    (tmp_path/path).write_text('incompatible')
    git('add',path)
    git('commit','-qm','develop conflicts with B')
    conflict = git('rev-parse','HEAD')
    git('update-ref','refs/remotes/origin/develop',conflict)
    git('switch','-q','--detach',reviewed)
    delivery['publication']['target_sha'] = conflict
    with pytest.raises(ValueError,match='MEDALLION_PRODUCT_CONFLICT.*example.json'):
        verify()
    assert git('rev-parse','HEAD') == reviewed
    assert not git('status','--porcelain')
    git('update-ref','refs/remotes/origin/develop',develop)
    delivery['publication']['target_sha'] = develop
    delivery['head_sha'] = reviewed
    with pytest.raises(ValueError,match='UNAPPROVED_PRODUCT_HISTORY'):
        verify()


def test_frozen_draft(tmp_path):
    from testing.git_adapter import content_view
    from testing.common import file_hash
    def git(*args):
        subprocess.run(['git','-c','user.name=Fixture','-c','user.email=fixture@example.invalid',*args],
                       cwd=tmp_path,check=True)
    git('init','-q')
    git('commit','-qm','baseline','--allow-empty')
    name = 'docs/hu/example/pr-title.txt'
    path = tmp_path/name
    path.parent.mkdir(parents=True)
    path.write_text('Title')
    projection = dict(change='example',version='content-v2',history={name:file_hash(path)},
                      context={},git_inputs={},moves=[],sync=[])
    def observe():
        return content_view(tmp_path,'HEAD',[],projection)
    initial = observe()
    assert name in initial['manifest']
    path.write_text('Changed')
    assert observe()['input_digest'] != initial['input_digest']


def test_configured_approval_sequence():
    from jsonschema import Draft202012Validator
    from copy import deepcopy
    config = json.loads((ROOT/'docs/proyecto.json').read_text(encoding='utf8'))
    validator = Draft202012Validator(json.loads((ROOT/'docs/proyecto.schema.json').read_text(encoding='utf8')))
    validator.validate(config)
    assert config['workflow']['require_manual_archive_approval']
    assert not config['validation']['medallion_split_delivery']
    config['validation']['medallion_split_delivery'] = True
    config['delivery'].update(setup_branch='example/setup', publish_approval='product_then_dev_then_setup')
    validator.validate(config)
    assert config['validation']['medallion_split_delivery']
    assert config['delivery']['publish_approval'] == 'product_then_dev_then_setup'
    inconsistent = deepcopy(config)
    inconsistent['delivery']['publish_approval'] = 'include_in_manual_archive_confirmation'
    assert not validator.is_valid(inconsistent)
    inconsistent['validation']['medallion_split_delivery'] = False
    validator.validate(inconsistent)


def test_setup_requires_archived_tasks_and_sync(tmp_path):
    import hashlib
    from testing.common import resolve_reference
    def ref(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding='utf8')
        return {'path': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    product = dict(title='title', body='body', repository='repo', source_branch='feature/x',
                   target_branch='develop', head_sha='a'*40, status='created_verified')
    observed = ref('product.json', dict(product, id=1, url='url', state='active'))
    product['push_ref'] = ref('push.json', dict(product))
    dev = dict(result='passed', environment='DEV', head_sha=product['head_sha'], pr_id=1,
               developer='example', scenarios=['ok'], at='2026-01-01T00:00:00Z',
               evidence=ref('receipt.json', {'approved': True}))
    product['publication'] = dict(stage='setup', product_pr=observed, dev_validation=ref('dev.json', dev))
    sync = ref('spec.json', 'before')
    move = {'from':'openspec/changes/example/tasks.md', 'to':'openspec/changes/archive/example/tasks.md'}
    h = {'identity':{'change':'example'}, 'evidence':{'delivery':product},
         'scope':{'moves':[move], 'sync':[{'path':sync['path'], 'after_sha256':hashlib.sha256(b'after').hexdigest()}]}}
    def check_transition(name):
        check_stage(tmp_path, {}, h, name, resolve_reference, verify_pr)
    check_transition('to_sync')
    with pytest.raises(ValueError, match='SYNC_NOT_CONFIRMED'):
        check_transition('to_archive')
    (tmp_path/'spec.json').write_bytes(b'after')
    check_transition('to_archive')
    with pytest.raises(ValueError, match='ARCHIVE_REQUIRED'):
        check_transition('to_publish')
    archived = tmp_path / move['to']
    archived.parent.mkdir(parents=True)
    archived.write_text('complete')
    check_transition('to_publish')
    (tmp_path/'receipt.json').write_text('changed')
    with pytest.raises(ValueError):
        check_transition('to_publish')


def test_developer_prompts_and_skill_entrypoints():
    import re
    import yaml
    guide = (ROOT/'docs/prompts-desarrollador.md').read_text(encoding='utf8')
    readme = (ROOT/'README.md').read_text(encoding='utf8')
    sections = re.split(r'^## ', guide, flags=re.M)[1:]
    assert len(sections) == 9
    for number, section in enumerate(sections, 1):
        title = section.splitlines()[0]
        assert title.startswith(f'{number}. ') and '\n> ' in section
        anchor = re.sub(r'[.,]', '', title.lower()).replace(' ', '-')
        assert f'(docs/prompts-desarrollador.md#{anchor})' in readme
    for folder in ('preparar-desarrollador','orquestador','crea-pruebas'):
        base = ROOT/'.agents/skills/Crea'/folder
        skill = yaml.safe_load((base/'SKILL.md').read_text(encoding='utf8').split('---')[1])
        ui = yaml.safe_load((base/'agents/openai.yaml').read_text(encoding='utf8'))
        assert '$' + skill['name'] in ui['interface']['default_prompt']
    config = json.loads((ROOT/'docs/proyecto.json').read_text(encoding='utf8'))
    assert 'delivery.pr_target_branch' in sections[4] and 'project.base_branch' in sections[4]
    assert 'delivery.setup_branch' in sections[7] and not config['validation']['medallion_split_delivery']
    for section, tokens in zip(sections, [
            ['crea-preparar-desarrollador', 'upstream'], ['CREA_EXPECTED_DATABRICKS_USER'],
            ['pull --ff-only', 'Planner'], ['Apply', 'Tester', 'Reviewer'],
            ['producto', 'Pausa'], ['Reanuda', 'SHA'], ['DEV', 'Fallaron', 'Pasaron'],
            ['Sync', 'Archive', 'setup'], ['actualizar_harness.py', 'delivery.setup_branch', '--prepare', 'configuración personal']]):
        assert all(token in section for token in tokens)
    assert 'docs/prompts-desarrollador.md' in yaml.safe_load(
        (ROOT/'openspec/config.yaml').read_text(encoding='utf8'))['context']


def test_product_non_overlapping_edits_and_unknown_simulation(tmp_path, monkeypatch):
    import compatibilidad
    from entrega import verify_medallion_candidate
    def git(*args):
        return subprocess.check_output(['git','-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
                                        *args], cwd=tmp_path, text=True).strip()
    name = 'notebooks_databricks/business_layer/bi_example/shared/helper.py'
    source = tmp_path / name
    source.parent.mkdir(parents=True)
    def commit(first, last):
        source.write_text(first + '\n' + 'unchanged\n' * 12 + last + '\n')
        git('add', name)
        git('commit', '-qm', first + last)
        return git('rev-parse', 'HEAD')
    git('init', '-q')
    base = commit('first', 'last')
    git('update-ref','refs/remotes/origin/example/product',base)
    develop = commit('A', 'last')
    imported = commit('A', 'B')
    git('switch', '-q', '--detach', base)
    candidate = commit('first', 'B')
    config = json.loads((ROOT/'docs/proyecto.json').read_text(encoding='utf8'))
    config["project"]["base_branch"] = "example/product"
    def verify(head):
        return verify_medallion_candidate(tmp_path,base,candidate,develop,head,'product',[name],project=config)
    assert verify(candidate)['integration'] == 'clean'
    with pytest.raises(ValueError, match='MEDALLION_PRODUCT_PR_BASE_MISMATCH'):
        verify(imported)
    monkeypatch.setattr(compatibilidad, 'simulate', lambda *args: {
        'status':'undetermined','limits':['SIMULATION_NOT_SUPPORTED_OR_FAILED']})
    with pytest.raises(ValueError, match='MEDALLION_PRODUCT_INTEGRATION_UNVERIFIED'):
        verify(candidate)
    assert git('rev-parse','HEAD') == candidate
    assert not git('status','--porcelain')

"""Portable defaults and isolated optional examples."""
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/crea'))
from testing import schemas
from testing.common import contract


def read(name):
    return json.loads((ROOT / name).read_text(encoding='utf8'))


def test_unconfigured_distribution_has_no_customer_bindings():
    config = read('docs/proyecto.json')
    if config['project']['setup_complete']:
        # This invariant applies to the distribution, not a configured installation.
        import pytest
        pytest.skip('Configured installation')
    assert config['project']['repository']['provider'] == 'unconfigured'
    assert config['project']['repository']['url'] is None
    assert not config['databricks']['enabled']
    for key in ('workspace_host', 'profile', 'warehouse_id', 'catalog', 'schema'):
        assert config['databricks'][key] is None
    assert not any(v for k, v in config['validation'].items() if k.startswith('medallion_'))
    assert not config['rules']['enabled']
    policy = read(config['validation']['testing']['policy_path'])
    assert not policy['setup_complete']
    assert not policy['checks']


def test_optional_examples_are_valid_but_not_approved():
    policy = schemas.validate('policy', read('docs/plantillas/policy-medallion.example.json'))
    execution = schemas.validate('execution', read('docs/plantillas/execution-medallion.example.json'))
    contract.validate_policy(policy)
    assert not policy['setup_complete']
    assert execution['reviewed_policy_digest'] is None
    assert set(execution['checks']) == {row['id'] for row in policy['checks']}

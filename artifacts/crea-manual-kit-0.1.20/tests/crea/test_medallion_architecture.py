import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts' / 'crea'))

from testing import medallion, workflow


RAW = 'notebooks_databricks/business_layer/bi_demo/silver_raw/30_silver_raw_demo_trv_nb.py'
BUSINESS = 'notebooks_databricks/business_layer/bi_demo/silver_business/30_silver_business_demo_trv_nb.py'
ORCHESTRATOR = 'notebooks_databricks/business_layer/bi_demo/silver_raw/30_silver_demo_trv_orch.py'
JOB = 'jobs_databricks/JOB_30_Orch_BI_DEMO.json'
GOLD = 'notebooks_databricks/business_layer/bi_demo/gold/40_gold_fct_demo_trv_nb.py'
SHARED = 'notebooks_databricks/business_layer/bi_other/shared/ddl.py'
DIMENSION = 'notebooks_databricks/business_layer/conformed/conf_dim/40_gold_dim_demo_trv_nb.py'


def silver():
    return {'artifacts': [
        {'path': RAW, 'role': 'silver_raw', 'depends_on': []},
        {'path': BUSINESS, 'role': 'silver_business', 'depends_on': [RAW]},
        {'path': ORCHESTRATOR, 'role': 'silver_orchestrator', 'depends_on': [RAW, BUSINESS]},
        {'path': JOB, 'role': 'job', 'depends_on': [ORCHESTRATOR]},
    ]}


@pytest.fixture
def tmp_path():
    with TemporaryDirectory() as temp:
        yield Path(temp)


def test_silver_plan_rejects_business_in_raw_and_missing_approved_paths(tmp_path):
    medallion.check_architecture(tmp_path, silver(), [RAW, BUSINESS, ORCHESTRATOR, JOB], implemented=False)
    wrong = silver()
    wrong['artifacts'][1]['role'] = 'silver_raw'
    with pytest.raises(ValueError, match='ROLE_PATH'):
        medallion.check_architecture(tmp_path, wrong, [RAW, BUSINESS, ORCHESTRATOR, JOB], implemented=False)
    wrong = silver()
    wrong['artifacts'][2]['depends_on'] = [BUSINESS, RAW]
    with pytest.raises(ValueError, match='SILVER_CHAIN'):
        medallion.check_architecture(tmp_path, wrong, [RAW, BUSINESS, ORCHESTRATOR, JOB], implemented=False)
    with pytest.raises(ValueError, match='SCOPE'):
        medallion.check_architecture(tmp_path, silver(), [RAW.replace('demo_trv_nb', 'extra_trv_nb'), JOB], implemented=False)
    wrong = silver()
    wrong['artifacts'][0]['depends_on'] = [BUSINESS]
    with pytest.raises(ValueError, match='SILVER_RAW_DEPENDENCY'):
        medallion.check_architecture(tmp_path, wrong, [RAW, BUSINESS, ORCHESTRATOR, JOB], implemented=False)


def test_gold_and_shared_require_an_inventory(tmp_path):
    assert medallion.architecture_paths([GOLD, SHARED, DIMENSION]) == {GOLD, SHARED, DIMENSION}
    inventory = {'artifacts': [
        {'path': GOLD, 'role': 'gold', 'depends_on': [SHARED, DIMENSION]},
        {'path': SHARED, 'role': 'shared_module', 'depends_on': []},
        {'path': DIMENSION, 'role': 'dimension', 'depends_on': []},
    ]}
    medallion.check_architecture(tmp_path, inventory, [SHARED], implemented=False)
    with pytest.raises(ValueError, match='DEPENDENCY_MISSING'):
        medallion.check_architecture(tmp_path, {'artifacts': inventory['artifacts'][:1]}, [GOLD], implemented=False)


def test_required_matrix_criteria_cannot_disappear_from_the_plan():
    rows = [{'method': 'check', 'criterion_id': 'MEDALLION-UNIT-types'},
            {'method': 'review', 'criterion_id': 'STYLE'},
            {'method': 'not_applicable', 'criterion_id': 'JOBS'}]
    policy = {'checks': [{'id': 'unit-types', 'criteria': ['MEDALLION-UNIT-types']}]}
    plan = {'selected': [{'check_id': 'unit-types'}], 'required_criteria': []}
    with pytest.raises(ValueError, match='MEDALLION_VALIDATION_CHECK_MISSING.*MEDALLION-UNIT-types'):
        medallion.check_validation_plan(rows, plan, policy)
    plan['required_criteria'] = ['MEDALLION-UNIT-types']
    medallion.check_validation_plan(rows, plan, policy)


def test_silver_job_cannot_call_a_transform_directly(tmp_path):
    for path in (RAW, BUSINESS, ORCHESTRATOR, JOB):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('', encoding='utf-8')
    (tmp_path / ORCHESTRATOR).write_text(
        '# MAGIC %run ./30_silver_raw_demo_trv_nb\n# MAGIC %run ../silver_business/30_silver_business_demo_trv_nb\n',
        encoding='utf-8',
    )
    job = tmp_path / JOB
    for target in (BUSINESS, ORCHESTRATOR):
        job.write_text(json.dumps({'tasks': [{'notebook_task': {'notebook_path': '/Workspace/live/' + target[:-3]}}]}),
                       encoding='utf-8')
        if target == BUSINESS:
            with pytest.raises(ValueError, match='JOB_TARGET'):
                medallion.check_architecture(tmp_path, silver(), [JOB], implemented=True)
        else:
            medallion.check_architecture(tmp_path, silver(), [JOB], implemented=True)
    orchestrator = tmp_path / ORCHESTRATOR
    lines = orchestrator.read_text(encoding='utf-8').splitlines()
    for content in ('', '\n'.join(reversed(lines))):
        orchestrator.write_text(content, encoding='utf-8')
        with pytest.raises(ValueError, match='SILVER_SOURCE'):
            medallion.check_architecture(tmp_path, silver(), [JOB], implemented=True)


def test_quality_handoff_rejects_placeholder_and_accepts_pending_human_validation():
    template = Path(__file__).resolve().parents[2] / 'docs/plantillas/entrega-calidad.md'
    incomplete = template.read_text(encoding='utf-8')
    with pytest.raises(ValueError, match='QUALITY_SCENARIOS'):
        medallion.check_quality(incomplete)
    body = '\n'.join(line for line in incomplete.splitlines() if not line.startswith('| QA-01'))
    body = body.replace('|---|---|---|---|---|---|---|---|',
                        '|---|---|---|---|---|---|---|---|\n'
                        '| QA-01 | CA01 | Alta | Fixture | Ejecutar job | Dos filas | ID de corrida | Pendiente de Calidad |')
    assert medallion.check_quality(body) == {'QA-01'}
    with pytest.raises(ValueError, match='QUALITY_SCENARIOS'):
        medallion.check_quality(body.replace('| Pendiente de Calidad |', '| passed |'))


def test_medallion_runner_rejects_remote_catalog_before_execution(tmp_path):
    root = Path(__file__).resolve().parents[2]
    config = tmp_path / 'docs' / 'proyecto.json'
    config.parent.mkdir()
    config.write_text(json.dumps({'validation': {'local_tests_with_quality_handoff': True}}), encoding='utf-8')
    policy = json.loads((root / 'docs/plantillas/policy-medallion.example.json').read_text(encoding='utf-8'))
    policy['checks'][0]['effect'] = 'remote_read'
    catalog = tmp_path / 'policy.json'
    catalog.write_text(json.dumps(policy), encoding='utf-8')
    settings = json.loads((root / 'docs/plantillas/execution-medallion.example.json').read_text(encoding='utf-8'))
    settings.pop('local_environment_path')
    execution = tmp_path / 'execution.json'
    execution.write_text(json.dumps(settings), encoding='utf-8')
    with pytest.raises(ValueError, match='MEDALLION_TEST_POLICY_MUST_BE_LOCAL'):
        workflow.load(catalog, execution, tmp_path)

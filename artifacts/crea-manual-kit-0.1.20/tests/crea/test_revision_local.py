import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from unittest.mock import patch

import pytest

KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / 'scripts/crea'))
from testing import advisory


def test_sast_reports_only_safe_fields_and_separates_errors():
    change = {'path': 'src/parser.py', 'status': 'M'}
    targets, omitted = advisory.sast_targets(
        [change, {'path': 'src/other.py', 'status': 'M'}, {'path': 'src/old.py', 'status': 'D'}],
        {'src/parser.py', 'src/old.py'},
    )
    assert targets == ['src/parser.py']
    assert {row['path'] for row in omitted} == {'src/other.py', 'src/old.py'}
    raw = {'errors': [], 'results': [
        {'path': 'src/parser.py', 'check_id': 'medallion.secret', 'start': {'line': 3},
         'extra': {'severity': 'WARNING', 'lines': 'captured secret value'}},
    ]}
    findings = advisory.scan_findings(raw, targets)
    assert findings == [{'path': 'src/parser.py', 'rule_id': 'medallion.secret', 'line': 3, 'severity': 'WARNING'}]
    with pytest.raises(ValueError, match='SAST_TOOL_OUTPUT_ERROR'):
        advisory.scan_findings({'results': [], 'errors': [{'message': 'parse error'}]}, targets)


def test_mutation_real_baseline_kills_only_the_expected_assertion_and_preserves_source():
    with TemporaryDirectory() as name:
        root = Path(name)
        source = root / 'rules.py'
        source.write_text('def accepts(value):\n    return value >= 3\n', encoding='utf-8')
        test = root / 'tests/hu/demo/test_rules.py'
        test.parent.mkdir(parents=True)
        test.write_text('from rules import accepts\n\ndef test_limit():\n    assert accepts(3), "inclusive limit"\n',
                        encoding='utf-8')
        copies = ['rules.py', test.relative_to(root).as_posix()]
        common = {'path': 'rules.py', 'criterion': 'MEDALLION-UNIT-LIMIT', 'before': 'value >= 3',
                  'nodeid': copies[1] + '::test_limit', 'expected_failure': 'inclusive limit'}
        result = advisory.run_mutations(root, sys.executable, copies, [
            {**common, 'id': 'boundary', 'after': 'value > 3',
             'public_change': 'Excluye el límite inferior.'},
            {**common, 'id': 'equivalent', 'after': 'value >= 2'},
        ])
        assert result['status'] == 'completed'
        assert [row['status'] for row in result['mutants']] == ['killed', 'survived']
        assert [row['line'] for row in result['mutants']] == [2, 2]
        boundary = result['mutants'][0]
        assert boundary['public_change'] == 'Excluye el límite inferior.'
        assert boundary['nodeid'] == common['nodeid']
        assert boundary['expected_failure'] == 'inclusive limit'
        assert {'before', 'after'}.isdisjoint(boundary)
        assert source.read_text(encoding='utf-8').endswith('value >= 3\n')
        test.write_text('def test_limit():\n    assert False, "baseline"\n', encoding='utf-8')
        failed = advisory.run_mutations(root, sys.executable, copies, [{**common, 'id': 'boundary', 'after': 'value > 3'}])
        assert failed['status'] == 'not_run'
        assert failed['reason'] == 'BASELINE_FAILED'
        assert failed['mutants'][0]['nodeid'] == common['nodeid']


def test_mutation_rejects_undeclared_node_and_dependencies():
    path = 'tests/hu/demo/test_rules.py'
    check = {'id': 'medallion-unit-demo', 'criteria': ['MEDALLION-UNIT-LIMIT'], 'inputs': ['src/rules.py', path],
             'argv': [path + '::test_limit']}
    selection = {'files': ['src/rules.py', path], 'mutants': [{
        'id': 'limit', 'path': 'src/rules.py', 'criterion': 'MEDALLION-UNIT-LIMIT', 'before': 'value >= 3',
        'after': 'value > 3', 'nodeid': path + '::test_limit', 'expected_failure': 'inclusive limit',
    }]}
    advisory.validate_mutation(selection, [check], {'src/rules.py'})
    with pytest.raises(ValueError, match='MUTATION_SCOPE'):
        advisory.validate_mutation({**selection, 'files': selection['files'] + ['.env']}, [check], {'src/rules.py'})
    with pytest.raises(ValueError, match='MUTATION_SCOPE'):
        advisory.validate_mutation(selection, [check], set())


def test_sast_unavailable_is_informative():
    with patch.object(advisory, 'scanner_installed', return_value=False):
        report = advisory.run_sast(KIT, sys.executable, ['scripts/crea/run_pytest.py'], [])
    assert report['status'] == 'not_run'
    assert report['reason'] == 'SEMGREP_NOT_INSTALLED'

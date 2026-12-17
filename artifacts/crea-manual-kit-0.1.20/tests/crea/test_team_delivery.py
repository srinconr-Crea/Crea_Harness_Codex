"""Entrega de equipo: refs y alcance Git reales, sin servicio remoto."""
import copy
import json
from pathlib import Path
import sys
import unittest

import test_testing_adapters as legacy
from testing.common import KIT, read, file_hash

try:
    import entrega
except ImportError:
    entrega = None


class TeamDeliveryTests(unittest.TestCase):
    setUp = legacy.AdaptersTests.setUp
    cleanup = legacy.AdaptersTests.cleanup
    write = legacy.AdaptersTests.write
    git = legacy.AdaptersTests.git
    init_git = legacy.AdaptersTests.init_git

    def config(self):
        value = read(KIT / 'docs/proyecto.json')
        value['project']['base_branch'] = 'fixture-base'
        return value

    def test_medallion_candidates_match_reviewed_changes_and_reject_leaks(self):
        self.init_git()
        product_path = 'notebooks_databricks/business_layer/bi_test/shared/table_ddl.py'
        setup_path = 'openspec/changes/archive/hu/proposal.md'
        self.write(product_path, 'original')
        self.git('add', '--', product_path)
        self.git('commit', '-m', 'product baseline')
        product_target = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/example/product', product_target)
        self.git('switch', '-c', 'fixture-setup')
        self.git('rm', '--', product_path)
        self.git('commit', '-m', 'setup baseline')
        setup_target = self.git('rev-parse', 'HEAD')
        self.git('checkout', '--detach', product_target)
        self.git('merge', '--no-ff', '--no-commit', setup_target)
        self.git('restore', '--source=' + product_target, '--staged', '--worktree', '--', product_path)
        self.git('commit', '--allow-empty', '-m', 'combined baseline')
        baseline = self.git('rev-parse', 'HEAD')
        self.write(product_path, 'reviewed product')
        self.write(setup_path, 'reviewed setup')
        self.git('add', '--', product_path, setup_path)
        self.git('commit', '-m', 'reviewed HU')
        reviewed = self.git('rev-parse', 'HEAD')

        self.git('checkout', '--detach', product_target)
        self.git('restore', '--source=' + reviewed, '--staged', '--worktree', '--', product_path)
        self.git('commit', '-m', 'publish product')
        product = self.git('rev-parse', 'HEAD')
        self.git('checkout', '--detach', setup_target)
        self.git('restore', '--source=' + reviewed, '--staged', '--worktree', '--', setup_path)
        self.git('commit', '-m', 'publish setup')
        setup = self.git('rev-parse', 'HEAD')

        project = self.config()
        project['project']['base_branch'] = 'example/product'
        def check(target, candidate, kind, paths):
            return entrega.verify_medallion_candidate(
                self.root, baseline, reviewed, target, candidate, kind, paths, project=project)

        self.assertEqual([product_path], check(product_target, product, 'product', [product_path])['paths'])
        self.assertEqual([setup_path], check(setup_target, setup, 'setup', [setup_path])['paths'])
        public_dir = 'docs/hu/demo/evidencia-publicada/attempt-2'
        report_paths = [f'{public_dir}/{name}' for name in ('README.md', 'gate.json', 'resultados.json')]
        for path in report_paths:
            self.write(path, 'report')
        self.git('add', '--', *report_paths)
        self.git('commit', '-m', 'publish reviewed evidence')
        publication = self.git('rev-parse', 'HEAD')
        from hashlib import sha256
        reports = {'status': 'exported', 'path': public_dir, 'files': [
            {'path': path, 'sha256': sha256(b'report').hexdigest()} for path in report_paths
        ]}
        verified = entrega.verify_medallion_candidate(
            self.root, baseline, reviewed, setup_target, publication, 'setup', [setup_path], reports)
        self.assertCountEqual([setup_path, *report_paths], verified['paths'])
        reports['files'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'MEDALLION_SETUP_EVIDENCE_DIFFERS'):
            entrega.verify_medallion_candidate(
                self.root, baseline, reviewed, setup_target, publication, 'setup', [setup_path], reports)
        self.git('checkout', '--detach', setup)
        with self.assertRaisesRegex(ValueError, 'MEDALLION_CANDIDATE_NOT_BASED_ON_TARGET'):
            check(setup_target, product, 'setup', [setup_path])
        self.git('restore', '--source=' + reviewed, '--staged', '--worktree', '--', product_path)
        self.git('commit', '-m', 'leak product into setup')
        with self.assertRaisesRegex(ValueError, 'MEDALLION_CANDIDATE_PATHS_DIFFER'):
            check(setup_target, 'HEAD', 'setup', [setup_path])
        with self.assertRaisesRegex(ValueError, 'MEDALLION_PUBLICATION_PATH_NOT_ALLOWED'):
            check(setup_target, 'HEAD', 'setup', [setup_path, product_path])
        self.git('checkout', '--detach', setup)
        self.write(setup_path, 'unreviewed change')
        self.git('add', '--', setup_path)
        self.git('commit', '-m', 'unreviewed setup content')
        with self.assertRaisesRegex(ValueError, 'MEDALLION_CANDIDATE_CONTENT_DIFFERS'):
            check(setup_target, 'HEAD', 'setup', [setup_path])

    def test_independent_target_and_legacy_fallback(self):
        self.assertIsNotNone(entrega, 'Delivery resolver is missing')
        p = self.config()
        p['delivery'].pop('pr_target_branch', None)
        self.assertEqual(entrega.resolve(p)['target_branch'], 'fixture-base')
        p['delivery']['pr_target_branch'] = 'quality'
        self.assertEqual(entrega.resolve(p)['target_branch'], 'quality')
        self.assertEqual(entrega.resolve(p)['base_branch'], 'fixture-base')
        p['delivery']['pr_target_branch'] = None
        self.assertEqual(entrega.resolve(p)['target_branch'], 'fixture-base')

    def test_invalid_target_does_not_silently_fall_back(self):
        p=self.config()
        for value in ['',False,4,'bad..branch','--option']:
            p['delivery']['pr_target_branch']=value
            with self.subTest(value=value),self.assertRaises(ValueError):entrega.resolve(p)

    def test_equivalent_azure_remote_forms_and_nested_remote_name(self):
        expected=('azure','org','proj','repo')
        for value in ['https://dev.azure.com/org/proj/_git/repo','https://org@dev.azure.com/org/proj/_git/repo',
                      'https://org.visualstudio.com/proj/_git/repo','git@ssh.dev.azure.com:v3/org/proj/repo']:
            with self.subTest(value=value):self.assertEqual(entrega.repository_key(value),expected)
        p=self.config();p['delivery']['remote']='team/origin'
        self.assertEqual(entrega.resolve(p)['remote'],'team/origin')

    def test_protected_and_invalid_feature_names_are_rejected(self):
        self.assertIsNotNone(entrega)
        p = self.config(); p['delivery']['pr_target_branch'] = 'quality'
        for name in ['quality', 'test', 'fixture-base', 'main', '../bad', '-option', 'feature/x\nother']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                entrega.validate_feature(p, name)
        self.assertEqual(entrega.validate_feature(p, 'feature/sample-001'), 'feature/sample-001')

    def test_inherited_work_is_not_attributed_to_story(self):
        self.assertIsNotNone(entrega)
        base = self.init_git(); self.git('branch', 'quality')
        self.write('sprint.txt', 'outside this story\n')
        self.git('add', '--', 'sprint.txt'); self.git('commit', '-m', 'sprint work')
        birth = self.git('rev-parse', 'HEAD')
        self.git('switch', '-c', 'feature/sample-002')
        self.write('story.txt', 'own story\n')
        self.git('add', '--', 'story.txt'); self.git('commit', '-m', 'own story')
        result = entrega.ranges(self.root, birth, 'HEAD', base)
        self.assertEqual([r['path'] for r in result['story_changes']], ['story.txt'])
        self.assertEqual([r['path'] for r in result['inherited_changes']], ['sprint.txt'])
        self.assertEqual(len(result['inherited_commits']), 1)

    def test_local_check_preserves_checkout_and_detects_wrong_branch(self):
        self.assertIsNotNone(entrega)
        base = self.init_git(); self.git('switch', '-c', 'feature/sample-001')
        p = self.config()
        p['delivery']['pr_target_branch'] = 'quality'
        self.git('remote', 'add', 'origin', str(self.root / 'not-contacted.git'))
        p['project']['repository']['url'] = str(self.root / 'not-contacted.git')
        before = self.git('status', '--porcelain=v1')
        result = entrega.inspect_local(self.root, p, 'feature/sample-002')
        self.assertIn('CURRENT_BRANCH_MISMATCH', result['issues'])
        self.assertEqual(before, self.git('status', '--porcelain=v1'))
        self.assertEqual(base, self.git('rev-parse', 'HEAD'))

    def test_independent_target_requires_verified_scope_even_without_compatibility(self):
        self.assertTrue(hasattr(entrega,'check_scope'),'Delivery scope consumer is missing')
        q=self.init_git();self.git('branch','quality')
        self.write('sprint.txt','previous sprint work\n');self.git('add','--','sprint.txt');self.git('commit','-m','sprint')
        birth=self.git('rev-parse','HEAD');self.git('switch','-c','feature/sample-002')
        self.write('own.txt','story\n');self.git('add','--','own.txt');self.git('commit','-m','story')
        p=self.config();p['delivery']['pr_target_branch']='quality';p['delivery']['compatibility']={'enabled':False}
        p['project']['repository']['url']=str(self.root)
        self.git('remote','add','origin',str(self.root))
        h={'identity':{'change':'sample-002'},'scope':{'git_delivery':{'base_branch':'fixture-base',
            'source_branch':'feature/sample-002','remote':'origin','branch_start_sha':birth}},'evidence':{}}
        missing=entrega.check_scope(self.root,p,h)
        self.assertIn('DELIVERY_SCOPE_SNAPSHOT_REQUIRED',missing['issues'])
        snap={'schema_version':'1.0','kind':'git_target_snapshot','change':'sample-002','attempt':'1',
              'repository':list(entrega.repository_key(str(self.root))),'remote':'origin','base_branch':'fixture-base',
              'target_branch':'quality','target_sha':q,'status':'verified','objects_available':True,
              'observed_at':'2026-11-10T12:00:00Z','git_version':'git version fixture','limits':[]}
        name='docs/hu/sample-002/compatibilidad/attempt-1/target.json';self.write(name,json.dumps(snap))
        h['evidence']['target_snapshot']={'path':name,'sha256':file_hash(self.root/name)}
        before=entrega.check_scope(self.root,p,h)
        self.assertIn('INHERITED_DELIVERY_SCOPE_REQUIRES_DECISION',before['issues'])
        h['scope']['git_delivery']['approved_inherited_commits']=before['ranges']['inherited_commits']
        self.assertEqual(entrega.check_scope(self.root,p,h)['issues'],[])

    def test_push_target_rechecks_the_actual_single_push_url(self):
        p = self.config()
        approved = 'https://dev.azure.com/org/project/_git/repo'
        alias = 'https://org.visualstudio.com/project/_git/repo'
        p['project']['repository']['url'] = approved
        self.init_git()
        self.git('remote', 'add', 'origin', approved)
        self.assertEqual(entrega.push_target(self.root, p)['push_url'], approved)
        self.git('config', 'remote.origin.pushurl', alias)
        with self.assertRaisesRegex(ValueError, '^PUSH_URL_CHANGED$'):
            entrega.verify_push_target(self.root, p, approved)
        self.git('config', '--add', 'remote.origin.pushurl', approved)
        with self.assertRaisesRegex(ValueError, '^PUSH_URL_NOT_UNIQUE$'):
            entrega.push_target(self.root, p)
        self.git('config', '--replace-all', 'remote.origin.pushurl', 'https://dev.azure.com/other/project/_git/repo')
        with self.assertRaisesRegex(ValueError, '^PUSH_REPOSITORY_IDENTITY_MISMATCH$'):
            entrega.push_target(self.root, p)

    def test_guarded_push_leaves_changed_destination_empty(self):
        from unittest.mock import patch
        import transiciones

        self.init_git()
        branch = 'feature/usuario/proceso'
        self.git('switch', '-c', branch)
        head = self.git('rev-parse', 'HEAD')
        p = self.config()
        approved = (self.root / 'approved.git').as_posix()
        other = (self.root / 'other.git').as_posix()
        self.git('init', '--bare', approved)
        self.git('init', '--bare', other)
        p['project']['repository']['url'] = approved
        self.git('remote', 'add', 'origin', approved)
        name = 'docs/hu/sample-001/handoffs/entrega-1.json'
        handoff = {'evidence': {'delivery': {
            'repository': approved, 'source_branch': branch,
            'push_url': entrega.push_target(self.root, p)['push_url'], 'head_sha': head}}}
        self.write(name, json.dumps(handoff))
        passed_gate = {'check_status': 'completed', 'exit_code': 0, 'existing_constraints': []}

        def change_destination_during_check(*args, **kwargs):
            self.git('config', 'remote.origin.pushurl', other)
            return passed_gate

        with patch.object(transiciones, 'validate_handoff', return_value=handoff), patch.object(
            transiciones, 'check', side_effect=change_destination_during_check, return_value=passed_gate
        ) as check:
            with self.assertRaisesRegex(ValueError, '^PUSH_REPOSITORY_IDENTITY_MISMATCH$'):
                entrega.push(self.root, p, name)
            self.assertEqual(self.git('--git-dir', other, 'for-each-ref'), '')
            self.assertEqual(self.git('--git-dir', approved, 'for-each-ref'), '')
            self.git('config', '--unset', 'remote.origin.pushurl')
            check.side_effect = None
            receipt = entrega.push(self.root, p, name)
        self.assertEqual(receipt['head_sha'], head)
        self.assertEqual(self.git('--git-dir', approved, 'rev-parse', 'refs/heads/' + branch), head)


if __name__ == '__main__':
    unittest.main()



class SetupEvidenceTests(unittest.TestCase):
    def test_attempt_uses_reviewed_handoff_and_excludes_other_diagnostics(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from testing.common import digest

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, target = root / "source", root / "target"
            target.mkdir()
            change = "demo"
            plan_id, candidate = "a" * 64, "b" * 64
            plan = {"plan_id": plan_id, "candidate_digest": candidate,
                    "provenance": {"execution_resolution": {"change": change, "attempt": "2"}}}
            evidence = "docs/hu/demo/pruebas/attempt-2"
            junit = b'<testsuite hostname="local-user"><testcase classname="test_suite" name="test_a[secret]" time="0.1"><system-out>private data</system-out></testcase></testsuite>'

            def put(path, contents):
                file = source / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(contents if isinstance(contents, bytes) else json.dumps(contents).encode())
                return {"path": path, "sha256": file_hash(file)}

            junit_ref = put(f"{evidence}/junit-unit.xml", junit)
            results = {"schema_version": "1.0", "plan_id": plan_id, "candidate_digest": candidate,
                       "records": [{"check_id": "unit", "status": "passed", "executed": 1,
                                    "collected": 1, "failed": 0, "skipped": 0, "assertions": {},
                                    "evidence": [junit_ref], "authorization_ref": {"path": "private"}}]}
            handoff = {"identity": {"change": change}, "result": {"status": "passed"},
                       "scope": {"candidate_digest": candidate},
                       "evidence": {"tests": {"plan": put(f"{evidence}/plan.json", plan),
                                              "results": put(f"{evidence}/resultados.json", results)}}}
            sast = {"schema_version": "1.0", "plan_id": plan_id, "candidate_digest": candidate,
                    "mode": "informative", "technique": "sast", "status": "clean",
                    "targets": [], "omitted": [], "findings": []}
            put(".crea/diagnosticos/demo/attempt-2/sast.json", {**sast, "report_digest": digest(sast)})
            mutation = {**sast, "technique": "mutation", "candidate_digest": "c" * 64}
            put(".crea/diagnosticos/demo/attempt-2/mutation.json", {**mutation, "report_digest": digest(mutation)})
            put("docs/hu/demo/pruebas/attempt-3/plan.json", {**plan, "plan_id": "c" * 64})
            project = {"validation": {"local_tests_with_quality_handoff": True,
                       "testing":{"policy_path": "policy.json", "execution_path": "execution.json"}}}
            with patch("testing.workflow.gate", return_value={"plan_id": plan_id, "status": "passed", "blockers": []}):
                manifest = entrega.export_setup_evidence(source, target, project, handoff)
                self.assertEqual(manifest, entrega.export_setup_evidence(source, target, project, handoff))
            output = target / "docs/hu/demo/evidencia-publicada/attempt-2"
            self.assertTrue((output / "sast.json").is_file())
            self.assertFalse((output / "mutation.json").exists())
            self.assertFalse((target / "docs/hu/demo/evidencia-publicada/attempt-3").exists())
            self.assertIn("no tiene informe de mutación verificable", (output / "README.md").read_text(encoding="utf-8"))
            published = (output / "junit-unit.xml").read_text(encoding="utf-8")
            self.assertNotIn("private data", published)
            self.assertNotIn("secret", published)
            self.assertNotIn("local-user", published)
            self.assertNotIn("authorization_ref", (output / "resultados.json").read_text(encoding="utf-8"))
            other_target = root / "other-target"
            other_target.mkdir()
            mutation = {**mutation, "candidate_digest": candidate, "status": "completed",
                        "baseline": "passed", "mutants": [{"id": "one", "path": "mod.py",
                              "criterion": "CA01", "status": "killed",
                              "public_change": "Invierte el orden del límite.",
                              "nodeid": "tests/demo/test_rule.py::test_limit[private-parameter]",
                              "expected_failure": "El límite debe aceptarse.",
                              "before": "private-source-fragment"}]}
            put(".crea/diagnosticos/demo/attempt-2/mutation.json", {**mutation, "report_digest": digest(mutation)})
            with patch("testing.workflow.gate", return_value={"plan_id": plan_id, "status": "passed", "blockers": []}):
                entrega.export_setup_evidence(source, other_target, project, handoff)
                public_dir = other_target / manifest["path"]
                mutant = read(public_dir / "mutation.json")["mutants"][0]
                self.assertEqual("killed", mutant["status"])
                self.assertEqual("tests/demo/test_rule.py::test_limit", mutant["nodeid"])
                self.assertNotIn("before", mutant)
                markdown = (public_dir / "README.md").read_text(encoding="utf-8")
                self.assertIn("Invierte el orden del límite.", markdown)
                self.assertNotIn("private-parameter", markdown)
                self.assertNotIn("private-source-fragment", markdown)
                with self.assertRaisesRegex(ValueError, "PUBLIC_EVIDENCE_ALREADY_EXISTS_WITH_DIFFERENT_CONTENT"):
                    entrega.export_setup_evidence(source, target, project, handoff)
            with patch("testing.workflow.gate", return_value={"plan_id": plan_id, "status": "blocked", "blockers": ["stale"]}):
                with self.assertRaisesRegex(ValueError, "CURRENT_LOCAL_GATE_REQUIRED"):
                    entrega.export_setup_evidence(source, target, project, handoff)


    def test_summary_locates_legacy_cases_and_explains_diagnostics(self):
        from testing.evidence_summary import collect_cases, render_summary
        inventory = {"items": [
            {"path": "tests/test_flow.py", "nodeid": "tests/test_flow.py::TestFlow::test_vigencia[privado]",
             "deselected": False, "phases": {"setup": "passed", "call": "passed"}},
            {"path": "tests/test_flow.py", "nodeid": "tests/test_flow.py::TestFlow::test_repair",
             "deselected": False, "phases": {"setup": "failed"}, "line": 19},
        ]}
        def source(path):
            self.assertEqual("tests/test_flow.py", path)
            return (
                'class TestFlow:\n    def test_vigencia(self):\n'
                '        """Resumen: Verifica la caducidad de la confirmación.\n\n'
                '        Cómo se prueba: Fija la hora y comprueba el rechazo al vencer.\n'
                '        """\n'
            )

        cases = collect_cases(inventory, source)
        self.assertEqual([2, 19], [case["line"] for case in cases])
        reports = {
            "sast": {"status": "findings", "targets": ["flow.py"], "omitted": [],
                     "findings": [{"rule_id": "python.rule", "severity": "ERROR", "path": "flow.py", "line": 17}]},
            "mutation": {"status": "completed", "baseline": "passed",
                         "mutants": [{"id": "limite", "criterion": "CA01", "path": "flow.py",
                                      "line": 42, "status": "killed",
                                      "public_change": "Excluye el borde inclusivo.",
                                      "nodeid": "tests/test_flow.py::TestFlow::test_vigencia",
                                      "expected_failure": "El borde debe aceptarse."}]},
        }
        md = render_summary("4", {"plan_id": "a", "candidate_digest": "b"},
                            {"status": "passed"}, [{"check_id": "unit", "executed": 2,
                             "failed": 1, "skipped": 0, "junit": "junit-unit.xml", "cases": cases}], reports)
        for expected in ("## Resultado general", "## Pruebas por caso", "## Hallazgos de SAST",
                         "## Mutaciones", "tests/test_flow.py:2", "tests/test_flow.py:19",
                         "Verifica la caducidad de la confirmación.", "Error en preparación",
                         "flow.py:17", "flow.py:42", "La prueba detectó la mutación"):
            self.assertIn(expected, md)
        self.assertNotIn("privado", md)
        self.assertIn("| Prueba | Qué comprueba | Cómo se prueba | Resultado |", md)
        self.assertIn("Fija la hora y comprueba el rechazo al vencer. | Aprobada", md)
        self.assertIn("Método sin documentar. | Error en preparación", md)
        self.assertIn("| Mutación | Cómo se prueba | Resultado |", md)
        self.assertIn("Excluye el borde inclusivo.", md)
        self.assertIn("tests/test_flow.py::TestFlow::test_vigencia", md)
        self.assertIn("El borde debe aceptarse.", md)
        self.assertIn("| Hallazgo | Severidad | Archivo y línea |", md)

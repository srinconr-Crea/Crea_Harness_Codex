"""Entrada local explícita al pytest preparado; no instala herramientas."""
import json
import os
import sys
from pathlib import Path
from uuid import uuid4


def local_unit_only(event, _args):
    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system', 'os.exec', 'os.spawn'):
        raise PermissionError('MEDALLION_UNIT_LOCAL_ONLY')

if __name__ == '__main__':
    arguments = sys.argv[1:]
    if '--medallion-unit-local' in arguments:
        arguments.remove('--medallion-unit-local')
        sys.addaudithook(local_unit_only)
    checkout_temp = os.environ.get('CREA_CHECKOUT_TEMP')
    if checkout_temp and not any(arg == '--basetemp' or arg.startswith('--basetemp=') for arg in arguments):
        root = (Path.cwd() / '.crea/tmp').resolve()
        if Path(checkout_temp) != root or not root.is_relative_to(Path.cwd().resolve()):
            raise ValueError('CHECKOUT_TEMP_DIRECTORY_REQUIRED')
        # Avoid pytest's longer per-user temp hierarchy and isolate concurrent runs.
        arguments.append('--basetemp=' + str(root / ('p-' + uuid4().hex[:12])))
    # Read before pytest replaces fd 0 for output capture.
    plugins = []
    if os.environ.get('CREA_MEDALLION_SCOPE_STDIN') == '1':
        scope = json.load(sys.stdin)

        class MedallionScope:
            def pytest_configure(self, config):
                config._crea_medallion_scope = scope

        plugins.append(MedallionScope())
    import pytest

    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path.cwd().resolve())]
    raise SystemExit(pytest.main(['-p', 'testing.pytest_inventory', *arguments], plugins=plugins))

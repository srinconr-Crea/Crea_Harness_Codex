"""Entrada Python de validación estructural (sin red ni comandos de negocio)."""
import argparse
import json
from pathlib import Path
from testing.kit_validation import validate_kit


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    p.add_argument('--original', action='store_true')
    p.add_argument('--manifest', action='store_true', help='Verificar los hashes de la composición local del proyecto')
    args = p.parse_args()
    try:
        args.root = args.root.resolve()
        result = validate_kit(args.root, args.original)
        if args.manifest:
            from composicion import select
            from testing.common import read, file_hash, safe_path
            data = read(args.root / 'kit-manifest.json')
            groups = select(args.root)
            expected = set(groups['client_required'] + groups['distribution_only']) - {'kit-manifest.json'}
            if (len(expected) != len(data['files']) or expected != {f['path'] for f in data['files']}
                    or data['version'] != result['version']):
                raise ValueError('PROJECT_MANIFEST_INVENTORY_MISMATCH')
            for item in data['files']:
                path = safe_path(args.root, item['path'])
                if path.stat().st_size != item['bytes'] or file_hash(path) != item['sha256']:
                    raise ValueError('PROJECT_MANIFEST_CONTENT_MISMATCH: ' + item['path'])
            result['manifest_files'] = len(expected)
        print(json.dumps(result))
        return 0
    except (ValueError, KeyError, OSError, TypeError) as exc:
        print(json.dumps({'status': 'blocked', 'error': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

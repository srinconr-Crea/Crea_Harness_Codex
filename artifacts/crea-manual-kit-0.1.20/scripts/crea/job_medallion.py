"""Render o comprobación local del contrato de Jobs MEDALLION."""
import argparse
import json
from pathlib import Path
import re

TEMPLATE = Path(__file__).resolve().parents[2] / 'docs/plantillas/job-medallion.json'
TOKEN = re.compile(r'\{\{([A-Z_]+)\}\}')


def render(values):
    source = TEMPLATE.read_text(encoding='utf8')
    if set(values) - set(TOKEN.findall(source)) or any(
            not isinstance(v, str) or not v.strip() or '{' in v or '}' in v for v in values.values()):
        raise ValueError('MEDALLION_JOB_INVALID_VALUES')
    return json.loads(TOKEN.sub(lambda m: json.dumps(values[m[1]])[1:-1]
                                if m[1] in values else m[0], source))


def check(job):
    settings = job['settings']
    values = {}
    pending = {}
    def compare(pattern, actual, path):
        if type(pattern) is not type(actual):
            raise ValueError('MEDALLION_JOB_TYPE: ' + path)
        if isinstance(pattern, dict) and pattern.keys() == actual.keys():
            for k in pattern:
                compare(pattern[k], actual[k], path + '/' + k)
        elif isinstance(pattern, list) and len(pattern) == len(actual):
            for i, v in enumerate(pattern):
                compare(v, actual[i], path + '/' + str(i))
        elif isinstance(pattern, str) and TOKEN.search(pattern):
            parts = TOKEN.split(pattern)
            regex = ''.join(re.escape(v) if i % 2 == 0 else
                            (r'(.+)' if v == 'BASE_PATH' else r'([^/]+)') for i,v in enumerate(parts))
            match = re.fullmatch(regex, actual)
            if not match:
                raise ValueError('MEDALLION_JOB_FORMAT: ' + path)
            for key, value in zip(parts[1::2], match.groups()):
                if values.setdefault(key, value) != value or not value.strip():
                    raise ValueError('MEDALLION_JOB_INCONSISTENT: ' + key)
                if value == '{{' + key + '}}':
                    pending.setdefault(key, []).append(path)
                elif '{' in value or '}' in value:
                    raise ValueError('MEDALLION_JOB_UNKNOWN_PLACEHOLDER')
        elif pattern != actual:
            raise ValueError('MEDALLION_JOB_TEMPLATE: ' + path)
    compare(render({}), job, '')
    return {'pending': pending, 'ready': not pending}


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument('--check', type=Path)
    group.add_argument('--values', type=Path)
    args = cli.parse_args()
    data = json.loads((args.check or args.values).read_text(encoding='utf-8-sig'))
    print(json.dumps(check(data) if args.check else render(data), indent=2))

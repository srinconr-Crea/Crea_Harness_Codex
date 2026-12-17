"""Análisis de SQL literal de MEDALLION sin ejecutar Databricks ni Python de producto."""
import ast
import json
import re

from sqlglot import exp, parse
from sqlglot.dialects.databricks import Databricks
from sqlglot.errors import SqlglotError


SQL_MAGIC = re.compile(r'^%{1,2}sql(?:\s|$)', re.I)
METRIC_VIEW = re.compile(r'^\s*CREATE\b[\s\S]*?\bWITH\s+METRICS\b', re.I)


class QuietDatabricks(Databricks):
    class Parser(Databricks.Parser):
        def _warn_unsupported(self):
            # SQLGlot otherwise copies the source statement to the test log.
            pass


def check_sql(sql):
    """True si el dialecto analiza la sentencia. False si requiere revisión manual."""
    if METRIC_VIEW.match(sql) or '${' in sql:
        return False
    try:
        statements = [statement for statement in parse(sql, read=QuietDatabricks) if statement is not None]
    except SqlglotError:
        # Avoid including source literals from parse exceptions in reports.
        raise ValueError('MEDALLION_SQL_INVALID') from None
    return bool(statements) and not any(isinstance(statement, exp.Command) for statement in statements)


def python_sql(source):
    lines = source.splitlines()
    top = next((line.strip() for line in lines if line.strip()), '')
    if top.startswith(('%', '!')):
        return
    python = '\n'.join('' if line.startswith(('%', '!')) else line for line in lines)
    tree = ast.parse(python)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'sql':
            argument = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == 'sqlQuery'), None)
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                yield argument.value
            else:
                yield None


def sql_sources(path):
    source = path.read_text(encoding='utf-8-sig')
    if path.suffix == '.sql':
        for cell in re.split(r'^-- COMMAND ----------\s*$', source, flags=re.M):
            yield cell
        return
    if path.suffix == '.ipynb':
        contents = json.loads(source)
        language = contents.get('metadata', {}).get('language_info', {}).get('name', 'python').lower()
        cells = [''.join(cell['source']) for cell in contents['cells'] if cell.get('cell_type') == 'code']
    else:
        language = 'python'
        cells = re.split(r'^# COMMAND ----------\s*$', source, flags=re.M)
    for cell in cells:
        magic = '\n'.join(line.removeprefix('# MAGIC').removeprefix(' ') for line in cell.splitlines()
                          if line.startswith('# MAGIC'))
        for candidate in (magic.lstrip(), cell.lstrip()):
            if SQL_MAGIC.match(candidate):
                yield SQL_MAGIC.sub('', candidate, count=1)
                break
        else:
            if language == 'sql':
                yield cell
            elif language == 'python':
                yield from python_sql(cell)

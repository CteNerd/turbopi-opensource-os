"""Minimal JSON Schema (draft 2020-12 subset) validator for the board contract tests (S1-5).

Test-time only and stdlib only: the restricted test image carries no ``jsonschema``
package, and installing one needs owner approval. The schemas under ``schema/board/v1``
are standard draft 2020-12 documents; any conformant validator accepts them.

Only the keywords below are supported. Meeting any other keyword raises
``UnsupportedKeyword`` so a schema can never silently pass because a keyword was ignored.
"""
import json
import os
import re
from typing import Any, List
from urllib.parse import urldefrag, urljoin

ANNOTATION = {'$schema', '$id', '$comment', '$defs', 'title', 'description', 'default', 'examples'}
VALIDATING = {'$ref', 'type', 'const', 'enum', 'properties', 'required', 'additionalProperties', 'items',
              'minItems', 'maxItems', 'uniqueItems', 'minimum', 'maximum', 'minLength', 'maxLength',
              'pattern', 'oneOf', 'allOf', 'anyOf', 'not', 'if', 'then', 'else'}


class UnsupportedKeyword(Exception):
    pass


class SchemaStore:
    """Loads every schema file under ``root`` (vectors excluded) and resolves ``$ref`` by ``$id``."""

    def __init__(self, root: str):
        self.root = root
        self.docs = {}
        for dirpath, _dirs, files in os.walk(root):
            if 'vectors' in os.path.relpath(dirpath, root).split(os.sep):
                continue
            for name in sorted(files):
                if name.endswith('.json'):
                    with open(os.path.join(dirpath, name), encoding='utf-8') as fh:
                        doc = json.load(fh)
                    self.docs[doc['$id']] = doc

    def get(self, uri: str) -> dict:
        return self.docs[uri]

    def resolve(self, base: str, ref: str):
        url, frag = urldefrag(urljoin(base, ref))
        node = self.docs[url]
        for part in [p for p in frag.lstrip('/').split('/') if p]:
            node = node[part.replace('~1', '/').replace('~0', '~')]
        return url, node


def _is_type(value: Any, name: str) -> bool:
    if name == 'object':
        return isinstance(value, dict)
    if name == 'array':
        return isinstance(value, list)
    if name == 'string':
        return isinstance(value, str)
    if name == 'boolean':
        return isinstance(value, bool)
    if name == 'null':
        return value is None
    if name == 'integer':
        # Draft 2020-12: integer is defined by value, so 1.0 and 1e0 are integers.
        return (isinstance(value, int) and not isinstance(value, bool)) or \
            (isinstance(value, float) and value.is_integer())
    if name == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    raise UnsupportedKeyword(f'type {name}')


def _equal(a: Any, b: Any) -> bool:
    """JSON equality: numbers by value (1 == 1.0), booleans never equal numbers, deep for containers."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _unique(items: list) -> bool:
    return not any(_equal(items[i], items[j]) for i in range(len(items)) for j in range(i + 1, len(items)))


_SCHEMA_LIST = ('allOf', 'anyOf', 'oneOf')
_SCHEMA_ONE = ('not', 'if', 'then', 'else', 'items', 'additionalProperties')
_TYPES = {'object', 'array', 'string', 'boolean', 'null', 'integer', 'number'}


def lint(store: SchemaStore) -> List[str]:
    """Walk every schema node of every document, independent of any instance.

    Visits ``$defs``, ``properties``, ``items``, ``additionalProperties``, ``allOf``/``anyOf``/``oneOf``,
    ``not`` and every ``if``/``then``/``else`` branch. Reports unsupported keywords, unresolvable
    ``$ref`` and unknown ``type`` names.
    """
    problems: List[str] = []

    def walk(base: str, node: Any, path: str) -> None:
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            problems.append(f'{path}: schema is not an object')
            return
        for key in node:
            if key not in ANNOTATION and key not in VALIDATING:
                problems.append(f'{path}: unsupported keyword {key}')
        if '$ref' in node:
            try:
                store.resolve(base, node['$ref'])
            except (KeyError, ValueError, TypeError):
                problems.append(f'{path}: unresolvable $ref {node["$ref"]}')
        for t in (node['type'] if isinstance(node.get('type'), list) else [node.get('type')]):
            if t is not None and t not in _TYPES:
                problems.append(f'{path}: unknown type {t}')
        for name, sub in node.get('$defs', {}).items():
            walk(base, sub, f'{path}/$defs/{name}')
        for name, sub in node.get('properties', {}).items():
            walk(base, sub, f'{path}/properties/{name}')
        for key in _SCHEMA_LIST:
            for i, sub in enumerate(node.get(key, [])):
                walk(base, sub, f'{path}/{key}[{i}]')
        for key in _SCHEMA_ONE:
            if key in node:
                walk(base, node[key], f'{path}/{key}')

    for uri, doc in store.docs.items():
        walk(uri, doc, uri)
    return problems


def validate(store: SchemaStore, schema_id: str, instance: Any) -> List[str]:
    """Return a list of violation strings; empty means valid."""
    errors: List[str] = []
    _check(store, schema_id, store.get(schema_id), instance, '$', errors)
    return errors


def _sub(store, base, schema, inst, path) -> List[str]:
    errs: List[str] = []
    _check(store, base, schema, inst, path, errs)
    return errs


def _check(store, base, schema, inst, path, errors) -> None:
    for key in schema:
        if key not in ANNOTATION and key not in VALIDATING:
            raise UnsupportedKeyword(key)
    if '$ref' in schema:
        url, node = store.resolve(base, schema['$ref'])
        _check(store, url, node, inst, path, errors)
    if 'type' in schema:
        types = schema['type'] if isinstance(schema['type'], list) else [schema['type']]
        if not any(_is_type(inst, t) for t in types):
            errors.append(f'{path}: expected {types}')
            return
    if 'const' in schema and not _equal(schema['const'], inst):
        errors.append(f'{path}: not const {schema["const"]!r}')
    if 'enum' in schema and not any(_equal(v, inst) for v in schema['enum']):
        errors.append(f'{path}: not in enum')
    if isinstance(inst, dict):
        props = schema.get('properties', {})
        for name in schema.get('required', []):
            if name not in inst:
                errors.append(f'{path}: missing {name}')
        for name, value in inst.items():
            if name in props:
                _check(store, base, props[name], value, f'{path}.{name}', errors)
            elif 'additionalProperties' in schema:
                extra = schema['additionalProperties']
                if extra is False:
                    errors.append(f'{path}: unknown field {name}')
                elif extra is not True:
                    _check(store, base, extra, value, f'{path}.{name}', errors)
    if isinstance(inst, list):
        if 'minItems' in schema and len(inst) < schema['minItems']:
            errors.append(f'{path}: too few items')
        if 'maxItems' in schema and len(inst) > schema['maxItems']:
            errors.append(f'{path}: too many items')
        if schema.get('uniqueItems') and not _unique(inst):
            errors.append(f'{path}: items not unique')
        if 'items' in schema:
            for i, item in enumerate(inst):
                _check(store, base, schema['items'], item, f'{path}[{i}]', errors)
    if isinstance(inst, str):
        if 'minLength' in schema and len(inst) < schema['minLength']:
            errors.append(f'{path}: too short')
        if 'maxLength' in schema and len(inst) > schema['maxLength']:
            errors.append(f'{path}: too long')
        if 'pattern' in schema and not re.search(schema['pattern'], inst):
            errors.append(f'{path}: pattern')
    if _is_type(inst, 'number'):
        if 'minimum' in schema and inst < schema['minimum']:
            errors.append(f'{path}: below minimum')
        if 'maximum' in schema and inst > schema['maximum']:
            errors.append(f'{path}: above maximum')
    for sub in schema.get('allOf', []):
        _check(store, base, sub, inst, path, errors)
    if 'anyOf' in schema and all(_sub(store, base, s, inst, path) for s in schema['anyOf']):
        errors.append(f'{path}: anyOf')
    if 'oneOf' in schema and sum(1 for s in schema['oneOf'] if not _sub(store, base, s, inst, path)) != 1:
        errors.append(f'{path}: oneOf')
    if 'not' in schema and not _sub(store, base, schema['not'], inst, path):
        errors.append(f'{path}: matches not')
    if 'if' in schema:
        branch = 'then' if not _sub(store, base, schema['if'], inst, path) else 'else'
        if branch in schema:
            _check(store, base, schema[branch], inst, path, errors)

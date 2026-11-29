"""Shared helpers for delivery backends: private body files and reference parsing."""
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from forgetful_factory.shared.errors import FactoryError

ISSUE_URL = re.compile(r'/issues/(?P<number>[0-9]+)(?:$|[?#])')
COMMENT_URL = re.compile(r'#issuecomment-(?P<id>[0-9]+)$')
PULL_URL = re.compile(r'/pull/(?P<number>[0-9]+)(?:$|[?#])')


@contextmanager
def private_file(content: str, name: str = 'body'):
    """Write one private file in a fresh directory and remove it afterwards."""
    directory = Path(tempfile.mkdtemp(prefix='factory-delivery-'))
    try:
        path = directory / name
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(content)
        yield path
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@contextmanager
def private_json(value: dict):
    with private_file(json.dumps(value), 'request.json') as path:
        yield path


def number_from_url(url: str, pattern: re.Pattern[str], what: str) -> int:
    match = pattern.search(url)
    if match is None:
        raise FactoryError(f'{what} did not report an issue or pull request number.')
    return int(match.group('number'))


def comment_id_from_url(url: str) -> int:
    match = COMMENT_URL.search(url)
    if match is None:
        raise FactoryError('The forge did not report a comment identifier.')
    return int(match.group('id'))


def positive_int(value: object, what: str) -> int:
    if type(value) is not int or value < 1:
        raise FactoryError(f'{what} is missing a valid positive number.')
    return value


def text(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise FactoryError(f'{what} is missing text.')
    return value

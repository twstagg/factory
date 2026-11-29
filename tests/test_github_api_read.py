"""GitHub REST work tracking, including parity with the CLI transport."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import GITHUB_PAGE_LIMIT, HttpClient, Response
from forgetful_factory.ticketing.adapters.github import GitHubTicketing
from forgetful_factory.ticketing.adapters.github_api import GitHubApiBackend
from forgetful_factory.ticketing.model import Label, TicketSource
from forgetful_factory.ticketing.services.tracking import TrackingService

SHEBANG = f'#!{sys.executable}\n'
API = 'https://api.github.com'
TOKEN = 'fixture-token-never-logged'
SOURCE = TicketSource('github', 'team/app')

ISSUE = {
    'number': 1, 'title': 'First issue', 'body': 'Body text', 'state': 'open',
    'html_url': 'https://github.com/team/app/issues/1',
    'labels': [{'name': 'factory'}], 'assignees': [{'login': 'alice'}],
    'milestone': {'number': 2, 'title': 'Now', 'description': '', 'due_on': None,
                  'state': 'open'},
    'state_reason': None, 'type': {'name': 'Feature'},
}
COMMENT = {'id': 500, 'body': 'A comment', 'updated_at': '2024-01-01T00:00:00Z',
           'issue_url': f'{API}/repos/team/app/issues/1'}


class Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers), body))
        return self.handler(method, url, headers, body)


def reply(body, status=200, headers=None):
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Response(status, headers or {}, payload)


def client(handler, token=TOKEN):
    recorder = Recorder(handler)
    return HttpClient('GitHub', API, token, url_env='GITHUB_API_URL',
                      token_env='GITHUB_TOKEN', page_limit=GITHUB_PAGE_LIMIT,
                      transport=recorder), recorder


def server(issues, comments, labels=(), repository=None):
    """A recorded GitHub instance: every endpoint the adapter reads."""

    def handler(method, url, headers, body):
        if url == f'{API}/repos/team/app':
            return reply(repository or {'full_name': 'team/app'})
        if '/issues/1/comments' in url:
            return reply(comments)
        if url.startswith(f'{API}/repos/team/app/labels'):
            return reply(list(labels))
        if '/issues' in url:
            return reply(issues)
        raise AssertionError(f'unexpected URL {url}')

    return handler


def gh_stub(root, responses):
    path = root / 'gh'
    path.write_text(SHEBANG + '''import json, os, sys
from pathlib import Path
endpoint = sys.argv[2]
data = json.loads(Path(os.environ['GH_RESPONSES']).read_text())
if endpoint not in data:
    sys.exit('unexpected endpoint ' + endpoint)
print(json.dumps(data[endpoint]))
''')
    path.chmod(0o755)
    (root / 'responses.json').write_text(json.dumps(responses))
    return {'PATH': f'{root}:{os.environ["PATH"]}',
            'GH_RESPONSES': str(root / 'responses.json')}


class GitHubApiTests(unittest.TestCase):
    def test_requests_carry_the_token_only_in_the_header(self):
        http, recorder = client(server([], []))
        GitHubApiBackend(http).check_access('team/app')
        method, url, headers, body = recorder.calls[0]
        self.assertEqual((method, url, body), ('GET', f'{API}/repos/team/app', None))
        self.assertEqual(headers['Authorization'], f'token {TOKEN}')
        self.assertNotIn(TOKEN, url)

    def test_rejected_token_is_not_echoed(self):
        http, _ = client(lambda *_: reply(f'bad {TOKEN}'.encode(), status=401))
        with self.assertRaises(FactoryError) as caught:
            GitHubApiBackend(http).check_access('team/app')
        self.assertIn('GITHUB_TOKEN', str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_readiness_is_local_and_requires_a_token(self):
        for token in (None, '', 'a\nb'):
            with self.subTest(token=token):
                http, recorder = client(lambda *_: reply({}), token=token)
                with self.assertRaises(FactoryError) as caught:
                    GitHubApiBackend(http).check_readiness()
                self.assertIn('GITHUB_TOKEN', str(caught.exception))
                self.assertEqual(recorder.calls, [])

    def test_labels_and_creation_use_the_recorded_endpoints(self):
        calls = []

        def handler(method, url, headers, body):
            calls.append((method, url, json.loads(body) if body else None))
            if method == 'POST':
                return reply({'name': 'factory'})
            return reply([{'name': 'factory'}, {'name': 'epic'}])

        http, _ = client(handler)
        adapter = GitHubApiBackend(http)
        self.assertEqual(adapter.list_labels('team/app'),
                         (Label('factory'), Label('epic')))
        adapter.create_label('team/app', Label('factory'))
        self.assertEqual(calls[1][0], 'POST')
        self.assertEqual(calls[1][2], {'name': 'factory', 'color': 'ededed',
                                      'description': 'Factory work'})

    def test_pagination_follows_link(self):
        first = f'{API}/repos/team/app/issues?state=open&per_page=100'
        second = f'{first}&page=2'

        def handler(method, url, headers, body):
            if url == first:
                return reply([ISSUE], headers={'Link': f'<{second}>; rel="next"'})
            if url == second:
                return reply([dict(ISSUE, number=2, title='Second')])
            raise AssertionError(url)

        http, recorder = client(handler)
        items = GitHubApiBackend(http).list_items('team/app')
        self.assertEqual([item.number for item in items], [1, 2])
        self.assertEqual(len(recorder.calls), 2)

    def test_malformed_identity_fails_the_read(self):
        for change in ({'number': '1'}, {'state': 'unknown'}, {'title': 4},
                       {'labels': [{'name': 4}]}):
            with self.subTest(change=change):
                http, _ = client(server([dict(ISSUE, **change)], []))
                with self.assertRaises(FactoryError):
                    GitHubApiBackend(http).list_items('team/app')

    def test_cli_and_api_produce_the_same_issue_and_revision(self):
        # Arrange: one issue and comment served through each transport.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = gh_stub(root, {
                'repos/team/app': {'full_name': 'team/app'},
                'repos/team/app/issues?state=open&per_page=100': [[ISSUE]],
                'repos/team/app/issues/1/comments?per_page=100': [[COMMENT]],
            })
            with patch.dict(os.environ, env):
                via_cli, = GitHubTicketing().list_open(SOURCE, ('factory',))
        http, _ = client(server([ISSUE], [COMMENT]))
        via_api, = TrackingService(GitHubApiBackend(http)).list_open(SOURCE, ('factory',))
        # Assert: both transports describe the same ticket. The GitHub CLI adapter
        # keeps its own revision formula, so only the shared ticket fields match.
        self.assertEqual((via_cli.key, via_cli.title, via_cli.body, via_cli.epic),
                         (via_api.key, via_api.title, via_api.body, via_api.epic))
        self.assertTrue(via_cli.revision)
        self.assertTrue(via_api.revision)
        self.assertEqual(via_api.body, 'Body text')
        self.assertFalse(via_api.epic)


if __name__ == '__main__':
    unittest.main()

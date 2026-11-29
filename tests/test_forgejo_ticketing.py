"""Forgejo REST work tracking against recorded responses; no socket is opened."""
import json
import unittest

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import HttpClient, Response
from forgetful_factory.ticketing.adapters.forgejo_api import ForgejoApiBackend
from forgetful_factory.ticketing.model import Label, TicketSource
from forgetful_factory.ticketing.services.tracking import TrackingService

INSTANCE = 'https://git.example.com'
API = f'{INSTANCE}/api/v1'
TOKEN = 'fixture-token-never-logged'
SOURCE = TicketSource('forgejo', 'team/app')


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
    return HttpClient('Forgejo', INSTANCE, token, url_env='FORGEJO_URL',
                      token_env='FORGEJO_TOKEN', prefix='/api/v1',
                      page_limit=50, transport=recorder), recorder


def backend(handler, report=None):
    http, recorder = client(handler)
    return ForgejoApiBackend(http, report), recorder


def issue(**overrides):
    record = {
        'number': 1, 'title': 'First issue', 'body': 'Body text', 'state': 'open',
        'html_url': 'https://git.example.com/team/app/issues/1',
        'labels': [{'name': 'factory'}], 'assignees': [], 'milestone': None,
    }
    record.update(overrides)
    return record


def comment(**overrides):
    record = {'id': 500, 'body': 'A comment', 'updated_at': '2024-01-01T00:00:00Z'}
    record.update(overrides)
    return record


class HttpClientTests(unittest.TestCase):
    def test_requests_keep_the_token_in_the_authorization_header_only(self):
        # Arrange
        http, recorder = client(lambda *_: reply({'full_name': 'team/app'}))
        # Act
        http.get('repos/team/app')
        # Assert
        method, url, headers, body = recorder.calls[0]
        self.assertEqual((method, url, body), ('GET', f'{API}/repos/team/app', None))
        self.assertEqual(headers['Authorization'], f'token {TOKEN}')
        self.assertEqual(headers['Accept'], 'application/json')
        self.assertNotIn(TOKEN, url)

    def test_rejected_token_is_reported_without_echoing_it(self):
        # Arrange: a hostile body echoes the credential back.
        http, _ = client(lambda *_: reply(f'bad token {TOKEN}'.encode(), status=401))
        # Act
        with self.assertRaises(FactoryError) as caught:
            http.get('repos/team/app')
        # Assert
        self.assertIn('FORGEJO_TOKEN', str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_missing_token_fails_before_any_request(self):
        for token in (None, '', '   ', 'a\nb'):
            with self.subTest(token=token):
                http, recorder = client(lambda *_: reply({}), token=token)
                with self.assertRaises(FactoryError) as caught:
                    http.check_readiness()
                self.assertIn('FORGEJO_TOKEN', str(caught.exception))
                self.assertEqual(recorder.calls, [])

    def test_base_url_rejects_credentials_plaintext_and_non_http(self):
        cases = {
            '': 'FORGEJO_URL',
            'git.example.com': 'HTTP(S)',
            'ftp://git.example.com': 'HTTP(S)',
            'https://user:secret@git.example.com': 'without credentials',
            'https://git.example.com/?query=1': 'without credentials',
            'http://git.example.com': 'HTTPS',
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                with self.assertRaises(FactoryError) as caught:
                    client_for(value)
                self.assertIn(expected, str(caught.exception))
        for value, expected in (('http://localhost:3000', 'http://localhost:3000'),
                                ('https://git.example.com/', INSTANCE)):
            with self.subTest(value=value):
                self.assertEqual(client_for(value).base, expected)

    def test_pagination_follows_link_and_never_leaves_the_instance(self):
        first = f'{API}/repos/team/app/issues?state=open&type=issues&limit=50'
        second = f'{first}&page=2'

        def handler(method, url, headers, body):
            if url == first:
                return reply([issue()], headers={'Link': f'<{second}>; rel="next"'})
            if url == second:
                return reply([issue(number=2, title='Second')])
            raise AssertionError(f'unexpected URL {url}')

        http, recorder = client(handler)
        result = ForgejoApiBackend(http).list_items('team/app')
        self.assertEqual([item.number for item in result], [1, 2])
        self.assertEqual([call[1] for call in recorder.calls], [first, second])

    def test_labels_are_read_in_one_request_without_a_page_parameter(self):
        calls = []

        def handler(method, url, headers, body):
            calls.append(url)
            return reply([{'name': 'factory'}, {'name': 'epic'}])

        http, _ = client(handler)
        result = ForgejoApiBackend(http).list_labels('team/app')
        self.assertEqual(result, (Label('factory'), Label('epic')))
        self.assertEqual(calls, [f'{API}/repos/team/app/labels?limit=50'])

    def test_pagination_to_another_host_is_refused_before_the_request(self):
        http, recorder = client(lambda *_: reply([issue()], headers={
            'Link': '<https://evil.example.com/issues?page=2>; rel="next"'}))
        with self.assertRaises(FactoryError) as caught:
            ForgejoApiBackend(http).list_items('team/app')
        self.assertIn('away from the configured instance', str(caught.exception))
        self.assertEqual(len(recorder.calls), 1)

    def test_pagination_loop_and_malformed_page_fail_closed(self):
        first = f'{API}/repos/team/app/issues?state=open&type=issues&limit=50'
        http, _ = client(lambda *_: reply([issue()], headers={
            'Link': f'<{first}>; rel="next"'}))
        with self.assertRaises(FactoryError) as caught:
            ForgejoApiBackend(http).list_items('team/app')
        self.assertIn('refusing to loop', str(caught.exception))
        for body in ({'not': 'a page'}, [['wrong item']]):
            with self.subTest(body=body):
                http, _ = client(lambda *_: reply(body))
                with self.assertRaises(FactoryError):
                    ForgejoApiBackend(http).list_items('team/app')

    def test_http_failures_name_the_operation_and_remedy(self):
        cases = ((401, 'FORGEJO_TOKEN'), (403, 'permission'), (404, 'cannot see it'),
                 (500, 'HTTP 500'))
        for status, expected in cases:
            with self.subTest(status=status):
                http, _ = client(lambda *_: reply({}, status=status))
                with self.assertRaises(FactoryError) as caught:
                    ForgejoApiBackend(http).check_access('team/app')
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn(TOKEN, str(caught.exception))
        http, _ = client(lambda *_: reply(b'{broken'))
        with self.assertRaises(FactoryError) as caught:
            ForgejoApiBackend(http).check_access('team/app')
        self.assertIn('malformed JSON', str(caught.exception))


def client_for(base):
    return HttpClient('Forgejo', base, TOKEN, url_env='FORGEJO_URL',
                      token_env='FORGEJO_TOKEN', prefix='/api/v1',
                      page_limit=50, transport=Recorder(lambda *_: reply({})))


class ForgejoApiBackendTests(unittest.TestCase):
    def test_access_check_requires_a_repository_shape(self):
        for body in ({}, {'full_name': 4}, []):
            with self.subTest(body=body):
                adapter, _ = backend(lambda *_: reply(body))
                with self.assertRaises(FactoryError) as caught:
                    adapter.check_access('team/app')
                self.assertIn('malformed repository JSON', str(caught.exception))

    def test_label_creation_posts_forgejo_shape(self):
        calls = []

        def handler(method, url, headers, body):
            calls.append((method, url, headers, json.loads(body) if body else None))
            return reply({'name': 'factory'})

        adapter, _ = backend(handler)
        adapter.create_label('team/app', Label('factory'))
        method, url, headers, payload = calls[0]
        self.assertEqual((method, url), ('POST', f'{API}/repos/team/app/labels'))
        self.assertEqual(headers['Content-Type'], 'application/json')
        self.assertEqual(payload, {'name': 'factory', 'color': '#ededed',
                                   'description': 'Factory work'})
        renamed, _ = backend(lambda *_: reply({'name': 'renamed'}))
        with self.assertRaises(FactoryError) as caught:
            renamed.create_label('team/app', Label('factory'))
        self.assertIn('unexpected created label name', str(caught.exception))

    def test_issue_listing_skips_pulls_and_builds_shared_fields(self):
        body = [issue(), issue(number=2, labels=[{'name': 'other'}]),
                issue(number=3, pull_request={'merged': False}),
                issue(number=4, state='closed'),
                issue(number=5, labels=[])]
        adapter, recorder = backend(lambda *_: reply(body))
        service = TrackingService(adapter)
        result = service.list_open(SOURCE, ('factory',))
        self.assertEqual([item.key for item in result], ['1'])
        self.assertEqual(
            recorder.calls[0][1],
            f'{API}/repos/team/app/issues?state=open&type=issues&limit=50')
        wildcard = service.list_open(SOURCE, ('*',))
        self.assertEqual([item.key for item in wildcard], ['1', '2', '5'])
        # Every eligible issue costs one comment request; pulls and closed
        # issues never do.
        comment_calls = [call[1] for call in recorder.calls
                         if call[1].endswith('/comments?limit=50')]
        self.assertEqual(len(comment_calls), 4)

    def test_identity_fields_fail_closed(self):
        cases = ({'number': '1'}, {'number': 0}, {'title': 4}, {'state': 'unknown'},
                 {'labels': [{'name': 4}]}, {'labels': 'factory'}, {'html_url': None})
        for change in cases:
            with self.subTest(change=change):
                adapter, _ = backend(lambda *_: reply([issue(**change)]))
                with self.assertRaises(FactoryError) as caught:
                    adapter.list_items('team/app')
                self.assertIn('malformed issue JSON', str(caught.exception))

    def test_optional_fields_are_coerced_and_reported_once(self):
        # Arrange: Gitea-derived payloads omit or mistype optional enrichment.
        warnings = []
        record = issue(body=7, assignees='alice', milestone='soon')
        adapter, _ = backend(lambda *_: reply([record]), report=warnings.append)
        # Act
        item, = adapter.list_items('team/app')
        again, = adapter.list_items('team/app')
        # Assert: identity survived, enrichment fell back, each warning once.
        self.assertEqual((item.body, item.assignees, item.milestone), ('', (), ()))
        self.assertEqual(item.number, 1)
        self.assertEqual(again.number, 1)
        self.assertEqual(len(warnings), 3)
        self.assertTrue(all('team/app#1' in warning for warning in warnings))

    def test_comments_are_ordered_and_tolerant_of_missing_timestamps(self):
        adapter, _ = backend(lambda *_: reply([
            comment(id=9, body='Two', updated_at=None),
            comment(id=3, body='One'),
            comment(id=None, body=7),
        ]))
        result = adapter.comments('team/app', 1)
        self.assertEqual([(item.number, item.body) for item in result],
                         [(3, 'One'), (9, 'Two'), (10, '')])

    def test_revision_tracks_body_labels_and_comments(self):
        current = {'issue': issue(body='Original'), 'comments': [comment()]}

        def handler(method, url, headers, body):
            if url.endswith('/comments?limit=50'):
                return reply(current['comments'])
            return reply([current['issue']])

        adapter, _ = backend(handler)
        service = TrackingService(adapter)
        first, = service.list_open(SOURCE, ('factory',))
        current['issue'] = issue(body='Edited')
        edited, = service.list_open(SOURCE, ('factory',))
        current['comments'] = [comment(body='Edited comment')]
        commented, = service.list_open(SOURCE, ('factory',))
        self.assertNotEqual(first.revision, edited.revision)
        self.assertNotEqual(edited.revision, commented.revision)

    def test_saved_reference_must_stay_owner_repository(self):
        adapter, recorder = backend(lambda *_: reply({'full_name': 'team/app'}))
        for reference in ('team/app', 'team/app/extra', '../etc', 'team', 'bad?query'):
            with self.subTest(reference=reference):
                source = TicketSource('forgejo', reference)
                if reference == 'team/app':
                    adapter.check_access(source.reference)
                else:
                    with self.assertRaises(FactoryError):
                        adapter.validate_source(source)
        self.assertEqual(len(recorder.calls), 1)


if __name__ == '__main__':
    unittest.main()

"""Forgejo delivery over recorded REST responses and a stub fj."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forgetful_factory.forge.adapters.forgejo_delivery import (
    ForgejoApiDelivery,
    ForgejoCliDelivery,
)
from forgetful_factory.forge.model import (
    IssueDraft,
    IssuePatch,
    MergeRequest,
    PullRequestDraft,
    ReviewDraft,
)
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import FORGEJO_PAGE_LIMIT, HttpClient, Response
from forgetful_factory.ticketing.model import TicketSource

SHEBANG = f'#!{sys.executable}\n'
INSTANCE = 'https://git.example.com'
API = f'{INSTANCE}/api/v1'
TOKEN = 'fixture-token-never-logged'
SOURCE = TicketSource('forgejo', 'team/app')
SHA = 'a' * 40

FJ = SHEBANG + '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ['FJ_CALLS']).open('a') as log:
    log.write(json.dumps(args) + '\\n')
if args[:2] == ['issue', 'create']:
    print('created issue #5: Title', file=sys.stderr)
elif args[:2] == ['pr', 'create']:
    print('created pull request #7: Feature')
elif args[:2] in (['issue', 'edit'], ['issue', 'close'], ['issue', 'assign'],
                   ['issue', 'unassign'], ['issue', 'comment']):
    pass
elif args[:2] in (['issue', '--help'], ['repo', '--help']):
    print('search view labels')
else:
    sys.exit('unexpected fj arguments ' + repr(args))
'''


class Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers), body))
        return self.handler(method, url, headers, body)


def reply(body, status=200):
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Response(status, {}, payload)


def api_delivery(handler):
    recorder = Recorder(handler)
    client = HttpClient('Forgejo', INSTANCE, TOKEN, url_env='FORGEJO_URL',
                        token_env='FORGEJO_TOKEN', prefix='/api/v1',
                        page_limit=FORGEJO_PAGE_LIMIT, transport=recorder)
    return ForgejoApiDelivery(client), recorder


def issue(number=5, labels=(), assignees=()):
    return {'number': number, 'html_url': f'{INSTANCE}/team/app/issues/{number}',
            'labels': [{'id': 1, 'name': name} for name in labels],
            'assignees': [{'login': login} for login in assignees]}


class ForgejoApiDeliveryTests(unittest.TestCase):
    def test_create_issue_resolves_label_and_milestone_ids(self):
        calls = []

        def handler(method, url, headers, body):
            calls.append((method, url, json.loads(body) if body else None))
            if '/labels?' in url:
                return reply([{'id': 1, 'name': 'factory'}, {'id': 2, 'name': 'bug'}])
            if '/milestones?' in url:
                return reply([{'id': 3, 'title': 'M1'}])
            return reply(issue(labels=('factory',)))

        delivery, _ = api_delivery(handler)
        result = delivery.create_issue(SOURCE, IssueDraft(
            'Title', 'Body', ('factory',), ('alice',), 'M1'))
        self.assertEqual((result.number, result.url),
                         (5, f'{INSTANCE}/team/app/issues/5'))
        create = calls[-1]
        self.assertEqual(create[1], f'{API}/repos/team/app/issues')
        self.assertEqual(create[2], {'title': 'Title', 'body': 'Body', 'labels': [1],
                                     'assignees': ['alice'], 'milestone': 3})

    def test_update_issue_replaces_labels_and_assignees(self):
        calls = []
        current = issue(labels=('bug',), assignees=('alice',))

        def handler(method, url, headers, body):
            payload = json.loads(body) if body else None
            calls.append((method, url, payload))
            if '/milestones?' in url:
                return reply([{'id': 3, 'title': 'M1'}])
            if '/labels?' in url:
                return reply([{'id': 1, 'name': 'bug'}, {'id': 2, 'name': 'enhancement'}])
            if method == 'GET':
                return reply(current)
            if method == 'PATCH':
                return reply(current)
            return reply([])

        delivery, _ = api_delivery(handler)
        delivery.update_issue(SOURCE, 5, IssuePatch(
            title='New', state='closed', add_labels=('enhancement',),
            remove_labels=('bug',), add_assignees=('bob',),
            remove_assignees=('alice',), milestone='M1'))
        patch = next(call for call in calls if call[0] == 'PATCH')
        self.assertEqual(patch[2], {'title': 'New', 'state': 'closed', 'milestone': 3,
                                    'assignees': ['bob']})
        labels = next(call for call in calls if call[0] == 'PUT')
        self.assertEqual(labels[1], f'{API}/repos/team/app/issues/5/labels')
        self.assertEqual(labels[2], {'labels': [2]})

    def test_comments_pull_requests_reviews_and_merge(self):
        calls = []

        def handler(method, url, headers, body):
            payload = json.loads(body) if body else None
            calls.append((method, url, payload))
            if '/comments' in url and method == 'POST':
                return reply({'id': 9, 'html_url': f'{INSTANCE}/comment/9'})
            if '/comments/' in url and method == 'PATCH':
                return reply({'id': 9})
            if url.endswith('/pulls') and method == 'POST':
                return reply({'number': 7, 'html_url': f'{INSTANCE}/pulls/7',
                              'state': 'open', 'head': {'ref': 'feature'},
                              'base': {'ref': 'main'}, 'merged': False})
            if url.endswith('/pulls/7') and method == 'GET':
                return reply({'number': 7, 'html_url': f'{INSTANCE}/pulls/7',
                              'state': 'closed', 'head': {'ref': 'feature'},
                              'base': {'ref': 'main'}, 'merged': True,
                              'merge_commit_sha': SHA})
            if url.endswith('/reviews') and method == 'POST':
                return reply({'id': 11, 'html_url': f'{INSTANCE}/review/11',
                              'commit_id': payload['commit_id'], 'state': 'APPROVED'})
            if '/reviews' in url and method == 'GET':
                return reply([{'id': 11, 'html_url': f'{INSTANCE}/review/11',
                               'commit_id': SHA, 'state': 'APPROVED'}])
            if url.endswith('/merge'):
                return reply(b'')
            raise AssertionError(f'unexpected {method} {url}')

        delivery, _ = api_delivery(handler)
        self.assertEqual(delivery.create_comment(SOURCE, 5, 'Hello').id, 9)
        delivery.edit_comment(SOURCE, 5, 9, 'Edited')
        pull = delivery.create_pull_request(SOURCE, PullRequestDraft(
            'Feature', 'main', 'feature', 'Body', draft=True))
        self.assertEqual((pull.number, pull.head), (7, 'feature'))
        review = delivery.create_review(SOURCE, 7, ReviewDraft(SHA, 'APPROVE', 'Good'))
        self.assertEqual((review.id, review.state), (11, 'APPROVED'))
        self.assertEqual([item.id for item in delivery.list_reviews(SOURCE, 7)], [11])
        merge = delivery.merge_pull_request(SOURCE, 7, MergeRequest('squash', SHA))
        self.assertEqual((merge.merged, merge.merge_commit), (True, SHA))
        create = next(call for call in calls if call[1].endswith('/pulls'))
        self.assertEqual(create[2]['title'], 'WIP: Feature')
        review_call = next(call for call in calls if call[1].endswith('/reviews'))
        self.assertEqual(review_call[2]['event'], 'APPROVED')
        merge_call = next(call for call in calls if call[1].endswith('/merge'))
        self.assertEqual(merge_call[2], {'Do': 'squash', 'head_commit_id': SHA,
                                         'DeleteBranchAfterMerge': False})

    def test_issue_view_includes_comments(self):
        def handler(method, url, headers, body):
            if '/comments' in url:
                return reply([{'id': 9, 'body': 'Hello', 'user': {'login': 'bob'}}])
            return reply({'number': 5, 'title': 'Title', 'body': 'Body', 'state': 'open',
                          'html_url': f'{INSTANCE}/team/app/issues/5',
                          'labels': [{'id': 1, 'name': 'factory'}],
                          'assignees': [{'login': 'alice'}],
                          'milestone': {'id': 3, 'title': 'M1'}})

        delivery, _ = api_delivery(handler)
        view = delivery.issue(SOURCE, 5)
        self.assertEqual((view.title, view.milestone), ('Title', 'M1'))
        self.assertEqual((view.comments[0].id, view.comments[0].author), (9, 'bob'))

    def test_merge_requires_expected_head(self):
        delivery, _ = api_delivery(lambda *_: reply({}))
        with self.assertRaises(FactoryError):
            delivery.merge_pull_request(SOURCE, 7, MergeRequest('squash', ''))


class ForgejoCliDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'fj').write_text(FJ)
        (self.root / 'fj').chmod(0o755)
        self.calls = self.root / 'calls'
        self.environment = {'PATH': f'{self.root}:{os.environ["PATH"]}',
                            'FJ_CALLS': str(self.calls)}

    def recorded(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_issue_create_composes_labels_and_assignees(self):
        with patch.dict(os.environ, self.environment):
            delivery = ForgejoCliDelivery(INSTANCE)
            result = delivery.create_issue(SOURCE, IssueDraft(
                'Title', 'Body', ('factory',), ('alice',), 'M1'))
        self.assertEqual((result.number, result.url),
                         (5, f'{INSTANCE}/team/app/issues/5'))
        calls = self.recorded()
        self.assertIn(['issue', 'edit', '5', 'labels', '-a', 'factory', '-H', INSTANCE],
                      calls)
        self.assertIn(['issue', 'assign', '5', 'alice', '-H', INSTANCE], calls)

    def test_issue_update_and_comment(self):
        with patch.dict(os.environ, self.environment):
            delivery = ForgejoCliDelivery(INSTANCE)
            delivery.update_issue(SOURCE, 5, IssuePatch(
                title='New', body='Edited', state='closed', add_labels=('bug',),
                remove_labels=('stale',), add_assignees=('bob',),
                remove_assignees=('alice',), milestone='M1'))
            comment = delivery.create_comment(SOURCE, 5, 'Hello')
            delivery.edit_comment(SOURCE, 5, 3, 'Edited comment')
        self.assertIsNone(comment.id)
        calls = self.recorded()
        self.assertIn(['issue', 'edit', '5', 'title', '--', 'New', '-H', INSTANCE], calls)
        self.assertIn(['issue', 'edit', '5', 'labels', '-a', 'bug', '-r', 'stale',
                       '-H', INSTANCE], calls)
        self.assertIn(['issue', 'edit', '5', 'milestone', 'M1', '-H', INSTANCE], calls)
        self.assertIn(['issue', 'assign', '5', 'bob', '-H', INSTANCE], calls)
        self.assertIn(['issue', 'unassign', '5', 'alice', '-H', INSTANCE], calls)
        self.assertIn(['issue', 'close', '5', '-H', INSTANCE], calls)
        self.assertIn(['issue', 'edit', '5', 'comment', '3', '--', 'Edited comment',
                       '-H', INSTANCE], calls)

    def test_reopen_merge_review_and_inspection_are_refused(self):
        with patch.dict(os.environ, self.environment):
            delivery = ForgejoCliDelivery(INSTANCE)
            for operation in (
                    lambda: delivery.update_issue(SOURCE, 5, IssuePatch(state='open')),
                    lambda: delivery.issue(SOURCE, 5),
                    lambda: delivery.pull_request(SOURCE, 7),
                    lambda: delivery.create_review(SOURCE, 7, ReviewDraft(SHA, 'APPROVE', '')),
                    lambda: delivery.list_reviews(SOURCE, 7),
                    lambda: delivery.merge_pull_request(
                        SOURCE, 7, MergeRequest('merge', SHA))):
                with self.assertRaises(FactoryError) as caught:
                    operation()
                self.assertIn('api', str(caught.exception))
        self.assertFalse(self.calls.exists())

    def test_pull_request_create_reports_number(self):
        with patch.dict(os.environ, self.environment):
            delivery = ForgejoCliDelivery(INSTANCE)
            result = delivery.create_pull_request(SOURCE, PullRequestDraft(
                'Feature', 'main', 'feature', 'Body', draft=True))
        self.assertEqual((result.number, result.state), (7, 'open'))
        self.assertIn('WIP: Feature', self.calls.read_text())


if __name__ == '__main__':
    unittest.main()

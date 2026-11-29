"""GitHub delivery over recorded REST responses and a stub gh."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forgetful_factory.forge.adapters.github_delivery import (
    GitHubApiDelivery,
    GitHubCliDelivery,
)
from forgetful_factory.forge.model import (
    IssueDraft,
    IssuePatch,
    MergeRequest,
    PullRequestDraft,
    ReviewDraft,
)
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import GITHUB_PAGE_LIMIT, HttpClient, Response
from forgetful_factory.ticketing.model import TicketSource

SHEBANG = f'#!{sys.executable}\n'
API = 'https://api.github.com'
TOKEN = 'fixture-token-never-logged'
SOURCE = TicketSource('github', 'team/app')
SHA = 'a' * 40

GH = SHEBANG + '''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ['GH_CALLS']).open('a') as log:
    log.write(json.dumps(args) + '\\n')
payload = None
if '--input' in args:
    payload = json.loads(Path(args[args.index('--input') + 1]).read_text())
def out(value):
    print(json.dumps(value))
if args[:2] == ['issue', 'create']:
    print('https://github.com/team/app/issues/5')
elif args[:2] == ['issue', 'view']:
    if any('comments' in value for value in args):
        out({'number': 5, 'title': 'Title', 'body': 'Body', 'state': 'OPEN',
             'url': 'https://github.com/team/app/issues/5',
             'labels': [{'name': 'factory'}], 'assignees': [{'login': 'alice'}],
             'milestone': {'title': 'M1'},
             'comments': [{'id': 9, 'body': 'Hello', 'author': {'login': 'bob'}}]})
    else:
        out({'number': 5, 'url': 'https://github.com/team/app/issues/5'})
elif args[:2] == ['issue', 'comment']:
    print('https://github.com/team/app/issues/5#issuecomment-9')
elif args[:2] == ['pr', 'create']:
    print('https://github.com/team/app/pull/7')
elif args[:2] == ['pr', 'view']:
    out({'number': 7, 'url': 'https://github.com/team/app/pull/7',
         'state': 'MERGED', 'headRefName': 'feature', 'baseRefName': 'main',
         'mergedAt': '2026-01-01T00:00:00Z', 'mergeCommit': {'oid': '%s'}})
elif args[:2] in (['issue', 'edit'], ['issue', 'close'], ['issue', 'reopen'],
                   ['pr', 'merge']):
    pass
elif args[:1] == ['api']:
    endpoint = args[3]
    if endpoint.endswith('/reviews') and '--method' in args:
        out({'id': 11, 'html_url': 'https://github.com/team/app/pull/7#review-11',
             'commit_id': payload['commit_id'], 'state': 'APPROVED'})
    elif endpoint.startswith('repos/team/app/pulls/7/reviews'):
        print(json.dumps([[{'id': 11, 'html_url': 'https://example/11',
                            'commit_id': '%s', 'state': 'APPROVED'}]]))
    elif '/issues/comments/' in endpoint:
        out({'id': 9, 'html_url': 'https://example/comment/9'})
    else:
        sys.exit('unexpected api endpoint ' + endpoint)
else:
    sys.exit('unexpected gh arguments ' + repr(args))
''' % (SHA, SHA)


class Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers), body))
        return self.handler(method, url, headers, body)


def reply(body, status=200):
    return Response(status, {}, json.dumps(body).encode())


def api_delivery(handler, token=TOKEN):
    recorder = Recorder(handler)
    client = HttpClient('GitHub', API, token, url_env='GITHUB_API_URL',
                        token_env='GITHUB_TOKEN', page_limit=GITHUB_PAGE_LIMIT,
                        transport=recorder)
    return GitHubApiDelivery(client), recorder


def gh_delivery(root: Path) -> GitHubCliDelivery:
    (root / 'gh').write_text(GH)
    (root / 'gh').chmod(0o755)
    return GitHubCliDelivery()


class GitHubApiDeliveryTests(unittest.TestCase):
    def test_create_issue_resolves_milestone_and_sends_names(self):
        calls = []

        def handler(method, url, headers, body):
            calls.append((method, url, json.loads(body) if body else None))
            if '/milestones' in url:
                return reply([{'number': 3, 'title': 'M1'}])
            return reply({'number': 5, 'html_url': 'https://github.com/team/app/issues/5'})

        delivery, _ = api_delivery(handler)
        result = delivery.create_issue(SOURCE, IssueDraft(
            'Title', 'Body', ('factory',), ('alice',), 'M1'))
        self.assertEqual((result.number, result.url),
                         (5, 'https://github.com/team/app/issues/5'))
        create = calls[-1]
        self.assertEqual(create[0], 'POST')
        self.assertEqual(create[1], f'{API}/repos/team/app/issues')
        self.assertEqual(create[2], {'title': 'Title', 'body': 'Body',
                                     'labels': ['factory'], 'assignees': ['alice'],
                                     'milestone': 3})

    def test_update_issue_reads_then_patches_and_edits_labels(self):
        calls = []
        current = {'number': 5, 'html_url': 'https://example/5', 'labels': [{'name': 'bug'}],
                   'assignees': [{'login': 'alice'}], 'milestone': None}

        def handler(method, url, headers, body):
            calls.append((method, url, json.loads(body) if body else None))
            if method == 'GET' and '/milestones' in url:
                return reply([{'number': 3, 'title': 'M1'}])
            if method == 'GET':
                return reply(current)
            if method == 'PATCH':
                return reply(current)
            if method == 'POST':
                return reply([])
            return reply([])

        delivery, _ = api_delivery(handler)
        delivery.update_issue(SOURCE, 5, IssuePatch(
            title='New', state='closed', add_labels=('enhancement',),
            remove_labels=('bug',), add_assignees=('bob',),
            remove_assignees=('alice',), milestone='M1'))
        patch_call = next(call for call in calls if call[0] == 'PATCH')
        self.assertEqual(patch_call[2], {'title': 'New', 'state': 'closed',
                                         'milestone': 3, 'assignees': ['bob']})
        self.assertIn(('POST', f'{API}/repos/team/app/issues/5/labels',
                       {'labels': ['enhancement']}), calls)
        self.assertIn(('DELETE', f'{API}/repos/team/app/issues/5/labels/bug', None), calls)

    def test_comments_pull_requests_reviews_and_merge(self):
        calls = []

        def handler(method, url, headers, body):
            payload = json.loads(body) if body else None
            calls.append((method, url, payload))
            if '/comments' in url and method == 'POST':
                return reply({'id': 9, 'html_url': 'https://example/comment/9'})
            if '/comments/' in url and method == 'PATCH':
                return reply({'id': 9})
            if url.endswith('/pulls') and method == 'POST':
                return reply({'number': 7, 'html_url': 'https://example/pull/7',
                              'state': 'open', 'head': {'ref': 'feature'},
                              'base': {'ref': 'main'}, 'merged': False})
            if url.endswith('/pulls/7') and method == 'GET':
                return reply({'number': 7, 'html_url': 'https://example/pull/7',
                              'state': 'closed', 'head': {'ref': 'feature'},
                              'base': {'ref': 'main'}, 'merged': True,
                              'merge_commit_sha': SHA})
            if url.endswith('/reviews') and method == 'POST':
                return reply({'id': 11, 'html_url': 'https://example/review/11',
                              'commit_id': payload['commit_id'], 'state': 'APPROVED'})
            if '/reviews' in url and method == 'GET':
                return reply([{'id': 11, 'html_url': 'https://example/review/11',
                               'commit_id': SHA, 'state': 'APPROVED'}])
            if url.endswith('/merge'):
                return reply({'merged': True, 'sha': SHA, 'message': 'Merged'})
            raise AssertionError(f'unexpected {method} {url}')

        delivery, _ = api_delivery(handler)
        comment = delivery.create_comment(SOURCE, 5, 'Hello')
        self.assertEqual(comment.id, 9)
        delivery.edit_comment(SOURCE, 5, 9, 'Edited')
        pull = delivery.create_pull_request(SOURCE, PullRequestDraft(
            'Feature', 'main', 'feature', 'Body', draft=True))
        self.assertEqual((pull.number, pull.base), (7, 'main'))
        review = delivery.create_review(SOURCE, 7, ReviewDraft(SHA, 'APPROVE', 'Looks good'))
        self.assertEqual((review.id, review.state), (11, 'APPROVED'))
        self.assertEqual([item.id for item in delivery.list_reviews(SOURCE, 7)], [11])
        merge = delivery.merge_pull_request(SOURCE, 7, MergeRequest('squash', SHA))
        self.assertEqual((merge.merged, merge.merge_commit), (True, SHA))
        self.assertIn(('PUT', f'{API}/repos/team/app/pulls/7/merge',
                       {'merge_method': 'squash', 'sha': SHA}), calls)

    def test_issue_view_includes_comments(self):
        def handler(method, url, headers, body):
            if '/comments' in url:
                return reply([{'id': 9, 'body': 'Hello', 'user': {'login': 'bob'}}])
            return reply({'number': 5, 'title': 'Title', 'body': 'Body', 'state': 'open',
                          'html_url': 'https://example/5',
                          'labels': [{'name': 'factory'}],
                          'assignees': [{'login': 'alice'}],
                          'milestone': {'title': 'M1'}})

        delivery, _ = api_delivery(handler)
        view = delivery.issue(SOURCE, 5)
        self.assertEqual((view.number, view.title, view.state), (5, 'Title', 'open'))
        self.assertEqual((view.labels, view.assignees, view.milestone),
                         (('factory',), ('alice',), 'M1'))
        self.assertEqual((view.comments[0].id, view.comments[0].author), (9, 'bob'))

    def test_merge_requires_expected_head_and_method(self):
        delivery, _ = api_delivery(lambda *_: reply({}))
        with self.assertRaises(FactoryError):
            delivery.merge_pull_request(SOURCE, 7, MergeRequest('squash', ''))
        with self.assertRaises(FactoryError):
            delivery.merge_pull_request(SOURCE, 7, MergeRequest('fast-forward', SHA))


class GitHubCliDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.calls = self.root / 'calls'
        self.environment = {'PATH': f'{self.root}:{os.environ["PATH"]}',
                            'GH_CALLS': str(self.calls)}

    def recorded(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_issue_create_update_and_comment(self):
        with patch.dict(os.environ, self.environment):
            delivery = gh_delivery(self.root)
            created = delivery.create_issue(SOURCE, IssueDraft(
                'Title', 'Body', ('factory',), ('alice',), 'M1'))
            updated = delivery.update_issue(SOURCE, 5, IssuePatch(
                title='New', body='Edited', state='closed', add_labels=('bug',),
                remove_labels=('stale',), add_assignees=('bob',), milestone='M1'))
            comment = delivery.create_comment(SOURCE, 5, 'Hello')
            delivery.edit_comment(SOURCE, 5, 9, 'Edited comment')
        self.assertEqual((created.number, updated.number, comment.id), (5, 5, 9))
        calls = self.recorded()
        create = next(call for call in calls if call[:2] == ['issue', 'create'])
        self.assertIn('--label', create)
        self.assertIn('factory', create)
        self.assertIn('--assignee', create)
        self.assertIn('--milestone', create)
        edit = next(call for call in calls if call[:2] == ['issue', 'edit'])
        for flag in ('--title', '--body-file', '--add-label', '--remove-label',
                     '--add-assignee', '--milestone'):
            self.assertIn(flag, edit)
        self.assertIn(['issue', 'close', '5', '--repo', 'team/app'], calls)
        api = next(call for call in calls if call[:1] == ['api'])
        self.assertEqual(api[:3], ['api', '--method', 'PATCH'])
        self.assertTrue(any('issues/comments/9' in part for part in api))

    def test_pull_request_review_and_merge(self):
        with patch.dict(os.environ, self.environment):
            delivery = gh_delivery(self.root)
            pull = delivery.create_pull_request(SOURCE, PullRequestDraft(
                'Feature', 'main', 'feature', 'Body', draft=True))
            review = delivery.create_review(SOURCE, 7, ReviewDraft(SHA, 'APPROVE', 'Good'))
            merge = delivery.merge_pull_request(SOURCE, 7, MergeRequest('merge', SHA))
        self.assertEqual((pull.number, review.id, merge.merged), (7, 11, True))
        self.assertEqual(merge.merge_commit, SHA)
        calls = self.recorded()
        create = next(call for call in calls if call[:2] == ['pr', 'create'])
        self.assertIn('--draft', create)
        merge_call = next(call for call in calls if call[:2] == ['pr', 'merge'])
        self.assertIn('--match-head-commit', merge_call)
        self.assertIn(SHA, merge_call)

    def test_issue_view_uses_gh_json(self):
        with patch.dict(os.environ, self.environment):
            delivery = gh_delivery(self.root)
            view = delivery.issue(SOURCE, 5)
        self.assertEqual((view.number, view.title, view.body), (5, 'Title', 'Body'))
        self.assertEqual(view.comments[0].id, 9)
        self.assertEqual(view.milestone, 'M1')

    def test_merge_without_expected_head_is_refused_before_running_gh(self):
        with patch.dict(os.environ, self.environment):
            delivery = gh_delivery(self.root)
            with self.assertRaises(FactoryError):
                delivery.merge_pull_request(SOURCE, 7, MergeRequest('merge', ''))
        self.assertFalse(self.calls.exists())


if __name__ == '__main__':
    unittest.main()

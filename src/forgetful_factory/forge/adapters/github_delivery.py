"""GitHub delivery over the gh CLI and the REST API."""
import json
import re
from dataclasses import replace
from urllib.parse import quote

from forgetful_factory.forge.adapters.delivery import (
    ISSUE_URL,
    PULL_URL,
    comment_id_from_url,
    number_from_url,
    private_file,
    private_json,
    text,
)
from forgetful_factory.forge.model import (
    CommentRef,
    CommentView,
    IssueDraft,
    IssuePatch,
    IssueRef,
    IssueView,
    MergeRequest,
    MergeResult,
    PullRequestDraft,
    PullRequestRef,
    ReviewDraft,
    ReviewRef,
)
from forgetful_factory.shared.command import run_command
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import GITHUB_PAGE_LIMIT, HttpClient
from forgetful_factory.ticketing.model import TicketSource

REVIEW_EVENTS = ('COMMENT', 'APPROVE', 'REQUEST_CHANGES')


def _issue_ref(payload: object, reference: str) -> IssueRef:
    if not isinstance(payload, dict) or type(payload.get('number')) is not int:
        raise FactoryError(f'GitHub {reference}: malformed issue response.')
    return IssueRef(payload['number'],
                    text(payload.get('html_url') or payload.get('url'), 'GitHub issue URL'))


def _pull_ref(payload: object, reference: str) -> PullRequestRef:
    if not isinstance(payload, dict) or type(payload.get('number')) is not int:
        raise FactoryError(f'GitHub {reference}: malformed pull request response.')
    head = payload.get('head') or {}
    base = payload.get('base') or {}
    merge = payload.get('mergeCommit') or {}
    merged = bool(payload.get('mergedAt') or payload.get('merged'))
    return PullRequestRef(
        number=payload['number'],
        url=text(payload.get('html_url') or payload.get('url'),
                 'GitHub pull request URL'),
        state=str(payload.get('state') or '').lower(),
        head=str(head.get('ref') or payload.get('headRefName') or ''),
        base=str(base.get('ref') or payload.get('baseRefName') or ''),
        merged=merged,
        merge_commit=str(payload.get('merge_commit_sha')
                         or merge.get('oid') or ''),
    )


def _comment_views(pages: object, reference: str) -> tuple[CommentView, ...]:
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise FactoryError(f'GitHub {reference}: malformed comment pages.')
    result = []
    for page in pages:
        for item in page:
            if not isinstance(item, dict) or type(item.get('id')) is not int:
                raise FactoryError(f'GitHub {reference}: malformed comment.')
            author = (item.get('user') or {}).get('login') or ''
            result.append(CommentView(item['id'], text(item.get('body'), 'GitHub comment'),
                                      str(author)))
    return tuple(result)


def _issue_view(payload: object, comments: object, reference: str) -> IssueView:
    if not isinstance(payload, dict) or type(payload.get('number')) is not int:
        raise FactoryError(f'GitHub {reference}: malformed issue response.')
    milestone = payload.get('milestone') or {}
    return IssueView(
        number=payload['number'],
        title=text(payload.get('title'), 'GitHub issue title'),
        url=text(payload.get('html_url') or payload.get('url'), 'GitHub issue URL'),
        state=str(payload.get('state') or '').lower(),
        body=str(payload.get('body') or ''),
        labels=tuple(str(label.get('name')) for label in payload.get('labels') or []),
        assignees=tuple(str(item.get('login')) for item in payload.get('assignees') or []),
        milestone=milestone.get('title'),
        comments=_comment_views(comments, reference),
    )


def _review_ref(payload: object, reference: str) -> ReviewRef:
    if not isinstance(payload, dict) or type(payload.get('id')) is not int:
        raise FactoryError(f'GitHub {reference}: malformed review response.')
    return ReviewRef(
        id=payload['id'],
        url=str(payload.get('html_url') or ''),
        commit_id=str(payload.get('commit_id') or ''),
        state=str(payload.get('state') or ''),
    )


def _check_review(draft: ReviewDraft) -> None:
    if draft.event not in REVIEW_EVENTS:
        raise FactoryError('GitHub review event must be COMMENT, APPROVE or REQUEST_CHANGES.')
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', draft.commit_id):
        raise FactoryError('GitHub reviews require the full reviewed commit SHA.')


def _issue_patch_arguments(patch: IssuePatch) -> list[str]:
    arguments: list[str] = []
    if patch.title is not None:
        arguments.extend(['--title', patch.title])
    for label in patch.add_labels:
        arguments.extend(['--add-label', label])
    for label in patch.remove_labels:
        arguments.extend(['--remove-label', label])
    for assignee in patch.add_assignees:
        arguments.extend(['--add-assignee', assignee])
    for assignee in patch.remove_assignees:
        arguments.extend(['--remove-assignee', assignee])
    if patch.milestone is not None:
        arguments.extend(['--milestone', patch.milestone])
    if patch.clear_milestone:
        arguments.append('--remove-milestone')
    return arguments


class GitHubCliDelivery:
    provider = 'github'
    transport = 'cli'

    def __init__(self, command_timeout: float = 30):
        self.command_timeout = command_timeout

    def _run(self, arguments: list[str]) -> str:
        return run_command(['gh', *arguments], timeout=self.command_timeout)

    def check_readiness(self) -> None:
        try:
            self._run(['--version'])
        except FactoryError as error:
            raise FactoryError(f'GitHub CLI readiness check failed: {error}') from error

    def _api(self, method: str, endpoint: str, payload: dict) -> object:
        with private_json(payload) as path:
            output = self._run(['api', '--method', method, endpoint, '--input', str(path)])
        try:
            return json.loads(output)
        except ValueError as error:
            raise FactoryError(f'GitHub returned malformed JSON for {endpoint}.') from error

    def issue(self, source: TicketSource, number: int) -> IssueView:
        payload = json.loads(self._run(
            ['issue', 'view', str(number), '--repo', source.reference, '--json',
             'number,title,body,state,url,labels,assignees,milestone,comments']))
        comments = [[item for item in payload.get('comments') or []]]
        for item in comments[0]:
            item.setdefault('user', item.get('author') or {})
        return _issue_view(payload, comments, source.reference)

    def create_issue(self, source: TicketSource, draft: IssueDraft) -> IssueRef:
        arguments = ['issue', 'create', '--repo', source.reference, '--title', draft.title]
        for label in draft.labels:
            arguments.extend(['--label', label])
        for assignee in draft.assignees:
            arguments.extend(['--assignee', assignee])
        if draft.milestone is not None:
            arguments.extend(['--milestone', draft.milestone])
        if draft.body:
            with private_file(draft.body) as path:
                arguments.extend(['--body-file', str(path)])
                url = self._run(arguments)
        else:
            url = self._run([*arguments, '--body', ''])
        number = number_from_url(url, ISSUE_URL, 'GitHub')
        return IssueRef(number, url)

    def update_issue(self, source: TicketSource, number: int,
                     patch: IssuePatch) -> IssueRef:
        arguments = ['issue', 'edit', str(number), '--repo', source.reference,
                     *_issue_patch_arguments(patch)]
        if patch.body is not None:
            with private_file(patch.body) as path:
                self._run([*arguments, '--body-file', str(path)])
        elif len(arguments) > 4:
            self._run(arguments)
        if patch.state is not None:
            if patch.state not in ('open', 'closed'):
                raise FactoryError('Issue state must be "open" or "closed".')
            command = 'close' if patch.state == 'closed' else 'reopen'
            self._run(['issue', command, str(number), '--repo', source.reference])
        payload = json.loads(self._run(
            ['issue', 'view', str(number), '--repo', source.reference,
             '--json', 'number,url']))
        return _issue_ref(payload, source.reference)

    def create_comment(self, source: TicketSource, number: int, body: str) -> CommentRef:
        with private_file(body) as path:
            url = self._run(['issue', 'comment', str(number), '--repo', source.reference,
                             '--body-file', str(path)])
        return CommentRef(comment_id_from_url(url), url)

    def edit_comment(self, source: TicketSource, number: int, comment_id: int,
                     body: str) -> None:
        payload = self._api('PATCH', f'repos/{source.reference}/issues/comments/{comment_id}',
                            {'body': body})
        if not isinstance(payload, dict) or payload.get('id') != comment_id:
            raise FactoryError('GitHub did not confirm the edited comment.')

    def create_pull_request(self, source: TicketSource,
                            draft: PullRequestDraft) -> PullRequestRef:
        arguments = ['pr', 'create', '--repo', source.reference, '--base', draft.base,
                     '--head', draft.head, '--title', draft.title]
        if draft.draft:
            arguments.append('--draft')
        if draft.body:
            with private_file(draft.body) as path:
                url = self._run([*arguments, '--body-file', str(path)])
        else:
            url = self._run([*arguments, '--body', ''])
        number = number_from_url(url, PULL_URL, 'GitHub')
        return replace(self.pull_request(source, number), url=url)

    def pull_request(self, source: TicketSource, number: int) -> PullRequestRef:
        payload = json.loads(self._run(
            ['pr', 'view', str(number), '--repo', source.reference, '--json',
             'number,url,state,headRefName,baseRefName,mergedAt,mergeCommit']))
        return _pull_ref(payload, source.reference)

    def create_review(self, source: TicketSource, number: int,
                      draft: ReviewDraft) -> ReviewRef:
        _check_review(draft)
        payload = self._api(
            'POST', f'repos/{source.reference}/pulls/{number}/reviews',
            {'commit_id': draft.commit_id, 'event': draft.event, 'body': draft.body})
        return _review_ref(payload, source.reference)

    def list_reviews(self, source: TicketSource, number: int) -> tuple[ReviewRef, ...]:
        output = self._run(['api', f'repos/{source.reference}/pulls/{number}/reviews'
                            '?per_page=100', '--paginate', '--slurp'])
        pages = json.loads(output)
        if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
            raise FactoryError('GitHub returned malformed review pages.')
        return tuple(_review_ref(item, source.reference)
                     for page in pages for item in page)

    def merge_pull_request(self, source: TicketSource, number: int,
                           request: MergeRequest) -> MergeResult:
        if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', request.expected_head):
            raise FactoryError('GitHub merges require the verified expected head SHA.')
        if request.method not in ('merge', 'squash', 'rebase'):
            raise FactoryError('GitHub merge method must be merge, squash or rebase.')
        arguments = ['pr', 'merge', str(number), '--repo', source.reference,
                     f'--{request.method}', '--match-head-commit', request.expected_head]
        if request.title is not None:
            arguments.extend(['--subject', request.title])
        if request.message is not None:
            arguments.extend(['--body', request.message])
        self._run(arguments)
        result = self.pull_request(source, number)
        if not result.merged:
            raise FactoryError('GitHub did not confirm the merge; inspect the pull request.')
        return MergeResult(True, result.merge_commit, f'Merged #{number}.')


class GitHubApiDelivery:
    provider = 'github'
    transport = 'api'

    def __init__(self, client: HttpClient):
        self.client = client

    def check_readiness(self) -> None:
        self.client.check_readiness()

    def _milestone_number(self, reference: str, title: str) -> int:
        pages = self.client.pages(f'repos/{reference}/milestones',
                                  {'state': 'all', 'per_page': GITHUB_PAGE_LIMIT})
        matches = [item for page in pages for item in page
                   if isinstance(item, dict) and item.get('title') == title]
        if len(matches) != 1 or type(matches[0].get('number')) is not int:
            raise FactoryError(f'GitHub milestone {title!r} is missing or ambiguous.')
        return matches[0]['number']

    def _issue(self, reference: str, number: int) -> dict:
        payload = self.client.get(f'repos/{reference}/issues/{number}')
        if not isinstance(payload, dict):
            raise FactoryError(f'GitHub {reference}: malformed issue response.')
        return payload

    def issue(self, source: TicketSource, number: int) -> IssueView:
        payload = self.client.get(f'repos/{source.reference}/issues/{number}')
        comments = self.client.pages(f'repos/{source.reference}/issues/{number}/comments',
                                     {'per_page': GITHUB_PAGE_LIMIT})
        return _issue_view(payload, comments, source.reference)

    def create_issue(self, source: TicketSource, draft: IssueDraft) -> IssueRef:
        payload = {'title': draft.title, 'body': draft.body, 'labels': list(draft.labels),
                   'assignees': list(draft.assignees)}
        if draft.milestone is not None:
            payload['milestone'] = self._milestone_number(source.reference, draft.milestone)
        return _issue_ref(self.client.post(f'repos/{source.reference}/issues', payload),
                          source.reference)

    def update_issue(self, source: TicketSource, number: int,
                     patch: IssuePatch) -> IssueRef:
        current = self._issue(source.reference, number)
        payload: dict = {}
        if patch.title is not None:
            payload['title'] = patch.title
        if patch.body is not None:
            payload['body'] = patch.body
        if patch.state is not None:
            if patch.state not in ('open', 'closed'):
                raise FactoryError('Issue state must be "open" or "closed".')
            payload['state'] = patch.state
        if patch.milestone is not None:
            payload['milestone'] = self._milestone_number(source.reference, patch.milestone)
        elif patch.clear_milestone:
            payload['milestone'] = None
        if patch.add_assignees or patch.remove_assignees:
            assignees = {item['login'] for item in current.get('assignees') or []}
            assignees.update(patch.add_assignees)
            assignees.difference_update(patch.remove_assignees)
            payload['assignees'] = sorted(assignees)
        if payload:
            self.client.patch(f'repos/{source.reference}/issues/{number}', payload)
        for label in patch.add_labels:
            self.client.post(f'repos/{source.reference}/issues/{number}/labels',
                             {'labels': [label]})
        for label in patch.remove_labels:
            self.client.delete(
                f'repos/{source.reference}/issues/{number}/labels/'
                f'{quote(label, safe="")}')
        return _issue_ref(self._issue(source.reference, number), source.reference)

    def create_comment(self, source: TicketSource, number: int, body: str) -> CommentRef:
        payload = self.client.post(f'repos/{source.reference}/issues/{number}/comments',
                                   {'body': body})
        if not isinstance(payload, dict) or type(payload.get('id')) is not int:
            raise FactoryError('GitHub returned a malformed comment response.')
        return CommentRef(payload['id'], str(payload.get('html_url') or ''))

    def edit_comment(self, source: TicketSource, number: int, comment_id: int,
                     body: str) -> None:
        payload = self.client.patch(
            f'repos/{source.reference}/issues/comments/{comment_id}', {'body': body})
        if not isinstance(payload, dict) or payload.get('id') != comment_id:
            raise FactoryError('GitHub did not confirm the edited comment.')

    def create_pull_request(self, source: TicketSource,
                            draft: PullRequestDraft) -> PullRequestRef:
        return _pull_ref(self.client.post(f'repos/{source.reference}/pulls', {
            'title': draft.title, 'body': draft.body, 'base': draft.base,
            'head': draft.head, 'draft': draft.draft}), source.reference)

    def pull_request(self, source: TicketSource, number: int) -> PullRequestRef:
        return _pull_ref(self.client.get(f'repos/{source.reference}/pulls/{number}'),
                         source.reference)

    def create_review(self, source: TicketSource, number: int,
                      draft: ReviewDraft) -> ReviewRef:
        _check_review(draft)
        return _review_ref(self.client.post(
            f'repos/{source.reference}/pulls/{number}/reviews',
            {'commit_id': draft.commit_id, 'event': draft.event, 'body': draft.body}),
            source.reference)

    def list_reviews(self, source: TicketSource, number: int) -> tuple[ReviewRef, ...]:
        pages = self.client.pages(f'repos/{source.reference}/pulls/{number}/reviews',
                                  {'per_page': GITHUB_PAGE_LIMIT})
        return tuple(_review_ref(item, source.reference)
                     for page in pages for item in page)

    def merge_pull_request(self, source: TicketSource, number: int,
                           request: MergeRequest) -> MergeResult:
        if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', request.expected_head):
            raise FactoryError('GitHub merges require the verified expected head SHA.')
        if request.method not in ('merge', 'squash', 'rebase'):
            raise FactoryError('GitHub merge method must be merge, squash or rebase.')
        payload = {'merge_method': request.method, 'sha': request.expected_head}
        if request.title is not None:
            payload['commit_title'] = request.title
        if request.message is not None:
            payload['commit_message'] = request.message
        result = self.client.put(
            f'repos/{source.reference}/pulls/{number}/merge', payload)
        if not isinstance(result, dict) or result.get('merged') is not True:
            raise FactoryError('GitHub did not confirm the merge; inspect the pull request.')
        return MergeResult(True, str(result.get('sha') or ''), str(result.get('message') or ''))

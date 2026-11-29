"""Forgejo delivery over the REST API and forgejo-cli, with explicit CLI limits.

``fj`` 0.7.0 can create and edit issues, comments and pull requests. It cannot
submit a review (only list or request one), and it cannot pin an expected head
when merging. Those two operations fail over the CLI transport instead of
falling back to REST. PR inspection also fails: ``fj`` has no machine-readable
output, so the factory cannot verify state, head or merge commit safely.
"""
import re

from forgetful_factory.forge.adapters.delivery import private_file, text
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
from forgetful_factory.shared.command import run_command_output
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import FORGEJO_PAGE_LIMIT, HttpClient
from forgetful_factory.ticketing.model import TicketSource

REVIEW_EVENTS = {'COMMENT': 'COMMENT', 'APPROVE': 'APPROVED',
                 'REQUEST_CHANGES': 'REQUEST_CHANGES'}
SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')


def _issue_ref(payload: object, reference: str) -> IssueRef:
    if not isinstance(payload, dict) or type(payload.get('number')) is not int:
        raise FactoryError(f'Forgejo {reference}: malformed issue response.')
    return IssueRef(payload['number'], text(payload.get('html_url'), 'Forgejo issue URL'))


def _pull_ref(payload: object, reference: str) -> PullRequestRef:
    if not isinstance(payload, dict) or type(payload.get('number')) is not int:
        raise FactoryError(f'Forgejo {reference}: malformed pull request response.')
    head = payload.get('head') or {}
    base = payload.get('base') or {}
    return PullRequestRef(
        number=payload['number'],
        url=text(payload.get('html_url'), 'Forgejo pull request URL'),
        state=str(payload.get('state') or '').lower(),
        head=str(head.get('ref') or ''),
        base=str(base.get('ref') or ''),
        merged=payload.get('merged') is True,
        merge_commit=str(payload.get('merge_commit_sha') or ''),
    )


def _comment_views(pages: object, reference: str) -> tuple[CommentView, ...]:
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise FactoryError(f'Forgejo {reference}: malformed comment pages.')
    result = []
    for page in pages:
        for item in page:
            if not isinstance(item, dict):
                raise FactoryError(f'Forgejo {reference}: malformed comment.')
            author = (item.get('user') or {}).get('login') or ''
            result.append(CommentView(item.get('id') if type(item.get('id')) is int else None,
                                      str(item.get('body') or ''), str(author)))
    return tuple(result)


def _issue_view(payload: object, comments: object, reference: str) -> IssueView:
    if not isinstance(payload, dict) or type(payload.get('number')) is not int:
        raise FactoryError(f'Forgejo {reference}: malformed issue response.')
    milestone = payload.get('milestone') or {}
    return IssueView(
        number=payload['number'],
        title=text(payload.get('title'), 'Forgejo issue title'),
        url=text(payload.get('html_url'), 'Forgejo issue URL'),
        state=str(payload.get('state') or '').lower(),
        body=str(payload.get('body') or ''),
        labels=tuple(str(label.get('name')) for label in payload.get('labels') or []),
        assignees=tuple(str(item.get('login')) for item in payload.get('assignees') or []),
        milestone=milestone.get('title'),
        comments=_comment_views(comments, reference),
    )


def _review_ref(payload: object, reference: str) -> ReviewRef:
    if not isinstance(payload, dict) or type(payload.get('id')) is not int:
        raise FactoryError(f'Forgejo {reference}: malformed review response.')
    return ReviewRef(
        id=payload['id'],
        url=str(payload.get('html_url') or ''),
        commit_id=str(payload.get('commit_id') or ''),
        state=str(payload.get('state') or ''),
    )


class ForgejoApiDelivery:
    provider = 'forgejo'
    transport = 'api'

    def __init__(self, client: HttpClient):
        self.client = client

    def check_readiness(self) -> None:
        self.client.check_readiness()

    def _labels(self, reference: str) -> dict[str, int]:
        pages = self.client.pages(f'repos/{reference}/labels', {'limit': FORGEJO_PAGE_LIMIT})
        result = {}
        for page in pages:
            for item in page:
                if isinstance(item, dict) and type(item.get('id')) is int:
                    result[str(item.get('name', '')).casefold()] = item['id']
        return result

    def _label_ids(self, reference: str, names: tuple[str, ...]) -> list[int]:
        known = self._labels(reference)
        missing = [name for name in names if name.casefold() not in known]
        if missing:
            raise FactoryError(f'Forgejo {reference}: unknown labels {missing}.')
        return [known[name.casefold()] for name in names]

    def _milestone_id(self, reference: str, title: str) -> int:
        pages = self.client.pages(f'repos/{reference}/milestones',
                                  {'state': 'all', 'limit': FORGEJO_PAGE_LIMIT})
        matches = [item for page in pages for item in page
                   if isinstance(item, dict) and item.get('title') == title]
        if len(matches) != 1 or type(matches[0].get('id')) is not int:
            raise FactoryError(f'Forgejo milestone {title!r} is missing or ambiguous.')
        return matches[0]['id']

    def _issue(self, reference: str, number: int) -> dict:
        payload = self.client.get(f'repos/{reference}/issues/{number}')
        if not isinstance(payload, dict):
            raise FactoryError(f'Forgejo {reference}: malformed issue response.')
        return payload

    def issue(self, source: TicketSource, number: int) -> IssueView:
        payload = self.client.get(f'repos/{source.reference}/issues/{number}')
        comments = self.client.pages(f'repos/{source.reference}/issues/{number}/comments',
                                     {'limit': FORGEJO_PAGE_LIMIT})
        return _issue_view(payload, comments, source.reference)

    def create_issue(self, source: TicketSource, draft: IssueDraft) -> IssueRef:
        payload = {'title': draft.title, 'body': draft.body,
                   'labels': self._label_ids(source.reference, draft.labels),
                   'assignees': list(draft.assignees)}
        if draft.milestone is not None:
            payload['milestone'] = self._milestone_id(source.reference, draft.milestone)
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
            payload['milestone'] = self._milestone_id(source.reference, patch.milestone)
        elif patch.clear_milestone:
            payload['milestone'] = 0
        if patch.add_assignees or patch.remove_assignees:
            assignees = {item['login'] for item in current.get('assignees') or []}
            assignees.update(patch.add_assignees)
            assignees.difference_update(patch.remove_assignees)
            payload['assignees'] = sorted(assignees)
        # Resolve added labels before any write, so an unknown name cannot leave
        # the issue half-updated. An update without label changes must not need
        # label-read permission.
        add = self._label_ids(source.reference, patch.add_labels) if patch.add_labels else []
        if payload:
            self.client.patch(f'repos/{source.reference}/issues/{number}', payload)
        if patch.add_labels or patch.remove_labels:
            current_labels = {label['name'].casefold(): label['id']
                              for label in current.get('labels') or []}
            remove = {current_labels[name.casefold()] for name in patch.remove_labels
                      if name.casefold() in current_labels}
            labels = (set(current_labels.values()) | set(add)) - remove
            self.client.put(f'repos/{source.reference}/issues/{number}/labels',
                            {'labels': sorted(labels)})
        return _issue_ref(self._issue(source.reference, number), source.reference)

    def create_comment(self, source: TicketSource, number: int, body: str) -> CommentRef:
        payload = self.client.post(f'repos/{source.reference}/issues/{number}/comments',
                                   {'body': body})
        if not isinstance(payload, dict) or type(payload.get('id')) is not int:
            raise FactoryError('Forgejo returned a malformed comment response.')
        return CommentRef(payload['id'], str(payload.get('html_url') or ''))

    def edit_comment(self, source: TicketSource, number: int, comment_id: int,
                     body: str) -> None:
        payload = self.client.patch(
            f'repos/{source.reference}/issues/comments/{comment_id}', {'body': body})
        if not isinstance(payload, dict) or payload.get('id') != comment_id:
            raise FactoryError('Forgejo did not confirm the edited comment.')

    def create_pull_request(self, source: TicketSource,
                            draft: PullRequestDraft) -> PullRequestRef:
        title = f'WIP: {draft.title}' if draft.draft else draft.title
        return _pull_ref(self.client.post(f'repos/{source.reference}/pulls', {
            'title': title, 'body': draft.body, 'base': draft.base,
            'head': draft.head}), source.reference)

    def pull_request(self, source: TicketSource, number: int) -> PullRequestRef:
        return _pull_ref(self.client.get(f'repos/{source.reference}/pulls/{number}'),
                         source.reference)

    def create_review(self, source: TicketSource, number: int,
                      draft: ReviewDraft) -> ReviewRef:
        if not SHA.fullmatch(draft.commit_id):
            raise FactoryError('Forgejo reviews require the full reviewed commit SHA.')
        try:
            event = REVIEW_EVENTS[draft.event]
        except KeyError:
            raise FactoryError('Forgejo review event must be COMMENT, APPROVE or '
                               'REQUEST_CHANGES.') from None
        return _review_ref(self.client.post(
            f'repos/{source.reference}/pulls/{number}/reviews',
            {'commit_id': draft.commit_id, 'event': event, 'body': draft.body}),
            source.reference)

    def list_reviews(self, source: TicketSource, number: int) -> tuple[ReviewRef, ...]:
        pages = self.client.pages(f'repos/{source.reference}/pulls/{number}/reviews',
                                  {'limit': FORGEJO_PAGE_LIMIT})
        return tuple(_review_ref(item, source.reference)
                     for page in pages for item in page)

    def merge_pull_request(self, source: TicketSource, number: int,
                           request: MergeRequest) -> MergeResult:
        if not SHA.fullmatch(request.expected_head):
            raise FactoryError('Forgejo merges require the verified expected head SHA.')
        if request.method not in ('merge', 'squash', 'rebase'):
            raise FactoryError('Forgejo merge method must be merge, squash or rebase.')
        payload = {'Do': request.method, 'head_commit_id': request.expected_head,
                   'DeleteBranchAfterMerge': False}
        if request.title is not None:
            payload['MergeTitleField'] = request.title
        if request.message is not None:
            payload['MergeMessageField'] = request.message
        self.client.post(f'repos/{source.reference}/pulls/{number}/merge', payload)
        result = self.pull_request(source, number)
        if not result.merged:
            raise FactoryError('Forgejo did not confirm the merge; inspect the pull request.')
        return MergeResult(True, result.merge_commit, f'Merged #{number}.')


class ForgejoCliDelivery:
    provider = 'forgejo'
    transport = 'cli'

    def __init__(self, host_url: str, command_timeout: float = 30):
        self.host_url = host_url.rstrip('/')
        self.command_timeout = command_timeout

    def check_readiness(self) -> None:
        try:
            output = run_command_output(['fj', '--help'], timeout=self.command_timeout)
        except FactoryError as error:
            raise FactoryError(f'Forgejo CLI readiness check failed: {error}') from error
        if 'issue' not in output.stdout or 'pr' not in output.stdout:
            raise FactoryError('forgejo-cli must support fj issue and fj pr; install or '
                               'upgrade fj, then retry.')

    def _run(self, arguments: list[str]):
        return run_command_output(['fj', *arguments, '-H', self.host_url],
                                  timeout=self.command_timeout)

    def _issue_url(self, reference: str, number: int) -> str:
        return f'{self.host_url}/{reference}/issues/{number}'

    def _pull_url(self, reference: str, number: int) -> str:
        return f'{self.host_url}/{reference}/pulls/{number}'

    def _unsupported(self, operation: str, reason: str) -> FactoryError:
        return FactoryError(
            f'forgejo-cli 0.7.0 cannot {operation}: {reason}. '
            'Set work_tracking.forgejo = "api" to use this operation.')

    def issue(self, source: TicketSource, number: int) -> IssueView:
        raise self._unsupported(
            'read an issue and its comments in a stable form',
            'its output is rendered human text')

    def create_issue(self, source: TicketSource, draft: IssueDraft) -> IssueRef:
        arguments = ['issue', 'create', draft.title, '-r', source.reference]
        if draft.milestone is not None:
            arguments.extend(['--milestone', draft.milestone])
        with private_file(draft.body) as path:
            output = self._run([*arguments, '--body-file', str(path)])
        match = re.search(r'created issue #(?P<number>[0-9]+):', output.stderr)
        if match is None:
            raise FactoryError('forgejo-cli did not report the created issue number.')
        number = int(match.group('number'))
        for label in draft.labels:
            self._run(['issue', 'edit', str(number), 'labels', '-a', label])
        if draft.assignees:
            self._run(['issue', 'assign', str(number), *draft.assignees])
        return IssueRef(number, self._issue_url(source.reference, number))

    def update_issue(self, source: TicketSource, number: int,
                     patch: IssuePatch) -> IssueRef:
        target = str(number)
        if patch.title is not None:
            self._run(['issue', 'edit', target, 'title', '--', patch.title])
        if patch.body is not None:
            self._run(['issue', 'edit', target, 'body', '--', patch.body])
        if patch.add_labels or patch.remove_labels:
            arguments = ['issue', 'edit', target, 'labels']
            for label in patch.add_labels:
                arguments.extend(['-a', label])
            for label in patch.remove_labels:
                arguments.extend(['-r', label])
            self._run(arguments)
        if patch.milestone is not None:
            self._run(['issue', 'edit', target, 'milestone', patch.milestone])
        elif patch.clear_milestone:
            self._run(['issue', 'edit', target, 'milestone', '--unset'])
        if patch.add_assignees:
            self._run(['issue', 'assign', target, *patch.add_assignees])
        if patch.remove_assignees:
            self._run(['issue', 'unassign', target, *patch.remove_assignees])
        if patch.state is not None:
            if patch.state == 'closed':
                self._run(['issue', 'close', target])
            elif patch.state == 'open':
                raise self._unsupported(
                    'reopen an issue', 'it has only a close command')
            else:
                raise FactoryError('Issue state must be "open" or "closed".')
        return IssueRef(number, self._issue_url(source.reference, number))

    def create_comment(self, source: TicketSource, number: int, body: str) -> CommentRef:
        with private_file(body) as path:
            self._run(['issue', 'comment', str(number), '--body-file', str(path)])
        # forgejo-cli prints no comment identifier; the listing position is the
        # only handle it exposes for a later edit.
        return CommentRef(None, '')

    def edit_comment(self, source: TicketSource, number: int, comment_id: int,
                     body: str) -> None:
        self._run(['issue', 'edit', str(number), 'comment', str(comment_id), '--', body])

    def create_pull_request(self, source: TicketSource,
                            draft: PullRequestDraft) -> PullRequestRef:
        title = f'WIP: {draft.title}' if draft.draft else draft.title
        arguments = ['pr', 'create', title, '--base', draft.base, '--head', draft.head,
                     '-r', source.reference]
        with private_file(draft.body) as path:
            output = self._run([*arguments, '--body-file', str(path)])
        match = re.search(r'created pull request #(?P<number>[0-9]+):', output.stdout)
        if match is None:
            raise FactoryError('forgejo-cli did not report the created pull request number.')
        number = int(match.group('number'))
        return PullRequestRef(number, self._pull_url(source.reference, number),
                              state='open', head=draft.head, base=draft.base)

    def pull_request(self, source: TicketSource, number: int) -> PullRequestRef:
        raise self._unsupported(
            'inspect a pull request safely',
            'its output is human text with no state, head or merge commit contract')

    def create_review(self, source: TicketSource, number: int,
                      draft: ReviewDraft) -> ReviewRef:
        raise self._unsupported(
            'submit a review', 'it has no review submission command')

    def list_reviews(self, source: TicketSource, number: int) -> tuple[ReviewRef, ...]:
        raise self._unsupported(
            'list reviews in a stable form', 'it prints human text only')

    def merge_pull_request(self, source: TicketSource, number: int,
                           request: MergeRequest) -> MergeResult:
        raise self._unsupported(
            'merge with an expected head',
            'it has no match-head-commit option and reports no machine-readable merge commit')

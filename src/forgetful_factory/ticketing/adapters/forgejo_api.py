"""Forgejo work tracking over the REST API.

Forgejo's API is Gitea-derived and not identical across versions. The parsing
policy here is deliberately tiered: identity and routing fields (number, title,
URL, state, label names) fail the whole read, while optional enrichment (body,
assignees, milestone, comment timestamps) is coerced to a safe value and
reported once. GitHub keeps its own stricter policy; see ``github/parse.py``.
"""
import re
from typing import Callable

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import FORGEJO_PAGE_LIMIT, HttpClient
from forgetful_factory.ticketing.model import Label, TicketSource
from forgetful_factory.ticketing.services.model import ISSUE, PULL, Comment, WorkItem

PROVIDER = 'forgejo'
_NAME = r'[A-Za-z0-9_.-]+'
REPOSITORY = re.compile(rf'{_NAME}/{_NAME}')
MILESTONE_FIELDS = ('id', 'title', 'description', 'state', 'due_on')


def valid_reference(reference: str) -> bool:
    return (REPOSITORY.fullmatch(reference) is not None
            and all(part not in ('.', '..') for part in reference.split('/')))


class ForgejoApiBackend:
    provider = PROVIDER
    transport = 'api'

    def __init__(self, client: HttpClient, report: Callable[[str], None] | None = None):
        self.client = client
        self._report = report or (lambda message: None)
        self._reported: set[str] = set()

    def check_readiness(self) -> None:
        self.client.check_readiness()

    def validate_source(self, source: TicketSource) -> None:
        if not valid_reference(source.reference):
            raise FactoryError(f'Invalid Forgejo work source {source.reference!r}.')

    def _warn(self, message: str) -> None:
        if message not in self._reported:
            self._reported.add(message)
            self._report(message)

    def check_access(self, reference: str) -> None:
        result = self.client.get(f'repos/{reference}')
        if not isinstance(result, dict) or not isinstance(result.get('full_name'), str):
            raise FactoryError(f'Forgejo {reference}: malformed repository JSON response.')

    def list_labels(self, reference: str) -> tuple[Label, ...]:
        # No `page` parameter: Forgejo returns every label when page is absent,
        # and the label endpoint sends no Link header to follow.
        pages = self.client.pages(f'repos/{reference}/labels', {'limit': FORGEJO_PAGE_LIMIT})
        result = []
        for page in pages:
            for item in page:
                if not isinstance(item, dict) or not isinstance(item.get('name'), str):
                    raise FactoryError(f'Forgejo {reference}: malformed label JSON response.')
                result.append(Label(item['name']))
        return tuple(result)

    def create_label(self, reference: str, label: Label) -> None:
        # Forgejo requires the leading '#' in a label colour.
        result = self.client.post(f'repos/{reference}/labels', {
            'name': label.name, 'color': '#ededed', 'description': 'Factory work'})
        if not isinstance(result, dict) or not isinstance(result.get('name'), str):
            raise FactoryError(
                f'Forgejo {reference}: malformed label creation JSON response.')
        if result['name'].casefold() != label.name.casefold():
            raise FactoryError(f'Forgejo {reference}: unexpected created label name.')

    def list_items(self, reference: str) -> tuple[WorkItem, ...]:
        pages = self.client.pages(f'repos/{reference}/issues', {
            'state': 'open', 'type': 'issues', 'limit': FORGEJO_PAGE_LIMIT})
        result = []
        for page in pages:
            for item in page:
                if not isinstance(item, dict):
                    raise FactoryError(f'Forgejo {reference}: malformed issue JSON.')
                result.append(self._work_item(reference, item))
        return tuple(result)

    def comments(self, reference: str, number: int) -> tuple[Comment, ...]:
        pages = self.client.pages(f'repos/{reference}/issues/{number}/comments',
                                  {'limit': FORGEJO_PAGE_LIMIT})
        collected: list[tuple[int | None, str, str]] = []
        for page in pages:
            for item in page:
                if not isinstance(item, dict):
                    raise FactoryError(f'Forgejo {reference}: malformed comment JSON.')
                identifier = item.get('id')
                body = item.get('body')
                updated = item.get('updated_at')
                if not isinstance(body, str):
                    self._warn(f'Forgejo {reference}#{number}: a comment has no text body.')
                    body = ''
                if not isinstance(updated, str):
                    updated = ''
                collected.append((identifier if type(identifier) is int and identifier > 0
                                  else None, body, updated))
        used = {identifier for identifier, _, _ in collected if identifier is not None}
        fallback = max(used, default=0)
        result = []
        for identifier, body, updated in collected:
            if identifier is None:
                fallback += 1
                identifier = fallback
            result.append(Comment(identifier, body, updated))
        result.sort(key=lambda comment: comment.number)
        return tuple(result)

    def _work_item(self, reference: str, item: dict) -> WorkItem:
        number = item.get('number')
        title = item.get('title')
        url = item.get('html_url')
        state = item.get('state')
        labels = item.get('labels')
        identity_ok = (type(number) is int and number > 0 and isinstance(title, str)
                       and isinstance(url, str) and state in ('open', 'closed')
                       and isinstance(labels, list)
                       and all(isinstance(label, dict) and isinstance(label.get('name'), str)
                               for label in labels))
        if not identity_ok:
            raise FactoryError(f'Forgejo {reference}: malformed issue JSON.')
        body = item.get('body')
        if body is not None and not isinstance(body, str):
            self._warn(f'Forgejo {reference}#{number}: ignored a non-text issue body.')
        assignees = item.get('assignees')
        if assignees is not None and not (
                isinstance(assignees, list)
                and all(isinstance(user, dict) and isinstance(user.get('login'), str)
                        for user in assignees)):
            self._warn(f'Forgejo {reference}#{number}: ignored malformed assignees.')
            assignees = None
        milestone = item.get('milestone')
        if milestone is not None and not isinstance(milestone, dict):
            self._warn(f'Forgejo {reference}#{number}: ignored a malformed milestone.')
            milestone = None
        return WorkItem(
            number=number, title=title, url=url, state=state,
            kind=PULL if 'pull_request' in item and item['pull_request'] else ISSUE,
            body=body if isinstance(body, str) else '',
            labels=tuple(label['name'] for label in labels),
            assignees=tuple(user['login'] for user in assignees or ()),
            milestone=(tuple((key, milestone.get(key)) for key in MILESTONE_FIELDS)
                       if milestone is not None else ()),
        )



"""GitHub issue and comment shapes, shared by the CLI and REST transports.

GitHub's responses are validated field by field and a deviation fails the read.
That is the incumbent behaviour and it is deliberate: a GitHub field the tool
does not understand is treated as a change in the contract, not as noise.
"""
import json
import re

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.services.model import ISSUE, PULL, Comment, WorkItem

API_ROOT = 'https://api.github.com'
REFERENCE = re.compile(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+')
MILESTONE_FIELDS = ('number', 'title', 'description', 'due_on', 'state')


def validate_issue(reference: str, item: dict) -> None:
    valid = (type(item.get('number')) is int and item['number'] > 0
             and isinstance(item.get('title'), str)
             and isinstance(item.get('html_url'), str)
             and item.get('state') in ('open', 'closed')
             and isinstance(item.get('labels'), list)
             and (item.get('body') is None or isinstance(item.get('body'), str))
             and isinstance(item.get('assignees', []), list)
             and all(isinstance(assignee, dict) and isinstance(assignee.get('login'), str)
                     for assignee in item.get('assignees', []))
             and (item.get('milestone') is None or isinstance(item['milestone'], dict))
             and (item.get('type') is None or isinstance(item['type'], dict))
             and all(isinstance(label, dict) and isinstance(label.get('name'), str)
                     for label in item['labels']))
    if not valid:
        raise FactoryError(f'GitHub {reference}: malformed issue JSON.')


def work_item(reference: str, item: dict) -> WorkItem:
    validate_issue(reference, item)
    milestone = item.get('milestone')
    return WorkItem(
        number=item['number'],
        title=item['title'],
        url=item['html_url'],
        state=item['state'],
        kind=PULL if 'pull_request' in item else ISSUE,
        body=item.get('body') or '',
        labels=tuple(label['name'] for label in item['labels']),
        assignees=tuple(assignee['login'] for assignee in item.get('assignees', [])),
        milestone=(tuple((key, milestone.get(key)) for key in MILESTONE_FIELDS)
                   if milestone is not None else ()),
        extra=(('state_reason', item.get('state_reason')),
               ('type', (item.get('type') or {}).get('name'))),
    )


def comment(reference: str, item: dict, *, issue_url: str) -> Comment:
    url = item.get('issue_url')
    if (not isinstance(url, str) or url.casefold() != issue_url.casefold()
            or type(item.get('id')) is not int or item['id'] < 1
            or not isinstance(item.get('body'), str)
            or not isinstance(item.get('updated_at'), str)
            or not item['updated_at']):
        raise FactoryError(f'GitHub {reference}: malformed comment JSON.')
    return Comment(item['id'], item['body'], item['updated_at'])


def comment_pages(reference: str, pages: object, *, issue_url: str) -> tuple[Comment, ...]:
    if not isinstance(pages, list) or not pages or any(
            not isinstance(page, list) for page in pages):
        raise FactoryError(f'GitHub {reference}: malformed comment pages JSON.')
    result: list[Comment] = []
    seen: set[int] = set()
    for page in pages:
        for item in page:
            if not isinstance(item, dict):
                raise FactoryError(f'GitHub {reference}: malformed comment JSON.')
            parsed = comment(reference, item, issue_url=issue_url)
            if parsed.number in seen:
                raise FactoryError(f'GitHub {reference}: malformed comment JSON.')
            seen.add(parsed.number)
            result.append(parsed)
    result.sort(key=lambda parsed: parsed.number)
    return tuple(result)


def issue_pages(reference: str, pages: object) -> tuple[WorkItem, ...]:
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise FactoryError(f'GitHub {reference}: malformed issue pages JSON.')
    return tuple(work_item(reference, item) for page in pages for item in page)


def label_pages(reference: str, pages: object) -> tuple[str, ...]:
    if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
        raise FactoryError(f'GitHub {reference}: malformed label pages JSON.')
    names = []
    for page in pages:
        for item in page:
            if not isinstance(item, dict) or not isinstance(item.get('name'), str):
                raise FactoryError(f'GitHub {reference}: malformed label JSON response.')
            names.append(item['name'])
    return tuple(names)


def repository_payload(result: object, reference: str) -> None:
    if not isinstance(result, dict) or not isinstance(result.get('full_name'), str):
        raise FactoryError(f'GitHub {reference}: malformed repository JSON response.')


def created_label(result: object, reference: str, label) -> None:
    if not isinstance(result, dict) or not isinstance(result.get('name'), str):
        raise FactoryError(f'GitHub {reference}: malformed label creation JSON response.')
    if result['name'].casefold() != label.name.casefold():
        raise FactoryError(f'GitHub {reference}: unexpected created label name.')


def strict_json(output: str) -> object:
    try:
        return json.loads(output)
    except ValueError as error:
        raise FactoryError(f'malformed JSON: {error}') from error

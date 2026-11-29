"""One work-item record shared by every forge and transport."""
import hashlib
import json
from dataclasses import dataclass

from forgetful_factory.ticketing.model import Ticket, TicketSource

ISSUE = 'issue'
PULL = 'pull'


@dataclass(frozen=True)
class Comment:
    """A comment rendered into the issue revision."""

    number: int
    body: str
    updated_at: str = ''


@dataclass(frozen=True)
class WorkItem:
    """A normalised issue or pull request, before watcher filtering.

    ``extra`` carries provider-specific fields that must still affect the
    revision. ``milestone`` is a tuple of pairs so the record stays hashable.
    """

    number: int
    title: str
    url: str
    state: str
    kind: str = ISSUE
    body: str = ''
    labels: tuple[str, ...] = ()
    assignees: tuple[str, ...] = ()
    milestone: tuple[tuple[str, object], ...] = ()
    extra: tuple[tuple[str, object], ...] = ()
    comments: tuple[Comment, ...] = ()

    @property
    def is_pull(self) -> bool:
        return self.kind == PULL

    @property
    def epic(self) -> bool:
        return any(label.casefold() == 'epic' for label in self.labels)


def revision(item: WorkItem) -> str:
    """Hash every field that should re-notify Foreman when it changes."""
    fields = {
        'title': item.title,
        'body': item.body,
        'state': item.state,
        'labels': sorted(item.labels),
        'assignees': sorted(item.assignees),
        'milestone': sorted(dict(item.milestone).items()),
        'extra': sorted(dict(item.extra).items()),
        'comments': sorted((comment.number, comment.body, comment.updated_at)
                           for comment in item.comments),
    }
    data = json.dumps(fields, sort_keys=True, ensure_ascii=True, default=str,
                      separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


def ticket_from(source: TicketSource, item: WorkItem) -> Ticket:
    """The watched ticket shape: the key is text even when the provider numbers tickets."""
    return Ticket(source, str(item.number), item.title, item.url, item.body,
                  revision(item), item.epic)

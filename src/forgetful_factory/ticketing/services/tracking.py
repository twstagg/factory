"""Shared work-tracking behaviour over one forge and transport."""
from dataclasses import replace
from typing import Protocol

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.model import Label, Ticket, TicketSource
from forgetful_factory.ticketing.services.model import Comment, WorkItem, ticket_from


class TrackerBackend(Protocol):
    """One forge reached over one transport.

    Raw payload interpretation belongs here, together with that forge's
    decision about which malformed fields fail closed. Filtering, revision and
    watcher rules stay in :class:`TrackingService` so the four backends cannot
    drift apart.
    """

    provider: str
    transport: str

    def check_readiness(self) -> None: ...

    def is_key(self, text: str) -> bool: ...

    def could_be_key(self, text: str) -> bool: ...

    def validate_source(self, source: TicketSource) -> None: ...

    def check_access(self, reference: str) -> None: ...

    def list_labels(self, reference: str) -> tuple[Label, ...]: ...

    def create_label(self, reference: str, label: Label) -> None: ...

    def list_items(self, reference: str) -> tuple[WorkItem, ...]: ...

    def comments(self, reference: str, number: int) -> tuple[Comment, ...]: ...


class TrackingService:
    """The domain contract implemented once, over any backend."""

    def __init__(self, backend: TrackerBackend):
        self.backend = backend

    @property
    def provider(self) -> str:
        return self.backend.provider

    @property
    def transport(self) -> str:
        return self.backend.transport

    def describe(self) -> str:
        return f'{self.provider} via {self.transport}'

    def check_readiness(self) -> None:
        self.backend.check_readiness()

    def tracks(self, source: TicketSource) -> bool:
        return source.provider == self.provider

    def is_key(self, text: str) -> bool:
        return self.backend.is_key(text)

    def could_be_key(self, text: str) -> bool:
        return self.backend.could_be_key(text)

    def validate_source(self, source: TicketSource) -> None:
        if source.provider != self.provider:
            raise FactoryError(f'Invalid {self.provider} work source {source.reference!r}.')
        self.backend.validate_source(source)

    def check_access(self, source: TicketSource) -> None:
        self.backend.check_access(self._reference(source))

    def list_labels(self, source: TicketSource) -> tuple[Label, ...]:
        return self.backend.list_labels(self._reference(source))

    def create_label(self, source: TicketSource, label: Label) -> None:
        self.backend.create_label(self._reference(source), label)

    def list_open(self, source: TicketSource, labels: tuple[str, ...]) -> tuple[Ticket, ...]:
        reference = self._reference(source)
        watched = {name.casefold() for name in labels}
        result = []
        for item in self.backend.list_items(reference):
            if item.is_pull or item.state != 'open':
                continue
            if '*' not in watched and not any(
                    label.casefold() in watched for label in item.labels):
                continue
            # Comments only matter for an issue the watcher will notify about,
            # and fetching them is one request per issue on every transport.
            result.append(ticket_from(source, replace(
                item, comments=self.backend.comments(reference, item.number))))
        return tuple(result)

    def _reference(self, source: TicketSource) -> str:
        self.validate_source(source)
        return source.reference

"""Route a ticket source to the provider that carries it."""
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.model import Label, Ticket, TicketSource
from forgetful_factory.ticketing.ports import Ticketing


class TicketingRouter:
    """One Ticketing instance for a factory whose sources may name different providers."""

    def __init__(self, adapters: dict[str, Ticketing]):
        self.adapters = adapters

    @property
    def providers(self) -> frozenset[str]:
        return frozenset(self.adapters)

    def check_ready(self) -> None:
        for adapter in self.adapters.values():
            adapter.check_ready()

    def tracks(self, source: TicketSource) -> bool:
        adapter = self.adapters.get(source.provider)
        if adapter is None:
            return False
        tracks = getattr(adapter, 'tracks', None)
        return tracks(source) if tracks is not None else True

    def is_key(self, text: str) -> bool:
        return any(adapter.is_key(text) for adapter in self.adapters.values())

    def could_be_key(self, text: str) -> bool:
        return any(adapter.could_be_key(text) for adapter in self.adapters.values())

    def validate_source(self, source: TicketSource) -> None:
        self._adapter(source).validate_source(source)

    def check_access(self, source: TicketSource) -> None:
        self._adapter(source).check_access(source)

    def list_labels(self, source: TicketSource) -> tuple[Label, ...]:
        return self._adapter(source).list_labels(source)

    def create_label(self, source: TicketSource, label: Label) -> None:
        self._adapter(source).create_label(source, label)

    def list_open(self, source: TicketSource, labels: tuple[str, ...]) -> tuple[Ticket, ...]:
        return self._adapter(source).list_open(source, labels)

    def _adapter(self, source: TicketSource) -> Ticketing:
        adapter = self.adapters.get(source.provider)
        if adapter is None:
            supported = ', '.join(sorted(self.adapters))
            raise FactoryError(
                f'Unsupported work-tracking provider {source.provider!r}; this integration '
                f'supports {supported}.')
        return adapter

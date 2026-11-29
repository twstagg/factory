"""A repository with no work tracker: it is a worktree, not a ticket source."""
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.model import Label, Ticket, TicketSource


class PlainGitTicketing:
    provider = 'git'
    transport = 'none'

    def check_ready(self) -> None:
        pass

    def tracks(self, source: TicketSource) -> bool:
        return False

    def is_key(self, text: str) -> bool:
        return False

    def could_be_key(self, text: str) -> bool:
        return False

    def validate_source(self, source: TicketSource) -> None:
        if not isinstance(source.reference, str) or not source.reference.strip():
            raise FactoryError(f'Invalid plain Git source {source.reference!r}.')

    def check_access(self, source: TicketSource) -> None:
        pass

    def list_labels(self, source: TicketSource) -> tuple[Label, ...]:
        return ()

    def create_label(self, source: TicketSource, label: Label) -> None:
        raise FactoryError(f'{source.reference} has no work tracker; labels cannot be created.')

    def list_open(self, source: TicketSource, labels: tuple[str, ...]) -> tuple[Ticket, ...]:
        return ()

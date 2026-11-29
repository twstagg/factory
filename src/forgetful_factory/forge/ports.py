from typing import Protocol

from forgetful_factory.forge.model import (
    CommentRef,
    IssueDraft,
    IssuePatch,
    IssueRef,
    IssueView,
    MergeRequest,
    MergeResult,
    PullRequestDraft,
    PullRequestRef,
    RepositoryRef,
    ReviewDraft,
    ReviewRef,
)
from forgetful_factory.ticketing.model import TicketSource


class Forge(Protocol):
    """One code forge: hosts repositories and their change requests."""

    def repository(self, remote: str) -> RepositoryRef:
        """The repository a Git remote names; refuse a remote this forge does not host."""

    def is_change_request(self, repository: RepositoryRef, url: str) -> bool:
        """Whether url is the canonical address of a change request in repository."""

    def explain(self, remote: str) -> str:
        """Why a remote is not this forge's repository; empty when it is."""


class CodeHostingService(Protocol):
    """Writes for one forge over one transport.

    A transport that cannot express an operation must raise a FactoryError
    naming the limitation. It must never silently use another transport.
    """

    provider: str
    transport: str

    def check_readiness(self) -> None: ...

    def issue(self, source: TicketSource, number: int) -> IssueView: ...

    def create_issue(self, source: TicketSource, draft: IssueDraft) -> IssueRef: ...

    def update_issue(self, source: TicketSource, number: int, patch: IssuePatch) -> IssueRef: ...

    def create_comment(self, source: TicketSource, number: int, body: str) -> CommentRef: ...

    def edit_comment(self, source: TicketSource, number: int, comment_id: int,
                     body: str) -> None: ...

    def create_pull_request(self, source: TicketSource,
                            draft: PullRequestDraft) -> PullRequestRef: ...

    def pull_request(self, source: TicketSource, number: int) -> PullRequestRef: ...

    def create_review(self, source: TicketSource, number: int,
                      draft: ReviewDraft) -> ReviewRef: ...

    def list_reviews(self, source: TicketSource, number: int) -> tuple[ReviewRef, ...]: ...

    def merge_pull_request(self, source: TicketSource, number: int,
                           request: MergeRequest) -> MergeResult: ...

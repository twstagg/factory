"""Repositories and change requests on a forge; delivery records are forge-neutral."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RepositoryRef:
    forge: str
    reference: str


ISSUE_OPEN = 'open'
ISSUE_CLOSED = 'closed'
REVIEW_COMMENT = 'COMMENT'
REVIEW_APPROVE = 'APPROVE'
REVIEW_REQUEST_CHANGES = 'REQUEST_CHANGES'
MERGE_METHODS = ('merge', 'squash', 'rebase')


@dataclass(frozen=True)
class IssueDraft:
    title: str
    body: str = ''
    labels: tuple[str, ...] = ()
    assignees: tuple[str, ...] = ()
    milestone: str | None = None


@dataclass(frozen=True)
class IssuePatch:
    title: str | None = None
    body: str | None = None
    state: str | None = None
    add_labels: tuple[str, ...] = ()
    remove_labels: tuple[str, ...] = ()
    add_assignees: tuple[str, ...] = ()
    remove_assignees: tuple[str, ...] = ()
    milestone: str | None = None
    clear_milestone: bool = False


@dataclass(frozen=True)
class IssueRef:
    number: int
    url: str


@dataclass(frozen=True)
class CommentRef:
    id: int | None
    url: str = ''


@dataclass(frozen=True)
class CommentView:
    id: int | None
    body: str
    author: str = ''


@dataclass(frozen=True)
class IssueView:
    number: int
    title: str
    url: str
    state: str
    body: str = ''
    labels: tuple[str, ...] = ()
    assignees: tuple[str, ...] = ()
    milestone: str | None = None
    comments: tuple[CommentView, ...] = ()


@dataclass(frozen=True)
class PullRequestDraft:
    title: str
    base: str
    head: str
    body: str = ''
    draft: bool = False


@dataclass(frozen=True)
class PullRequestRef:
    number: int
    url: str
    state: str = ''
    head: str = ''
    base: str = ''
    merged: bool = False
    merge_commit: str = ''


@dataclass(frozen=True)
class ReviewDraft:
    commit_id: str
    event: str
    body: str = ''


@dataclass(frozen=True)
class ReviewRef:
    id: int
    url: str
    commit_id: str
    state: str


@dataclass(frozen=True)
class MergeRequest:
    method: str
    expected_head: str
    title: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class MergeResult:
    merged: bool
    merge_commit: str = ''
    message: str = ''

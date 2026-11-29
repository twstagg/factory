"""Agent-facing forge delivery commands with a dry-run default."""
import argparse
import json
import os
from dataclasses import asdict
from pathlib import Path

from forgetful_factory.cli.bootstrap import build_code_hosting
from forgetful_factory.cli.deadlines import DeadlinePolicy
from forgetful_factory.configuration import load_configuration
from forgetful_factory.forge.model import (
    IssueDraft,
    IssuePatch,
    MergeRequest,
    PullRequestDraft,
    ReviewDraft,
)
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.model import TicketSource


def default_workspace() -> Path:
    value = os.environ.get('FACTORY_WORKSPACE')
    return Path(value) if value else Path.cwd()


def add_parser(commands) -> None:
    forge = commands.add_parser(
        'forge', help='Read or write forge issues, comments, pull requests and reviews')
    forge.add_argument('--workspace', type=Path, default=default_workspace(),
                       help='Workspace holding .factory/factory.toml')
    forge.add_argument('--repo', help='Configured work source as OWNER/REPO; inferred if unique')
    areas = forge.add_subparsers(dest='forge_area', required=True)
    issue = areas.add_parser('issue', help='Create or update issues and comments')
    issue_commands = issue.add_subparsers(dest='forge_operation', required=True)
    create = issue_commands.add_parser('create', help='Create an issue')
    create.add_argument('--title', required=True)
    _body(create)
    _apply(create)
    create.add_argument('--label', action='append', default=[])
    create.add_argument('--assignee', action='append', default=[])
    create.add_argument('--milestone')
    view_issue = issue_commands.add_parser('view', help='Read an issue and its comments')
    view_issue.add_argument('number', type=int)
    update = issue_commands.add_parser('update', help='Update an issue')
    update.add_argument('number', type=int)
    update.add_argument('--title')
    _body(update)
    update.add_argument('--state', choices=('open', 'closed'))
    update.add_argument('--add-label', action='append', default=[])
    update.add_argument('--remove-label', action='append', default=[])
    update.add_argument('--add-assignee', action='append', default=[])
    update.add_argument('--remove-assignee', action='append', default=[])
    update.add_argument('--milestone')
    update.add_argument('--clear-milestone', action='store_true')
    _apply(update)
    comment = issue_commands.add_parser('comment', help='Post or edit an issue comment')
    comment.add_argument('number', type=int)
    _body(comment)
    comment.add_argument('--edit', type=int, metavar='COMMENT',
                         help='Edit this comment instead of posting a new one')
    _apply(comment)
    pull = areas.add_parser('pr', help='Create, inspect, review or merge pull requests')
    pull_commands = pull.add_subparsers(dest='forge_operation', required=True)
    create_pr = pull_commands.add_parser('create', help='Create a pull request')
    create_pr.add_argument('--title', required=True)
    create_pr.add_argument('--base', required=True)
    create_pr.add_argument('--head', required=True)
    _body(create_pr)
    create_pr.add_argument('--draft', action='store_true')
    _apply(create_pr)
    view = pull_commands.add_parser('view', help='Read pull request state and merge commit')
    view.add_argument('number', type=int)
    review = pull_commands.add_parser('review', help='Submit a review pinned to a commit')
    review.add_argument('number', type=int)
    review.add_argument('--commit', required=True)
    review.add_argument('--event', required=True,
                        choices=('COMMENT', 'APPROVE', 'REQUEST_CHANGES'))
    _body(review)
    _apply(review)
    reviews = pull_commands.add_parser('reviews', help='List submitted reviews')
    reviews.add_argument('number', type=int)
    merge = pull_commands.add_parser('merge', help='Merge with the verified expected head')
    merge.add_argument('number', type=int)
    merge.add_argument('--expected-head', required=True)
    merge.add_argument('--method', required=True, choices=('merge', 'squash', 'rebase'))
    merge.add_argument('--title')
    merge.add_argument('--message')
    _apply(merge)


def _apply(parser) -> None:
    parser.add_argument('--apply', action='store_true',
                        help='Perform the write; without it the command prints a dry run')


def _body(parser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--body', help='Inline text body')
    group.add_argument('--body-file', type=Path, help='Read the text body from this file')


def _read_body(args: argparse.Namespace) -> str:
    if args.body_file is not None:
        return args.body_file.read_text(encoding='utf-8')
    return args.body or ''


def _source(config, repo: str | None) -> TicketSource:
    matches = [repository for repository in config.repository
               if repo is None or repository.work_source.reference.casefold() == repo.casefold()]
    sources = {repository.work_source for repository in matches
               if repository.work_source.provider != 'git'}
    if len(sources) != 1:
        known = sorted({repository.work_source.reference for repository in config.repository})
        raise FactoryError('Select one configured repository with --repo OWNER/REPO; '
                           f'known repositories are {known}.')
    return sources.pop()


def _context(args, workspace: Path, deadlines: DeadlinePolicy):
    config = load_configuration(workspace)
    source = _source(config, args.repo)
    services = build_code_hosting(config, deadlines)
    service = services.get(source.provider)
    if service is None:
        raise FactoryError(f'{source.reference} has no forge delivery; its source '
                           f'provider is {source.provider!r}.')
    return config, source, service


def _emit(operation: str, source: TicketSource, delivery, request: dict,
          *, dry_run: bool, result=None) -> None:
    payload = {'operation': operation, 'dry_run': dry_run, 'provider': source.provider,
               'transport': delivery.transport, 'request': request}
    if not dry_run:
        payload['result'] = asdict(result) if result is not None else None
    print(json.dumps(payload, sort_keys=True, default=str))


def run_forge(args: argparse.Namespace, workspace: Path,
              deadlines: DeadlinePolicy = DeadlinePolicy()) -> int:
    config, source, delivery = _context(args, workspace, deadlines)
    area, operation = args.forge_area, args.forge_operation
    write = ((area == 'issue' and operation in ('create', 'update', 'comment'))
             or (area == 'pr' and operation in ('create', 'review', 'merge')))
    if write and not getattr(args, 'apply', False):
        request = _request(args, operation, source)
        _emit(f'{area}.{operation}', source, delivery, request, dry_run=True)
        return 0
    if write and config.work_tracking.writes != 'apply':
        raise FactoryError(
            'Writing is disabled by configuration (work_tracking.writes = "dry-run"). '
            'Change it to "apply" in .factory/factory.toml, then retry with --apply.')
    delivery.check_readiness()
    request, result = _dispatch(args, source, delivery, area, operation)
    _emit(f'{area}.{operation}', source, delivery, request,
          dry_run=False, result=result)
    return 0


def _request(args: argparse.Namespace, operation: str, source: TicketSource) -> dict:
    if operation == 'create' and args.forge_area == 'issue':
        return {'repo': source.reference, 'title': args.title, 'body': _read_body(args),
                'labels': list(args.label), 'assignees': list(args.assignee),
                'milestone': args.milestone}
    if operation == 'update':
        return {'repo': source.reference, 'number': args.number,
                'patch': asdict(_patch(args))}
    if operation == 'comment':
        return {'repo': source.reference, 'number': args.number, 'body': _read_body(args),
                'comment_id': args.edit}
    if args.forge_area == 'pr' and operation == 'create':
        return {'repo': source.reference, 'draft': asdict(_pull_draft(args))}
    if operation == 'view' or operation == 'reviews':
        return {'repo': source.reference, 'number': args.number}
    if operation == 'review':
        return {'repo': source.reference, 'number': args.number,
                'draft': asdict(_review_draft(args))}
    if operation == 'merge':
        return {'repo': source.reference, 'number': args.number,
                'merge': asdict(_merge(args))}
    raise FactoryError(f'Unsupported forge operation {args.forge_area}.{operation}.')


def _dispatch(args: argparse.Namespace, source: TicketSource, delivery,
              area: str, operation: str):
    request = _request(args, operation, source)
    if area == 'issue' and operation == 'view':
        result = delivery.issue(source, args.number)
    elif area == 'issue' and operation == 'create':
        result = delivery.create_issue(source, IssueDraft(
            args.title, _read_body(args), tuple(args.label), tuple(args.assignee),
            args.milestone))
    elif area == 'issue' and operation == 'update':
        result = delivery.update_issue(source, args.number, _patch(args))
    elif area == 'issue' and operation == 'comment':
        if args.edit is not None:
            delivery.edit_comment(source, args.number, args.edit, _read_body(args))
            result = None
        else:
            result = delivery.create_comment(source, args.number, _read_body(args))
    elif area == 'pr' and operation == 'create':
        result = delivery.create_pull_request(source, _pull_draft(args))
    elif area == 'pr' and operation == 'view':
        result = delivery.pull_request(source, args.number)
    elif area == 'pr' and operation == 'review':
        result = delivery.create_review(source, args.number, _review_draft(args))
    elif area == 'pr' and operation == 'reviews':
        return request, delivery.list_reviews(source, args.number)
    elif area == 'pr' and operation == 'merge':
        result = delivery.merge_pull_request(source, args.number, _merge(args))
    else:
        raise FactoryError(f'Unsupported forge operation {area}.{operation}.')
    return request, result


def _patch(args: argparse.Namespace) -> IssuePatch:
    patch = IssuePatch(
        title=args.title, body=_read_body(args) if args.body is not None
        or args.body_file is not None else None,
        state=args.state, add_labels=tuple(args.add_label),
        remove_labels=tuple(args.remove_label), add_assignees=tuple(args.add_assignee),
        remove_assignees=tuple(args.remove_assignee), milestone=args.milestone,
        clear_milestone=args.clear_milestone)
    if (patch.milestone is not None and patch.clear_milestone):
        raise FactoryError('Use either --milestone or --clear-milestone, not both.')
    if not any((patch.title is not None, patch.body is not None, patch.state is not None,
                patch.add_labels, patch.remove_labels, patch.add_assignees,
                patch.remove_assignees, patch.milestone is not None,
                patch.clear_milestone)):
        raise FactoryError('No issue changes were supplied.')
    return patch


def _pull_draft(args: argparse.Namespace) -> PullRequestDraft:
    return PullRequestDraft(args.title, args.base, args.head, _read_body(args), args.draft)


def _review_draft(args: argparse.Namespace) -> ReviewDraft:
    return ReviewDraft(args.commit, args.event, _read_body(args))


def _merge(args: argparse.Namespace) -> MergeRequest:
    return MergeRequest(args.method, args.expected_head, args.title, args.message)

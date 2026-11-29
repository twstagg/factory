"""Forgejo work tracking through the forgejo-cli command.

``fj`` 0.7.0 has no machine-readable output. This transport parses its minimal
rendering (the form it uses whenever stdout is not a terminal), so a rendering
change fails loudly rather than silently returning partial data. Two fidelity
limits are deliberate and documented: issue bodies lose only their trailing
newline and CRLF endings, and comments have no id or timestamp, so their stable
position in the listing feeds the revision instead. Milestones are not shown by
``fj issue view`` and therefore do not affect a CLI revision.
"""
import re

from forgetful_factory.shared.command import run_command
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.adapters.forgejo_api import PROVIDER, valid_reference
from forgetful_factory.ticketing.model import Label, TicketSource
from forgetful_factory.ticketing.services.model import ISSUE, Comment, WorkItem

ANSI = re.compile(r'\x1b\[[0-9;]*m')
SEARCH_ENTRY = re.compile(r'#(?P<number>[0-9]+): (?P<title>.*) \(by [^()]*\)\s*$')
LABEL_ENTRY = re.compile(r'\s*(?P<name>.+?)\s+(?P<id>[0-9]+)(?:\(archived\))?\s*$')
ASSIGNEE = re.compile(r'\((?P<login>[^()\s]+)\)\s*$')


def _clean(output: str) -> list[str]:
    return [ANSI.sub('', line) for line in output.splitlines()]


class ForgejoCliBackend:
    provider = PROVIDER
    transport = 'cli'

    def __init__(self, host_url: str, command_timeout: float = 30):
        self.host_url = host_url.rstrip('/')
        self.command_timeout = command_timeout

    def _run(self, arguments: list[str]) -> str:
        return run_command(['fj', *arguments], timeout=self.command_timeout)

    def check_readiness(self) -> None:
        try:
            issue_help = self._run(['issue', '--help'])
            repo_help = self._run(['repo', '--help'])
        except FactoryError as error:
            raise FactoryError(f'Forgejo CLI readiness check failed: {error}') from error
        if 'search' not in issue_help or 'view' not in issue_help:
            raise FactoryError('forgejo-cli must support fj issue search and fj issue view; '
                               'install or upgrade fj, then restart watch.')
        if 'labels' not in repo_help:
            raise FactoryError('forgejo-cli must support fj repo labels; install or upgrade '
                               'fj, then restart watch.')

    def validate_source(self, source: TicketSource) -> None:
        if not valid_reference(source.reference):
            raise FactoryError(f'Invalid Forgejo work source {source.reference!r}.')

    def check_access(self, reference: str) -> None:
        try:
            self._run(['repo', 'view', reference, '-H', self.host_url])
        except FactoryError as error:
            raise FactoryError(
                f'Forgejo {reference}: {error}. Check fj auth and repository access.') from error

    def list_labels(self, reference: str) -> tuple[Label, ...]:
        output = self._run(['repo', 'labels', reference, 'view', '--archived',
                            '-H', self.host_url])
        result = []
        for block in _blocks(_clean(output)):
            match = LABEL_ENTRY.fullmatch(block[0])
            if match is None:
                raise FactoryError(
                    f'Forgejo {reference}: unrecognised label listing; check forgejo-cli '
                    'output or use the api transport.')
            result.append(Label(match.group('name')))
        return tuple(result)

    def create_label(self, reference: str, label: Label) -> None:
        self._run(['repo', 'labels', reference, 'create', label.name, 'ededed',
                   '-d', 'Factory work', '-H', self.host_url])
        if label.name.casefold() not in {name.name.casefold()
                                         for name in self.list_labels(reference)}:
            raise FactoryError(f'Forgejo {reference}: created label is not listed; '
                               'reconcile the label before continuing.')

    def list_items(self, reference: str) -> tuple[WorkItem, ...]:
        output = self._run(['issue', 'search', '-r', reference, '-s', 'open', '--all',
                            '-H', self.host_url])
        result = []
        for line in _clean(output):
            match = SEARCH_ENTRY.fullmatch(line)
            if match is None:
                continue
            number = int(match.group('number'))
            title = match.group('title')
            result.append(self._view_item(reference, number, title))
        return tuple(result)

    def _view_item(self, reference: str, number: int, title: str) -> WorkItem:
        lines = _clean(self._run(['issue', 'view', f'{reference}#{number}', '-H',
                                  self.host_url]))
        if len(lines) < 2:
            raise FactoryError(f'Forgejo {reference}#{number}: unrecognised issue view; '
                               'check forgejo-cli output or use the api transport.')
        index = 2
        labels = []
        while index < len(lines) and lines[index].strip():
            labels.append(lines[index].strip())
            index += 1
        while index < len(lines) and not lines[index].strip():
            index += 1
        body = []
        while index < len(lines) and lines[index].startswith('> '):
            body.append(lines[index][2:])
            index += 1
        assignees = self._assignees(reference, number)
        return WorkItem(
            number=number, title=title,
            url=f'{self.host_url}/{reference}/issues/{number}',
            # The search filter asked for open issues, so state is known.
            state='open', kind=ISSUE,
            body='\n'.join(body),
            labels=tuple(labels), assignees=assignees,
        )

    def _assignees(self, reference: str, number: int) -> tuple[str, ...]:
        output = self._run(['issue', 'view', f'{reference}#{number}', 'assignees',
                            '-H', self.host_url])
        result = []
        for line in _clean(output):
            match = ASSIGNEE.search(line)
            if match is not None:
                result.append(match.group('login'))
        return tuple(result)

    def comments(self, reference: str, number: int) -> tuple[Comment, ...]:
        output = self._run(['issue', 'view', f'{reference}#{number}', 'comments',
                            '-H', self.host_url])
        result = []
        body: list[str] = []

        def flush() -> None:
            if body:
                result.append(Comment(len(result) + 1, '\n'.join(body)))
                body.clear()

        for line in _clean(output):
            if line.startswith('> '):
                body.append(line[2:])
            else:
                flush()
        flush()
        return tuple(result)


def _blocks(lines: list[str]) -> list[list[str]]:
    """Group non-empty lines into blocks separated by blank lines."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks

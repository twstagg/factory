"""A remote that is a factory worktree but has no forge: plain Git."""
import re
from urllib.parse import urlsplit

from forgetful_factory.forge.model import RepositoryRef

_NAME = r'[A-Za-z0-9_.-]+'


def plain_reference(remote: str) -> str:
    """Best-effort stable owner/repository from a remote that names no known forge."""
    text = str(remote).strip()
    scp = re.fullmatch(rf'[A-Za-z0-9_.-]+@[A-Za-z0-9.-]+:(?P<path>{_NAME}/{_NAME})',
                       text)
    if scp is not None:
        return scp.group('path').removesuffix('.git').casefold()
    try:
        url = urlsplit(text)
    except ValueError:
        url = None
    path = url.path if url is not None and url.scheme else text
    parts = [part for part in path.replace(':', '/').strip('/').split('/')
             if part not in ('', '.', '..')]
    reference = '/'.join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else '')
    reference = reference.removesuffix('.git')
    reference = re.sub(r'[^A-Za-z0-9_./-]+', '-', reference).strip('-')
    return reference.casefold() or 'repository'


def host_of(remote: str) -> str:
    text = str(remote).strip()
    scp = re.fullmatch(r'[A-Za-z0-9_.-]+@(?P<host>[A-Za-z0-9.-]+):.*', text)
    if scp is not None:
        return scp.group('host').casefold()
    try:
        return (urlsplit(text).hostname or '').casefold()
    except ValueError:
        return ''


class PlainGitForge:
    forge = 'git'

    def repository(self, remote: str) -> RepositoryRef:
        return RepositoryRef(self.forge, plain_reference(remote))

    def is_change_request(self, repository: RepositoryRef, url: str) -> bool:
        return False

    def explain(self, remote: str) -> str:
        host = host_of(remote)
        if not host:
            return 'the remote is a local path with no forge host'
        return (f'no work tracker is configured for {host}; set FORGEJO_URL if it is a '
                'Forgejo instance')

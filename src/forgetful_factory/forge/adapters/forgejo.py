"""Forgejo as a code forge: remotes on the configured instance and /pulls addresses."""
import re
from urllib.parse import urlsplit

from forgetful_factory.forge.model import RepositoryRef
from forgetful_factory.shared.errors import FactoryError

_NAME = r'[A-Za-z0-9_.-]+'
_REPOSITORY = re.compile(rf'{_NAME}/{_NAME}')


class ForgejoForge:
    forge = 'forgejo'

    def __init__(self, host: str):
        self.host = host.casefold()

    def repository(self, remote: str) -> RepositoryRef:
        text = str(remote).strip()
        scp = re.fullmatch(rf'[A-Za-z0-9_.-]+@(?P<host>[A-Za-z0-9.-]+):'
                           rf'(?P<path>{_NAME}/{_NAME})(?:\.git)?/?', text)
        if scp is not None:
            host = scp.group('host').casefold()
            reference = scp.group('path').removesuffix('.git')
        else:
            try:
                url = urlsplit(text)
                host = (url.hostname or '').casefold()
                path = url.path.strip('/').removesuffix('.git')
            except ValueError:
                raise FactoryError(f'Unsupported origin {remote!r}; use a Forgejo '
                                   'SSH or HTTPS URL.') from None
            if url.scheme not in ('https', 'http', 'ssh', 'git') or url.query or url.fragment:
                raise FactoryError(f'Unsupported origin {remote!r}; use a Forgejo '
                                   'SSH or HTTPS URL.')
            if url.scheme in ('http', 'https') and (url.username or url.password):
                raise FactoryError(f'Unsupported origin {remote!r}; use a Forgejo '
                                   'SSH or HTTPS URL.')
            parts = path.split('/')
            if len(parts) != 2:
                raise FactoryError(f'Unsupported origin {remote!r}; use owner/repository.')
            reference = path
        if host != self.host:
            raise FactoryError(f'Origin {remote!r} is not on the configured Forgejo instance '
                               f'{self.host}.')
        if (_REPOSITORY.fullmatch(reference) is None
                or any(part in ('', '.', '..') for part in reference.split('/'))):
            raise FactoryError(f'Unsupported origin {remote!r}; use owner/repository.')
        return RepositoryRef(self.forge, reference.casefold())

    def is_change_request(self, repository: RepositoryRef, url: str) -> bool:
        pattern = (rf'https://{re.escape(self.host)}/'
                   rf'(?ai:{re.escape(repository.reference)})/pulls/[1-9][0-9]*')
        return re.fullmatch(pattern, url) is not None

    def explain(self, remote: str) -> str:
        return '' if self._hosts(remote) else (
            f'{remote!r} is not on the configured Forgejo instance {self.host}')

    def _hosts(self, remote: str) -> bool:
        try:
            return self.repository(remote).forge == self.forge
        except FactoryError:
            return False

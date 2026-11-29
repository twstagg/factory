"""GitHub work tracking over the REST API."""
import os

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import GITHUB_PAGE_LIMIT, HttpClient
from forgetful_factory.ticketing.adapters import github_parse as parse
from forgetful_factory.ticketing.adapters.github_parse import API_ROOT, REFERENCE
from forgetful_factory.ticketing.model import Label, TicketSource
from forgetful_factory.ticketing.services.model import Comment, WorkItem

GITHUB_API_URL = 'GITHUB_API_URL'
GITHUB_TOKEN = 'GITHUB_TOKEN'


class GitHubApiBackend:
    provider = 'github'
    transport = 'api'

    def __init__(self, client: HttpClient):
        self.client = client

    def check_readiness(self) -> None:
        self.client.check_readiness()

    def validate_source(self, source: TicketSource) -> None:
        reference = source.reference
        if (REFERENCE.fullmatch(reference) is None
                or any(part in ('', '.', '..') for part in reference.split('/'))):
            raise FactoryError(f'Invalid GitHub work source {reference!r}.')

    def check_access(self, reference: str) -> None:
        parse.repository_payload(self.client.get(f'repos/{reference}'), reference)

    def list_labels(self, reference: str) -> tuple[Label, ...]:
        pages = self.client.pages(f'repos/{reference}/labels',
                                  {'per_page': GITHUB_PAGE_LIMIT})
        return tuple(Label(name) for name in parse.label_pages(reference, pages))

    def create_label(self, reference: str, label: Label) -> None:
        result = self.client.post(f'repos/{reference}/labels', {
            'name': label.name, 'color': 'ededed', 'description': 'Factory work'})
        parse.created_label(result, reference, label)

    def list_items(self, reference: str) -> tuple[WorkItem, ...]:
        pages = self.client.pages(f'repos/{reference}/issues',
                                  {'state': 'open', 'per_page': GITHUB_PAGE_LIMIT})
        return parse.issue_pages(reference, pages)

    def comments(self, reference: str, number: int) -> tuple[Comment, ...]:
        pages = self.client.pages(f'repos/{reference}/issues/{number}/comments',
                                  {'per_page': GITHUB_PAGE_LIMIT})
        return parse.comment_pages(
            reference, pages,
            issue_url=f'{self.client.base}/repos/{reference}/issues/{number}')


def github_api_client(deadlines, transport=None) -> HttpClient:
    return HttpClient(
        'GitHub', os.environ.get(GITHUB_API_URL) or API_ROOT,
        os.environ.get(GITHUB_TOKEN), url_env=GITHUB_API_URL, token_env=GITHUB_TOKEN,
        page_limit=GITHUB_PAGE_LIMIT, transport=transport,
        timeout=deadlines.external_command)

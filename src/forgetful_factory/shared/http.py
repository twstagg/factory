"""A small authenticated JSON client shared by the REST transports."""
import ipaddress
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Mapping
from urllib.parse import urlencode, urlsplit

from forgetful_factory.shared.errors import FactoryError

# How many records one page asks for. Servers may clamp this; the Link header,
# when present, is authoritative.
GITHUB_PAGE_LIMIT = 100
FORGEJO_PAGE_LIMIT = 50


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes


# A transport performs one HTTP request. Tests supply a recorded-response
# transport, so no test needs a socket.
Transport = Callable[[str, str, Mapping[str, str], bytes | None], Response]


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a server-supplied Location cannot receive the token."""

    def redirect_request(self, request, file, code, message, headers, newurl):
        return None


def urllib_transport(timeout: float, label: str) -> Transport:
    opener = urllib.request.build_opener(_NoRedirects())

    def send(method: str, url: str, headers: Mapping[str, str],
             body: bytes | None) -> Response:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        try:
            with opener.open(request, timeout=timeout) as response:
                return Response(response.status, dict(response.headers), response.read())
        except urllib.error.HTTPError as error:
            return Response(error.code, dict(error.headers or {}), error.read())
        except urllib.error.URLError as error:
            raise FactoryError(f'{label} {method} {url} failed: {error.reason}.') from error
        except OSError as error:
            raise FactoryError(f'{label} {method} {url} failed: {error}.') from error

    return send


def loopback_host(host: str) -> bool:
    if host.casefold().rstrip('.') == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def base_url(value: str | None, *, label: str, url_env: str) -> str:
    """Validate a configured API base URL and return it without a trailing slash."""
    if not isinstance(value, str) or not value.strip():
        raise FactoryError(f'{label} API URL is missing; set {url_env} to the API base URL.')
    text = value.strip()
    try:
        url = urlsplit(text)
        _ = url.port
    except ValueError:
        raise FactoryError(f'{url_env} is not a valid URL.') from None
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username
            or url.password or url.query or url.fragment):
        raise FactoryError(f'{url_env} must be an HTTP(S) URL without credentials, query '
                           'or fragment.')
    if url.scheme == 'http' and not loopback_host(url.hostname):
        raise FactoryError(f'{url_env} must use HTTPS unless the server is on localhost or '
                           'a loopback address; a token must not travel in clear text.')
    return text.rstrip('/')


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.casefold()
    for key, value in headers.items():
        if key.casefold() == wanted:
            return value
    return None


def next_page_url(headers: Mapping[str, str]) -> str | None:
    """Return the rel="next" target from a Link header, or None when it is absent."""
    link = _header(headers, 'link')
    if link is None:
        return None
    for part in link.split(','):
        match = re.fullmatch(r'\s*<(?P<url>[^<>]*)>\s*;\s*rel\s*=\s*"?next"?\s*', part)
        if match:
            return match.group('url').strip()
    return None


class HttpClient:
    """One authenticated JSON connection to one forge API."""

    def __init__(self, label: str, base: str | None, token: str | None, *,
                 url_env: str, token_env: str, prefix: str = '', page_limit: int,
                 transport: Transport | None = None, timeout: float = 30):
        self.label = label
        self.base = base_url(base, label=label, url_env=url_env)
        self.host = (urlsplit(self.base).hostname or '').casefold()
        self.prefix = prefix
        self.page_limit = page_limit
        self._token = token or ''
        self._token_env = token_env
        self._transport = transport or urllib_transport(timeout, label)

    def check_readiness(self) -> None:
        """Confirm local configuration without contacting the server."""
        self._headers()

    def _headers(self) -> dict[str, str]:
        token = self._token.strip()
        if not token:
            raise FactoryError(f'{self.label} token is missing; set {self._token_env} to an '
                               'access token for the configured instance.')
        if any(character in token for character in '\r\n\x00'):
            raise FactoryError(f'{self._token_env} must be a single line without control '
                               'characters.')
        return {'Authorization': f'token {token}', 'Accept': 'application/json'}

    def _url(self, path: str) -> str:
        return f'{self.base}{self.prefix}/{path}'

    def get(self, path: str) -> object:
        return self._json('GET', self._url(path))

    def post(self, path: str, payload: dict) -> object:
        return self._json('POST', self._url(path), payload)

    def patch(self, path: str, payload: dict) -> object:
        return self._json('PATCH', self._url(path), payload)

    def put(self, path: str, payload: dict) -> object:
        return self._json('PUT', self._url(path), payload)

    def delete(self, path: str, payload: dict | None = None) -> object:
        return self._json('DELETE', self._url(path), payload)

    def pages(self, path: str, query: dict[str, object]) -> list[list]:
        """Read every page of a list endpoint, following the server's Link headers."""
        url: str | None = f'{self._url(path)}?{urlencode(query)}'
        result: list[list] = []
        seen: set[str] = set()
        while url is not None:
            if url in seen:
                raise FactoryError(f'{self.label} pagination repeated a page URL; refusing '
                                   'to loop.')
            seen.add(url)
            response = self._request('GET', url)
            body = self._decode('GET', url, response)
            if not isinstance(body, list):
                raise FactoryError(f'{self.label} GET {url}: malformed page JSON response.')
            result.append(body)
            url = self._next(url, response.headers)
        return result

    def _next(self, current: str, headers: Mapping[str, str]) -> str | None:
        candidate = next_page_url(headers)
        if candidate is None:
            return None
        current_url = urlsplit(current)
        next_url = urlsplit(candidate)
        if (next_url.scheme != current_url.scheme
                or next_url.netloc.casefold() != current_url.netloc.casefold()):
            raise FactoryError(f'{self.label} pagination pointed away from the configured '
                               f'instance; refusing to follow {candidate}.')
        return candidate

    def _request(self, method: str, url: str, payload: dict | None = None) -> Response:
        headers = self._headers()
        body = None
        if payload is not None:
            body = json.dumps(payload).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            return self._transport(method, url, headers, body)
        except FactoryError:
            raise
        except (OSError, ValueError) as error:
            raise FactoryError(f'{self.label} {method} {url} failed: {error}.') from error

    def _json(self, method: str, url: str, payload: dict | None = None) -> object:
        return self._decode(method, url, self._request(method, url, payload))

    def _decode(self, method: str, url: str, response: Response) -> object:
        if response.status == 401:
            raise FactoryError(f'{self.label} rejected the token for {url}. '
                               f'Check {self._token_env} and try again.')
        if response.status == 403:
            raise FactoryError(f'{self.label} denied {method} {url}. The token lacks '
                               'permission for this repository.')
        if response.status == 404:
            raise FactoryError(f'{self.label} has no {url} or the token cannot see it. '
                               'Check the repository name and token scope.')
        if not 200 <= response.status < 300:
            raise FactoryError(f'{self.label} {method} {url} returned HTTP {response.status}.')
        if not response.body:
            return None
        try:
            return json.loads(response.body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise FactoryError(f'{self.label} {method} {url} returned malformed JSON.') from None

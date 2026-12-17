"""GitHub HTTP client. The repository name never chooses the host.

``split_repo`` accepts only ``owner/name``. ``repo_resource_url`` then builds
``https://api.github.com/repos/<owner>/<name>/...`` and ``assert_api_url``
checks the result again. ``UrllibTransport`` refuses any other URL before it
opens a socket, and it does not follow redirects.

Replace the transport by passing another ``GithubTransport`` into the poller.
The default remains ``UrllibTransport``, which is the real GitHub API.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote, urlsplit

from harness.config import Settings

API_ORIGIN = "https://api.github.com"
API_HOST = "api.github.com"
MAX_BODY_BYTES = 1_000_000

_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_RESOURCES = {
    "commits": "commits?per_page=30",
    "pulls": "pulls?per_page=30&state=all&sort=updated&direction=desc",
    "issues": "issues?per_page=30&state=all&sort=updated&direction=desc",
}


class GithubHttpError(Exception):
    """The request was not completed. The message is safe to show to a user."""

    def __init__(self, message: str = "GitHub 暂时无法连接") -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class GithubResponse:
    """One HTTP response. Headers are the server's headers, not the request."""

    status_code: int
    headers: Mapping[str, str]
    body: bytes


class GithubTransport(Protocol):
    """One GET. Implementations must not follow a redirect to another host."""

    def request(self, method: str, url: str, headers: Mapping[str, str]) -> GithubResponse:
        """Return the response. Do not raise for an HTTP error status."""


def split_repo(value: object) -> tuple[str, str] | None:
    """Return ``(owner, name)`` or ``None`` when ``value`` is not ``owner/name``.

    The text is not trimmed. Padding, a second slash, a scheme, or a host are
    rejected so the name cannot be turned into another URL.
    """
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    if value.count("/") != 1:
        return None
    owner, name = value.split("/", 1)
    if "--" in owner or _OWNER.fullmatch(owner) is None:
        return None
    if _NAME.fullmatch(name) is None or ".." in name or name.endswith("."):
        return None
    return owner, name


def assert_api_url(url: str) -> None:
    """Raise when ``url`` is not an ``https://api.github.com/repos/...`` URL."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != API_HOST:
        raise GithubHttpError("只能访问 GitHub 接口")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise GithubHttpError("只能访问 GitHub 接口")
    if not parts.path.startswith("/repos/") or ".." in parts.path:
        raise GithubHttpError("只能访问 GitHub 接口")


def repo_resource_url(owner: str, name: str, resource: str) -> str:
    """Build one API URL. ``resource`` is ``commits``, ``pulls``, or ``issues``."""
    if resource not in _RESOURCES or split_repo(f"{owner}/{name}") != (owner, name):
        raise GithubHttpError("只能访问 GitHub 接口")
    owner_q = quote(owner, safe="")
    name_q = quote(name, safe="")
    url = f"{API_ORIGIN}/repos/{owner_q}/{name_q}/{_RESOURCES[resource]}"
    assert_api_url(url)
    return url


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Fail a redirect instead of requesting the Location URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        del msg, newurl
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


class UrllibTransport:
    """GET ``api.github.com`` with the standard library. This is the real client."""

    def __init__(self, timeout: float = 10.0) -> None:
        self._timeout = timeout

    def request(self, method: str, url: str, headers: Mapping[str, str]) -> GithubResponse:
        if method != "GET":
            raise GithubHttpError("只能访问 GitHub 接口")
        assert_api_url(url)
        request = urllib.request.Request(url, method="GET", headers=dict(headers))
        opener = urllib.request.build_opener(_RefuseRedirect)
        try:
            with opener.open(request, timeout=self._timeout) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                status = int(response.status)
                received = {str(key): str(value) for key, value in response.headers.items()}
        except urllib.error.HTTPError as exc:
            body = exc.read(MAX_BODY_BYTES + 1)
            status = int(exc.code)
            received = {}
            if exc.headers is not None:
                received = {str(key): str(value) for key, value in exc.headers.items()}
        except (urllib.error.URLError, TimeoutError, OSError):
            raise GithubHttpError("GitHub 暂时无法连接") from None
        if len(body) > MAX_BODY_BYTES:
            raise GithubHttpError("GitHub 查询没有完成，请稍后再试")
        return GithubResponse(status_code=status, headers=received, body=body)


class GithubClient:
    """Sends ``Authorization`` for one poll. ``repr`` does not include the token."""

    def __init__(self, token: str, transport: GithubTransport) -> None:
        self._token = token
        self._transport = transport

    def __repr__(self) -> str:
        return "GithubClient(token='**********')"

    def __str__(self) -> str:
        return self.__repr__()

    def get(self, url: str, etag: str | None) -> GithubResponse:
        assert_api_url(url)
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "harness",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if etag:
            headers["If-None-Match"] = etag
        return self._transport.request("GET", url, headers)


def resolve_access_token(
    settings: Settings,
    group_token: str | None,
) -> tuple[str | None, tuple[str, ...]]:
    """Choose the token that ``GithubClient`` will send, plus strings to redact.

    The group token wins. ``settings.github_token.get_secret_value`` runs only
    in this function. Callers use the returned strings to scrub stored text
    and must not log them.
    """
    group = group_token if isinstance(group_token, str) else ""
    global_token = settings.github_token.get_secret_value()
    chosen = group or global_token or None
    secrets = tuple(item for item in (group, global_token) if len(item) >= 8)
    return chosen, secrets

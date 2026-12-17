"""Ask the website whether an email and password are valid.

The HTTP call uses :mod:`urllib.request` with a five-second timeout and does
not follow redirects. The website password is sent only in that request body.
Response ``Set-Cookie`` headers are never read, logged, or copied to the
harness client. Callers issue a harness bearer token of their own.
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

TIMEOUT_SECONDS = 5.0
MAX_BODY_BYTES = 1_000_000
_SITE_ROLE = "组员"


class SiteUnconfigured(Exception):
    """``HARNESS_SITE_ORIGIN`` is empty, so the website cannot be asked."""

    def __init__(self) -> None:
        super().__init__("还没有接上网站账号")


class SiteUnavailable(Exception):
    """The website could not be used. The message does not include secrets."""

    def __init__(self) -> None:
        super().__init__("网站账号暂时连不上")


class SiteRejected(Exception):
    """The website returned 401. No local user should be created."""

    def __init__(self) -> None:
        super().__init__("邮箱或口令不正确")


@dataclass(frozen=True)
class SiteProfile:
    """Display name from the website. Its free-text role is not kept."""

    name: str


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Fail a redirect instead of requesting the Location URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        del msg, newurl, headers
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", {}, fp)


def login_account(origin: str, email: str, password: str) -> SiteProfile:
    """Return the website profile, or raise when the website rejects it."""
    status, raw = post_json(
        _url(origin, "/api/auth/login"),
        {"email": email, "password": password},
        timeout=TIMEOUT_SECONDS,
    )
    if status == 401:
        raise SiteRejected()
    if status != 200:
        raise SiteUnavailable()
    return _profile(raw)


def register_account(
    origin: str,
    *,
    name: str,
    email: str,
    password: str,
) -> SiteProfile | None:
    """Register on the website.

    Returns the profile on 201. Returns ``None`` on 409 so the caller can try
    the same password with :func:`login_account`. Any other outcome is treated
    as unavailable. The website role is always 「组员」.
    """
    status, raw = post_json(
        _url(origin, "/api/auth/register"),
        {"name": name, "email": email, "password": password, "role": _SITE_ROLE},
        timeout=TIMEOUT_SECONDS,
    )
    if status == 201:
        return _profile(raw)
    if status == 409:
        return None
    raise SiteUnavailable()


def post_json(
    url: str,
    payload: dict[str, str],
    *,
    timeout: float = TIMEOUT_SECONDS,
) -> tuple[int, bytes]:
    """POST JSON and return ``(status, body)``. Do not follow redirects.

    Network failures, timeouts, and unsafe URLs raise :class:`SiteUnavailable`.
    HTTP error statuses are returned, not raised. The payload and response
    headers are not logged.
    """
    _check_url(url)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "harness",
        },
    )
    opener = urllib.request.build_opener(_RefuseRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(response.status)
            raw = _read_limited(response)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = _read_limited(exc)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise SiteUnavailable() from None
    if len(raw) > MAX_BODY_BYTES:
        if status == 401:
            return 401, b""
        raise SiteUnavailable()
    return status, raw


def _url(origin: str, path: str) -> str:
    if not origin:
        raise SiteUnconfigured()
    return origin.rstrip("/") + path


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise SiteUnavailable()
    if parts.username or parts.password:
        raise SiteUnavailable()


def _read_limited(source: object) -> bytes:
    read = getattr(source, "read", None)
    if read is None:
        return b""
    try:
        raw = read(MAX_BODY_BYTES + 1)
    except (OSError, TimeoutError, ValueError):
        return b""
    if not isinstance(raw, bytes):
        return b""
    return raw


def _profile(raw: bytes) -> SiteProfile:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SiteUnavailable() from None
    if not isinstance(parsed, dict):
        raise SiteUnavailable()
    user = parsed.get("user")
    if not isinstance(user, dict):
        raise SiteUnavailable()
    name = user.get("name")
    if not isinstance(name, str):
        name = ""
    return SiteProfile(name=name.strip())

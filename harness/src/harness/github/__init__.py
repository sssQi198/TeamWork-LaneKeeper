"""Read-only GitHub access.

``UrllibTransport`` is the production HTTP stack. It requests
``https://api.github.com`` only. Tests pass another ``GithubTransport`` into
the scheduler or ``poll_group``; nothing in that path opens a socket.

The global ``HARNESS_GITHUB_TOKEN`` is unwrapped with
``SecretStr.get_secret_value`` only inside ``resolve_access_token``, which
exists to build a ``GithubClient``.
"""

from harness.github.client import (
    GithubClient,
    GithubHttpError,
    GithubResponse,
    GithubTransport,
    UrllibTransport,
    resolve_access_token,
)

__all__ = [
    "GithubClient",
    "GithubHttpError",
    "GithubResponse",
    "GithubTransport",
    "UrllibTransport",
    "resolve_access_token",
]

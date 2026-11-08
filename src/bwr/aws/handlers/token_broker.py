"""Token broker λ (spec 4.2, section 10): the only principal allowed `kms:Sign` on the App key.

The caller is the alias it invoked (`context.invoked_function_arn` = `arn:…:function:<name>:<alias>`); its
permissions are fixed per alias. The request names only `installation_id` and `repository_id`; the token is scoped
to that one repository. Nothing here logs the token or the JWT.
"""

from __future__ import annotations

from ...github.auth import KmsSigner, mint_installation_token
from ..deps import Deps, get_deps

SCOPES: dict[str, dict[str, str]] = {
    "dispatcher": {"pull_requests": "write", "issues": "write", "checks": "write"},
    "fetch": {"contents": "read", "pull_requests": "read", "actions": "read"},
    # GitHub requires pull_requests permission to edit comments on a pull request, even through the issues API.
    "progress": {"pull_requests": "write", "issues": "write", "checks": "write"},
    "post": {"pull_requests": "write", "issues": "write", "checks": "write"},
    "events": {"contents": "read", "pull_requests": "read"},
    "learner": {"pull_requests": "read", "issues": "write"},
}
ALLOWED_KEYS = {"installation_id", "repository_id"}


class BrokerError(PermissionError):
    pass


def caller_alias(context) -> str:
    arn = getattr(context, "invoked_function_arn", "") or ""
    parts = arn.split(":")
    if len(parts) != 8 or parts[5] != "function":
        raise BrokerError("the broker must be invoked through a caller alias")
    alias = parts[7]
    if alias not in SCOPES:
        raise BrokerError(f"unknown caller alias `{alias}`")
    return alias


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    alias = caller_alias(context)
    if not isinstance(event, dict) or set(event) - ALLOWED_KEYS or not ALLOWED_KEYS <= set(event):
        raise BrokerError("the request names only installation_id and repository_id")
    inst, repo_id = int(event["installation_id"]), int(event["repository_id"])
    if not s.installation_allowed(inst):
        raise BrokerError(f"installation {inst} isn't on the allowlist")
    signer = deps.signer or KmsSigner(s.app_key_id, deps.client("kms"))
    tok = mint_installation_token(s.app_id, signer, inst, [repo_id], SCOPES[alias], session=deps.http_session,
                                  api=s.github_api)
    return {"token": tok["token"], "expires_at": tok["expires_at"]}

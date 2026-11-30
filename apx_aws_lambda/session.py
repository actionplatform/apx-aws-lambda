"""The platform's OIDC token as the plugin reads it: its claims and the prefix session tag STS copies from it."""

from __future__ import annotations

import base64
import json

from action_platform.core.context import Context

from apx_aws_lambda.labels import PREFIX_TAG

AUDIENCE = "sts.amazonaws.com"
SESSION_TAGS = "https://aws.amazon.com/tags"


def claims(token: str) -> dict:
    try:
        body = token.split(".")[1]

        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        return {}


def prefix_of(token: str) -> str:
    tags = (claims(token).get(SESSION_TAGS) or {}).get("principal_tags") or {}

    return str((tags.get(PREFIX_TAG) or [""])[0])


def tagged_prefix(ctx: Context) -> str:
    """The prefix tag of the token the platform signs for this deploy; empty when nothing signs one here."""
    token = ctx.identity_token(AUDIENCE)

    return prefix_of(token) if token else ""

"""Whether the organization's connected account works: the platform's token for the organization, exchanged at STS for the deploy role exactly as a deploy does, then asked who it is."""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Callable

from action_platform.abc import ConnectionCheck, Options
from action_platform.core.exception import DeployError

from apx_aws_lambda import shell
from apx_aws_lambda.credentials import exchange
from apx_aws_lambda.spec import PREFIX_TAG

AUDIENCE = "sts.amazonaws.com"
SESSION = "action-platform-check"
REGION = "us-east-1"
TAGS = "https://aws.amazon.com/tags"
REFUSED = ("AccessDenied", "NotAuthorized", "not authorized")


def role_of(value: str) -> str:
    account = value.strip()

    if re.fullmatch(r"\d{12}", account):
        return f"arn:aws:iam::{account}:role/action-platform/ActionPlatformDeploy"

    return account


def claims(token: str) -> dict:
    try:
        body = token.split(".")[1]

        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        return {}


def facts_of(token: str, role: str) -> dict[str, str]:
    payload = claims(token)
    tags = (payload.get(TAGS) or {}).get("principal_tags") or {}
    prefix = (tags.get(PREFIX_TAG) or [""])[0]
    found = {"role": role, "subject": str(payload.get("sub") or ""), "prefix": prefix}

    return {k: v for k, v in found.items() if v}


def check(
    options: Options, identity: Callable[[str], str] | None = None
) -> ConnectionCheck:
    value = str(options.get("role_arn") or "").strip()

    if not value:
        return ConnectionCheck("not_configured", "the AWS account is not connected")

    if identity is None:
        return ConnectionCheck(
            "error", "the platform cannot sign an identity token for this check"
        )

    role = role_of(value)
    token = identity(AUDIENCE)
    facts = facts_of(token, role)
    region = os.environ.get("AWS_REGION") or REGION

    try:
        granted = exchange(token, role, SESSION, region)
        who = shell.aws(
            "sts",
            "get-caller-identity",
            region=region,
            env={**os.environ, **granted},
        )
    except DeployError as e:
        text = str(e)
        status = "unauthorized" if any(m in text for m in REFUSED) else "error"

        return ConnectionCheck(status, text.strip()[-600:], facts)

    arn = str(who.get("Arn") or "")

    return ConnectionCheck(
        "connected", arn or "the deploy role was assumed", {**facts, "arn": arn}
    )

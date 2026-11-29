"""What every resource the platform deploys says about itself: its tags and its description."""

from __future__ import annotations

import re
from dataclasses import dataclass

from apx_aws_lambda.naming import AppRef

TAG = "action-platform"
PREFIX_TAG = f"{TAG}:prefix"
MANAGED_BY = "action-platform"
TAG_VALUE = re.compile(r"[\w.:/=+@-]{1,256}")
CREDENTIALS = re.compile(r"^(\w+://)[^/@]+@")


@dataclass(frozen=True)
class Labels:
    ref: AppRef | None
    name: str
    scope: str
    release: str
    repository: str = ""
    prefix: str = ""

    @property
    def tags(self) -> dict[str, str]:
        found = {
            "Name": self.name,
            f"{TAG}:managed-by": MANAGED_BY,
            f"{TAG}:release": self.release,
            f"{TAG}:scope": self.scope,
            **self._owner,
            f"{TAG}:repository": self.repository,
            PREFIX_TAG: self.prefix,
        }

        return {k: v for k, v in found.items() if v}

    @property
    def description(self) -> str:
        if self.ref is None:
            return ""

        return f"{self.ref.app} ({self.ref.project}) · {self.scope} · managed by Action Platform"

    @property
    def _owner(self) -> dict[str, str]:
        if self.ref is None:
            return {}

        return {
            f"{TAG}:organization": self.ref.organization,
            f"{TAG}:project": self.ref.project,
            f"{TAG}:app": self.ref.app,
        }


def repository_of(url: str) -> str:
    """The repository's address without credentials; empty when a tag value cannot hold it."""
    found = CREDENTIALS.sub(r"\1", url.strip())

    return found if TAG_VALUE.fullmatch(found) else ""

"""The labels an overlay from before them leaves out, set after the deploy: tags on the HTTP API and its domain, which stack tags do not reach, and the function's description."""

from __future__ import annotations

import json

from action_platform.core.exception import DeployError
from action_platform.runtime.logging import emit

from apx_aws_lambda import shell
from apx_aws_lambda.abc import Access, Labelling
from apx_aws_lambda.spec import Spec

API_RESOURCES = {
    "AWS::ApiGatewayV2::Api": "apis",
    "AWS::ApiGatewayV2::DomainName": "domainnames",
}


class StackLabelling(Labelling):
    def __init__(self, spec: Spec, access: Access) -> None:
        self.spec = spec
        self.access = access

    def apply(self) -> None:
        if self.spec.takes_labels or not self.spec.tags:
            return

        try:
            self._tag_apis()
            self._describe_function()
        except DeployError as e:
            emit(f"aws/lambda: {self.spec.stack} deployed, its labels were not: {e}")

    def _aws(self, *args: str) -> dict:
        return shell.aws(*args, region=self.spec.region, env=self.access.env)

    def _tag_apis(self) -> None:
        tags = json.dumps(self.spec.labels.tags)

        for arn in self._api_arns():
            self._aws(
                "apigatewayv2", "tag-resource", "--resource-arn", arn, "--tags", tags
            )

    def _api_arns(self) -> list[str]:
        rows = (
            self._aws(
                "cloudformation",
                "describe-stack-resources",
                "--stack-name",
                self.spec.stack,
            ).get("StackResources")
            or []
        )

        return [
            api_arn(row)
            for row in rows
            if row.get("ResourceType") in API_RESOURCES
            and row.get("PhysicalResourceId")
        ]

    def _describe_function(self) -> None:
        description = self.spec.labels.description

        if description:
            self._aws(
                "lambda",
                "update-function-configuration",
                "--function-name",
                self.spec.function,
                "--description",
                description,
            )


def api_arn(row: dict) -> str:
    """`arn:aws:apigateway:<region>::/<kind>/<id>` of a stack resource, the region read from its stack's ARN."""
    parts = str(row.get("StackId") or "").split(":")
    region = parts[3] if len(parts) > 3 else ""

    return f"arn:aws:apigateway:{region}::/{API_RESOURCES[row['ResourceType']]}/{row['PhysicalResourceId']}"

# Changelog

## v3.3.0 — 2026-12-12

### Features
- **stack:** let several scopes share one stack (#1940) (#159)

## v3.2.0 — 2026-12-12

### Features
- **deploy:** map each scope to a samconfig environment and a Stage value (#157) (#158)

## v3.1.0 — 2026-12-08

### Features
- **observe:** read the stack's logs, alarms and traces (#154) (#155)

## v3.0.0 — 2026-11-30

### Breaking Changes
- **naming:** end the organization and the app with -- in new names (#147)

### Features
- **deploy:** stop before sam deploy when the build holds a .node file (#151)
- **readiness:** refuse a Node app whose lockfile shows native addons (#151)
- **diagnose:** report the resource types of the scope's stack (#148)

### Bug Fixes
- **connect:** match every name by <prefix>-* (TemplateVersion 7) (#147)

### Docs
- aws/lambda refuses Node apps with native addons (#151)
- names end the organization and the app with -- (#147)

### Tests
- **native:** cover the lockfile refusal, a pure-JS app and a built .node file (#151)

## v2.0.0 — 2026-11-30

### Breaking Changes
- drop Ruby support from aws/lambda (#144)

## v1.15.0 — 2026-11-30

### Features
- **sam:** build Python dependencies for the runtime platform.toml names (#134)
- **overlay:** render Runtime from the project's runtime setting (#134)
- **runtimes:** list the Lambda runtimes with their deprecation dates and pin template.yaml's (#134)

### Bug Fixes
- **overlay:** cfn-lint leaves the runtime list to the runtime checks (#139)
- **lambda:** deploy Ruby and Node on the build host's arch (#137)

### Refactoring
- **readiness:** read declared versions from the core and check template.yaml runs the runtime setting (#134)

### Docs
- **readme:** the runtime setting and the Lambda runtimes (#134)

### Build
- **deps:** require action-platform 0.62.0, the first with the language runtime (#134)

## v1.14.0 — 2026-11-30

### Bug Fixes
- **credentials:** keep the worker's variables and identity out of aws and sam on the hosted platform (#129)

## v1.13.2 — 2026-11-29

### Bug Fixes
- **sam:** build Python dependencies for the template's runtime (#131)

## v1.13.1 — 2026-11-29

### Bug Fixes
- **connect:** grant amplify:ListBranches on the branches path (#126)

## v1.13.0 — 2026-11-29

### Features
- **readiness:** check every language's version against the Lambda runtime

## v1.12.0 — 2026-11-30

### Features
- **readiness:** block a Ruby app newer than the Lambda runtime

## v1.11.0 — 2026-11-30

### Features
- **naming:** in a connected account new stacks are `ap-<org>-<app>-<scope>` and their function `<stack>-api`: the project is left out and the organization, app and scope are never cut. A name over a limit of what the overlay creates is refused, naming it: the Lambda function (64, the tightest), the stack and the HTTP API (128), the log group (512). The organization is not shortened either, since `ap-<org>-` is what the connect stack's `TagSession` condition and every prefix-scoped statement match. The prefix comes from the session tag of the platform's token: the old `ap-<org>-<project>-<app>` keeps a stack's fitted name, so a stack made before is never recreated; `scoped` and `prefix_for` are shared with apx-aws-amplify (#112)
- **labels:** every deploy tags the stack, and through it every resource that takes stack tags, with `Name`, `action-platform:organization`, `:project`, `:app`, `:scope`, `:release`, `:repository` (`AP_REPOSITORY`, credentials stripped), `:managed-by=action-platform` and `:prefix`. The overlay sets them on the HTTP API and its domain and gives the function the description `<app> (<project>) · <scope> · managed by Action Platform`, from `ActionPlatform*` parameters; an overlay from before them gets both after the deploy, and only warns when it cannot (#112)
- **connect:** `TemplateVersion` 4 adds tagging under the prefix conditions for CloudFormation, Lambda, Logs, API Gateway and the tagging API, and `amplify:TagResource` now needs the resource's own prefix: before, a deploy could retag another app's Amplify app with its prefix (#112)

### Bug Fixes
- **labelling:** `emit` comes from `action_platform.runtime.logging` (#112)

## v1.10.2 — 2026-11-29

### Bug Fixes
- logging is imported from `action_platform.runtime.logging`, the supported path; `action_platform.logging` is removed in the next action-platform minor

## v1.10.1 — 2026-11-29

### Bug Fixes
- **operations:** `deploy_new` adds `first_deploy: true` to its data when there was no `live` alias yet and it is created on the new version, so the platform can tell a first deploy from a redeploy of the same code; a redeploy and a normal deploy beside an older version carry no `first_deploy` (#108)

## v1.10.0 — 2026-11-29

### Features
- **deploy:** where `make` is missing (Windows: PowerShell, no WSL) and `ap-build` is on PATH, the target runs `ap-build sam-build` in place of `sam build`: the same `ap-build package` the overlay's Makefile runs on the worker, laid out as `sam build` leaves it, so `sam deploy` follows unchanged. `sam` and `ap-build` stream to the job log whatever their extension (`sam.cmd`, `ap-build.exe`) (#104)

### Documentation
- **overlay:** DEPLOY.md covers Windows (`ap-build sam-build` then `sam deploy`, or the language's build image through Docker for dependencies that cannot be cross-built), the IAM steps in PowerShell, and installs ap-build from images-base v0.5.0 (`pip install ap-build` named a package that is not on PyPI) (#104)

### CI
- **windows:** `windows-latest` renders the overlay on the python and node templates, builds it with `ap-build sam-build` with neither `sh` nor `make` on PATH, zips it the way `sam deploy` does and runs `sam validate --lint` on the built template (#104)

## v1.9.1 — 2026-11-29

### Bug Fixes
- **overlay:** `web/go/grpc` is excluded from aws/lambda: gRPC needs HTTP/2 on its own port, and API Gateway HTTP API serves HTTP/1.1 only. The overlay index declares it, and readiness (`template.supported`) and preflight stop with the reason (#100)

## v1.9.0 — 2026-11-29

### Features
- **strategies:** after a successful `deploy_new`, `shift`, `replace`, `retire_old`, `rollback` or `status`, the operation reads the `live` alias and returns the split it serves as `data.traffic` (`current_version`, `new_version`, `current_percent`, `new_percent`). The platform shows it as the deployment's observed traffic, and the step log gets a `traffic: 10% on 2, 90% on 1` line. Only templates that publish the alias are read; a failed read never fails the step (#96)

## v1.8.0 — 2026-11-29

### Features
- **connect:** the connect stack trusts several organizations of one platform in one AWS account: `Organizations` (comma separated, default empty) adds slugs next to `Organization`, rendered as lists in the trust `sub` and the TagSession prefix. Existing stacks update with no new input. **Connect AWS** and `aws-lambda connect` read the slugs the stack already trusts and pass them back, so a second organization connecting keeps the first. `TemplateVersion` 3 (#92)
- **connect:** the deploy role may create and run Amplify Hosting apps and branches tagged with the app's prefix, and their deployments and jobs, for the `aws/amplify` target (#92)

## v1.7.1 — 2026-11-29

### Bug Fixes
- **strategies:** rolling now publishes the release on its first batch. Before, `replace` only moved alias weights and never ran `sam deploy`.
- **strategies:** on a template whose ApiFunction has no `AutoPublishAlias: live`, rolling, blue-green and canary fail before deploying. The error says that line is missing under ApiFunction → Properties and points to the overlay update; recreate still deploys. A `template.alias` readiness warning flags it before the deploy.
- **strategies:** each operation logs to its step's job log: the `aws` commands it runs (token values masked), the versions, the alias moves and the outcome. (#87)

## v1.7.0 — 2026-11-29

### Features
- **overlay:** PHP, Rust and C# web apps deploy on Lambda: index.json and the overlay list php, rust and csharp, and template.yaml runs them on `provided.al2023` with `Handler: bootstrap` behind the Lambda Web Adapter extension, like Go. `ap-build package` from images-base 0.4.0 writes the `bootstrap`: PHP ships the app, its production `vendor/` and a static PHP CLI behind `php -S`, Rust one static musl binary, C# a self-contained `dotnet publish` (#83)

### Upgrade notes
- The worker that runs `sam build` needs ap-build 0.4.0 with cargo, cargo-zigbuild and the .NET SDK for Rust and C#.

## v1.6.1 — 2026-11-29

### Bug Fixes
- **strategies:** a blue-green or canary rollout whose deploy publishes no new version (a first deploy, or a redeploy of identical code) no longer fails at the first shift with `InvalidParameterValueException: Function version 1 is already included in routing configuration`; the shift reports the version already serves 100%, rollback keeps it live, and the alias never routes a weight to its own primary version (#81)

## v1.6.0 — 2026-11-29

### Features
- **readiness:** samconfig.toml and template.yaml are read through `ctx.files` when the context has it, so on the platform readiness reads the release through the code host instead of downloading it; `sam validate --lint` runs on template.yaml alone when the repository is not on disk. Older action-platform reads `ctx.repo_root` as before (#78)

## v1.5.2 — 2026-11-28

### Documentation
- **readme:** the README leads with what the plugin does, how to install it and where it fits in Action Platform (#74)

## v1.5.1 — 2026-11-28

### Bug Fixes
- **naming:** a connected account's stack is fitted to 60 characters so the template's `<stack>-api` function stays within Lambda's 64; the prefix comes from the platform's `aws_prefix` (53 at most, always `ap-<org>-`), so the session tag still scopes every resource. A longer name is cut and ends in 6 hex chars of the full name's sha256, the same on every deploy, rollback and delete; names that already fit do not change (#66)

### Upgrade notes
- Requires action-platform 0.46.1.

## v1.5.0 — 2026-11-28

### Features
- **connection:** `check_connection` assumes the connected account's deploy role with the organization's own OIDC token, as a deploy does, and asks who it is; a refused trust policy is `unauthorized` and the token's subject and session-tag prefix come back as facts (#65)

## v1.4.0 — 2026-11-28

### Features
- **strategies:** deployment strategies through a weighted `live` alias: recreate, canary, blue-green and rolling (linear); shadow is refused, Lambda cannot mirror invocations (#61)
- **health:** CloudWatch Errors and Throttles of the new version, plus the stack's health route (#61)

### Upgrade notes
- Requires action-platform 0.40.0.
- Update the `action-platform-connect` stack for `cloudwatch:GetMetricStatistics` (used by health), and re-apply the overlay once per app to add the `live` alias.

## v1.3.1 — 2026-11-28

### Bug Fixes
- **readiness:** an observed stack skips the platform's credentials and permissions

### Chores
- ignore the build directory

# Changelog

## v1.3.0 — 2026-09-27

### Features
- **health:** a Lambda deploy succeeds only once the function answers
- **stack:** a failed deploy names the resource and why

### Refactoring
- one ABC per responsibility, the target composes them

### Docs
- **readme:** describe 1.2.2 — Connect AWS, roles by path, stack per scope

### CI
- lint the overlay for every language and the connect template

## v1.2.2 — 2026-09-27

### Bug Fixes
- **target:** refuse an old overlay on a connected account; clear a stack whose delete failed

## v1.2.1 — 2026-09-27

### Bug Fixes
- **target:** name the stack after the scope; clear a ROLLBACK_FAILED first creation

## v1.2.0 — 2026-09-27

### Bug Fixes
- **connect:** scope execution roles by IAM path, not by name

## v1.1.0 — 2026-09-27

### Features
- **plugin:** Connect AWS opens CloudShell with the connect command copied

## v1.0.0 — 2026-09-25

### Breaking Changes
- remove the deploy proxy

### Features
- **connect:** deploy through an IAM-only stack instead of the proxy

## v0.5.0 — 2026-09-19

### Features
- **overlay:** one template for every language, built by ap-build package

## v0.4.1 — 2026-09-18

### Refactoring
- **proxy:** one module per responsibility — settings, apps, roles, registry, credentials, auth, service; app.py is the HTTP edge

## v0.4.0 — 2026-09-18

### Features
- **shell:** sam output streams to the platform's job log line by line; needs action-platform ≥ 0.23.0

## v0.3.11 — 2026-09-18

### Features
- **readiness:** aws/lambda says whether a release can reach a stage before the deploy — tooling, overlay, stack name, credentials, stack state, permissions simulated against the deploy role, `sam validate --lint`
- **proxy:** the deploy role may simulate its own policy (policy version 3, refreshed on the next credentials request); `credentials` answers `deploy_role`

## v0.3.10 — 2026-09-18

### Bug Fixes
- **proxy:** the deploy role may read the public Lambda Web Adapter layer

## v0.3.9 — 2026-09-18

### Bug Fixes
- **lambda:** a stack left in ROLLBACK_COMPLETE is deleted before the deploy
- **overlay:** the Ruby recipe drives bundler by environment and leaves the project untouched; the handler passes rubocop and loads its gems through bundler/setup
- **overlay:** the Ruby package leaves puma and rackup out — no native extension, no compiler on the build host

## v0.3.8 — 2026-09-16

### Breaking Changes
- **overlay:** aws/lambda for every web language — Node and Spring through the Lambda Web Adapter, Go through aws-lambda-go-api-proxy, Ruby through a Rack call; per-language template.yaml and Makefile

### Bug Fixes
- **proxy:** deleting an app whose role is already gone — look with GetRole first, and let the function list a path-less role name

### Docs
- the overlay per language

### Tests
- **proxy:** delete drops both roles, skips one already gone

## v0.3.7 — 2026-09-16

### Features
- **target:** delete drops the stage's stack and, once no stage is left, the app on the proxy

### Docs
- destroy through the proxy

### Tests
- **target:** delete — other stage alive, last stage, no org.manage

## v0.3.6 — 2026-09-16

### Features
- **target:** the stack is named from the prefix the proxy granted — samconfig.toml's stack_name is not the organization's business

### Bug Fixes
- **proxy:** retry AssumeRole while IAM propagates a role just created — the first deploy of an app

### Docs
- stack name through the proxy
- **proxy:** deploy.sh points at Plugins → AWS Lambda; the first deploy registers the app

### Tests
- **target:** --stack-name follows the granted prefix
- **proxy:** credentials wait for the role

## v0.3.5 — 2026-09-15

### Features
- **proxy:** an app the proxy does not know is registered on the first deploy when the token carries org.manage

### Docs
- the first deploy registers the app

### Tests
- **proxy:** registration on the way, and the refusal when the token may not

## v0.3.4 — 2026-09-15

### Features
- **plugin:** declare proxy_url as an option and the name AWS Lambda — the platform draws the form

### Refactoring
- **shell:** no plugins volume to carry into a child — AP_PLUGINS_DIR is gone from the core

### Docs
- the form is on the card
- the proxy url is set under Plugins → AWS Lambda

### Tests
- **shell:** the child env

### Build
- action-platform>=0.17.9 (Plugin.options)

## v0.3.3 — 2026-09-15

### Features
- **target:** the proxy url and app come from the platform (ctx.env) when platform.toml does not name them

### Bug Fixes
- **overlay:** the layer builds from wheels for arm64/python3.12 on any host, without poetry
- **overlay:** cfn-lint ignores E3031 on the empty ExecutionRoleArn default; sam runs without the telemetry notice
- **proxy:** keep the boundary's description — changing it replaces the named policy and the update fails
- **proxy:** GetRole on a role that does not exist yet is checked without the path; AWS errors answer 500 with the reason

### Docs
- **readme:** organization-wide proxy url

### Tests
- **target:** proxy named by the platform
- **shell:** telemetry off in every child env

### Style
- **overlay:** tools formatted like the generated repository lints them

## v0.3.2 — 2026-09-15

### Bug Fixes
- **shell:** python -m awscli/samcli children see the plugins volume through PYTHONPATH

### Tests
- **shell:** module_env carries the plugins dir

## v0.3.1 — 2026-09-15

### Features
- **cli:** action-platform aws-lambda proxy health|create|show|grant|delete
- **overlay:** ExecutionRoleArn parameter for a role the proxy created
- **target:** proxy_url + app under [deploy] take credentials from the deploy proxy
- **proxy:** deploy proxy — a SAM app that grants deploy on an app and hands out its deploy-role credentials

### Bug Fixes
- **proxy:** UpdateAssumeRolePolicy for the second create; boundary scoped per app through the role's prefix tag
- **proxy:** verify RS256 with the standard library — no compiled dependency, no pip in sam build; runtime python3.13

### Docs
- **readme:** rewrite — credentials order, proxy install and API, boundary, where deploys run
- **readme:** boundary per app, idempotent roles, where deploys run
- **readme:** deploy.sh
- **readme:** the deploy proxy

### Tests
- **proxy:** prefix tag on the execution role
- **proxy:** RS256 verification against a signed token
- **proxy:** client, target and handler decisions

### CI
- **lint:** exclude overlays from ruff, the generated project lints them with its own import layout

### Chores
- **deps:** cryptography for the oidc tests
- **gitignore:** sam build output and the proxy's local samconfig
- **proxy:** deploy.sh — build, deploy, print the proxy url and the next steps
- **deps:** boto3 and PyJWT for the proxy tests; pytest testpaths

## v0.3.0 — 2026-09-15

### Features
- aws and sam run as python -m from the plugin's own dependencies when not on PATH; core 0.17

### Bug Fixes
- **overlay:** lambda_handler imports sorted the way ruff wants

### Build
- role_arn needs action-platform 0.17

## v0.2.0 — 2026-09-15

### Features
- role_arn assumes a role with the platform's OIDC token — no access keys

## v0.1.0 — 2026-09-15

### Features
- aws/lambda and aws/amplify deploy targets with overlays, aws.* tools, action-platform aws commands

### Refactoring
- apx-aws-lambda — only the aws/lambda target, tools as aws_lambda_<name>

### CI
- explicit ruff rule set
- publish to PyPI on release with trusted publishing; code quality on pull requests

### Style
- import order

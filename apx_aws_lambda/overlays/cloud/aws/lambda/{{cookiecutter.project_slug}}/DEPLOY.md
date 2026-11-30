# Deploy — AWS Lambda (SAM)

Overlay `cloud/aws/lambda`. The app runs on Lambda (arm64; Node on the arch of the machine that builds it, since its native addons compile there, through the `Architecture` parameter) behind an HTTP API Gateway, the same way in every language: the **Lambda Web Adapter** layer starts the app as an HTTP server on `$PORT` (8080) and proxies the API Gateway events to it. `sam build` follows the one-line `Makefile` the overlay left — `ap-build package` — which assembles the app, its dependencies and `run.sh` (`exec <start command>`) into the function's artifact:

| Language | Runtime | `ap-build package` | `run.sh` |
|---|---|---|---|
| Python | `python3.14` | the project's wheel and its dependencies, built for arm64 | `uvicorn app:app --port $PORT` |
| Node | `nodejs26.x` | `dist/` and the pruned `node_modules` | `node dist/server.js` |
| Java, Kotlin | `java25` | `target/*.jar` as `app.jar` | `java -jar app.jar --server.port=$PORT` |
| Go | `provided.al2023` | one static binary named `bootstrap` from `./cmd/server` | — the binary itself; the adapter runs as an extension |
| PHP | `provided.al2023` | the app and its production `vendor/` under `app/`, a static PHP CLI for arm64 as `bin/php` | `bootstrap`: `php -S 0.0.0.0:$PORT -t public`; writable paths (Laravel's storage and caches, SQLite) under `/tmp` |
| Rust | `provided.al2023` | one static musl binary named `bootstrap` (`[build] bin` picks it when the crate has several) | — the binary itself |
| C# | `provided.al2023` | a self-contained `dotnet publish` for `linux-arm64` of the `Microsoft.NET.Sdk.Web` project (`[build] project` picks it) | `bootstrap` runs the published executable |

Ruby apps do not run on aws/lambda: native gems built on the platform's Debian worker need a newer glibc than Lambda's Amazon Linux 2023. Deploy them with docker.

Node apps whose dependencies carry native addons do not run on aws/lambda either, for the same reason. Readiness refuses one whose lockfile shows a production package that builds native code (`hasInstallScript` in `package-lock.json`, `requiresBuild` in `pnpm-lock.yaml`) and names it; a deploy whose built artifact holds a `*.node` file stops before `sam deploy`. Deploy them with docker. Pure-JS Node apps deploy as usual.

`[build] start` (or `[build] package`, `[build] main`) in `platform.toml` overrides the language's default. `ap-build` comes with the platform's worker and with the `build-<language>` images; `pip install "ap-build @ git+https://github.com/actionplatform/images-base@v0.5.0"` puts it on a machine.

The route is `/health` — API Gateway reserves `/ping` on `execute-api` and answers it itself.

## Local

```bash
pip install aws-sam-cli "ap-build @ git+https://github.com/actionplatform/images-base@v0.5.0"
sam build
sam local start-api            # http://127.0.0.1:3000/health
sam deploy                     # dev stack
sam deploy --config-env prod   # prod stack
```

### Windows

`sam build` runs the `Makefile`, so it needs `make`. Without it (PowerShell, no WSL), `ap-build sam-build` leaves what `sam build` would: the same `ap-build package` under `.aws-sam/build/ApiFunction` and the built `template.yaml`. `sam deploy` and `sam local` read it as usual, and SAM zips `run.sh`/`bootstrap` as executable.

```powershell
pip install aws-sam-cli "ap-build @ git+https://github.com/actionplatform/images-base@v0.5.0"
ap-build sam-build
sam local start-api            # needs Docker Desktop
sam deploy
sam deploy --config-env prod
```

Python wheels are fetched for the Lambda platform, and Go, Java, Kotlin and C# cross-build from Windows. A Node dependency with native code, PHP without a local PHP, and Rust without `cargo-zigbuild` build in the language's build image instead, the one the platform builds with:

```powershell
docker run --rm -v "${PWD}:/w" ghcr.io/actionplatform/build-<language> sam-build
sam deploy
```

On Windows a `[build]` line in `platform.toml` runs through `sh` when one is on PATH (Git Bash), else through `cmd`.

Through a connected AWS account the stack is named `ap-<org>--<app>--<scope>` (`Stage` takes the scope's name; a stack made before keeps its `ap-<org>-<project>-<app>-<scope>` name) and `--stack-name` is set by the target; `samconfig.toml`'s `stack_name` only matters for a deploy from a machine.

## CI

`.github/workflows/deploy.yml` deploys on push: `develop` → dev, `master`/`main` → prod. Per environment: secret `AWS_DEPLOY_ROLE_ARN` (OIDC role); optional `DOMAIN_NAME` var + `DOMAIN_CERTIFICATE_ARN` secret for a custom domain. The toolchain comes from `actionplatform/ci-github/setup` (reads `platform.toml`).

## Files

```
template.yaml        # SAM resources: function, HTTP API (a deps layer for Python)
samconfig.toml       # dev / prod stacks
Makefile             # sam build's recipe: ap-build package (ap-build sam-build without make)
run.sh | lambda_handler.* | cmd/lambda/   # how the language's app is started on Lambda
```

## Requirements — IAM

`requirements/` declares the least privilege the deploy role needs. Create it once per account:

```bash
sed -i "s/ACCOUNT_ID/$(aws sts get-caller-identity --query Account --output text)/g" requirements/*.json
aws iam create-role --role-name {{ cookiecutter.project_slug }}-deploy --assume-role-policy-document file://requirements/trust.json
aws iam put-role-policy --role-name {{ cookiecutter.project_slug }}-deploy --policy-name deploy --policy-document file://requirements/policy.json
```

PowerShell:

```powershell
$account = aws sts get-caller-identity --query Account --output text
Get-ChildItem requirements/*.json | ForEach-Object { (Get-Content $_ -Raw) -replace 'ACCOUNT_ID', $account | Set-Content $_ -NoNewline }
aws iam create-role --role-name {{ cookiecutter.project_slug }}-deploy --assume-role-policy-document file://requirements/trust.json
aws iam put-role-policy --role-name {{ cookiecutter.project_slug }}-deploy --policy-name deploy --policy-document file://requirements/policy.json
```

`trust.json` trusts GitHub OIDC for this repo only. Put the role ARN in the `AWS_DEPLOY_ROLE_ARN` secret.

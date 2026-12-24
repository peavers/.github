# Reusable workflows (on: workflow_call)

## The golden path (v1)

Every repo builds the same few ways, so its own workflow should be a few
lines that call these. Pin to `@v1`: the tag only moves once a change has
passed in a canary repo, and a breaking change becomes `@v2`.

| Workflow | What it does |
| --- | --- |
| `rust.yml` | `cargo fmt --check`, `clippy -D warnings`, `test`; optional Postgres service, Nexus cargo registry |
| `node.yml` | `npm install`, then `npm run <script>` for each of `scripts` (default `lint test build`) |
| `gradle.yml` | `./gradlew build` with Java 25; optional Postgres service, Nexus maven |
| `image.yml` | Build a Dockerfile or Jib image and push it to ECR, tagged with the semver or 7-char SHA (or `tag`) |
| `deploy.yml` | Record new image tags in the deploy repo's manifests and commit; Argo CD applies the commit |
| `dispatch.yml` | Send a `repository_dispatch` to another repo as the valhalla-ci App, e.g. parses-infra's `image-published` |
| `cdk-app.yml` | Test and deploy an app on AWS from its `<app>-cdk` repository, with the app checked out beside it |
| `wrangler.yml` | Build and publish a Cloudflare Worker: npm scripts, `wrangler deploy [--env]`, Worker secrets from Vault or a bulk JSON secret, optional smoke test |
| `ios-ci.yml` | Swift apps: `scripts/dev/check.sh` on Linux (pull requests), `scripts/ci.sh` on macOS when asked |
| `ios-testflight.yml` | Archive an iOS, tvOS or Mac app, sign with the shared Apple identity over OIDC, upload to TestFlight; skips cleanly until `APPLE_SIGNING_ROLE_ARN` is set |
| `dependabot-automerge.yml` | Turn on auto-merge for Dependabot's patch and minor updates, so they merge when the default branch's required checks pass; majors stay open |

Nothing here holds cluster credentials: a deploy is a commit to
`peavers-code/kubernetes-cluster` (or another deploy repo), Argo CD applies it
and posts `argocd/<app>` on that commit.

A whole service, CI and deploy:

```yaml
name: CI
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
  id-token: write   # Vault (Nexus, the deploy commit) and AWS (ECR), all OIDC
jobs:
  ci:
    uses: peavers/.github/.github/workflows/node.yml@v1
  image:
    needs: ci
    if: github.ref == 'refs/heads/main'
    uses: peavers/.github/.github/workflows/image.yml@v1
    with:
      image: peavers/addonsentry-admin
  deploy:
    needs: image
    uses: peavers/.github/.github/workflows/deploy.yml@v1
    with:
      path: kubernetes/addonsentry-admin
      images: peavers/addonsentry-admin=${{ needs.image.outputs.version }}
```

parses.gg services deploy through parses-infra instead, which records full
commit SHAs: build with `tag: ${{ github.sha }}`, then `dispatch.yml` with
`repository: parses-gg/parses-infra`, `event-type: image-published` and a
payload naming the component and tag.

Repo-specific checks stay as their own job beside `ci`.

## Apple apps

An app repo's CI and deploy are two short callers:

```yaml
# ci.yml
on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  ci:
    if: github.event_name != 'push'
    uses: peavers/.github/.github/workflows/ios-ci.yml@v1
    with:
      linux: ${{ github.event_name == 'pull_request' }}
      macos: ${{ github.event_name == 'workflow_dispatch' }}
  deploy:
    if: github.event_name == 'push'
    uses: ./.github/workflows/deploy.yml
    permissions:
      contents: read
      id-token: write   # a called workflow can't grant itself more than its caller holds

# deploy.yml
on:
  push:
    tags: ['v*']
  workflow_dispatch:
    inputs:
      version:
        type: string
  workflow_call:
concurrency:
  group: deploy-testflight
  cancel-in-progress: false
permissions:
  contents: read
  id-token: write
jobs:
  testflight:
    uses: peavers/.github/.github/workflows/ios-testflight.yml@v1
    with:
      app-name: Budget
      team-id: ${{ vars.APPLE_TEAM_ID }}
      project: Budget.xcodeproj
      scheme: Budget
      version: ${{ inputs.version }}
      bundle-ids: ${{ vars.BUNDLE_ID_PREFIX }}.budget
      profile-settings: BUDGET_PROFILE_APP ${{ vars.BUNDLE_ID_PREFIX }}.budget
```

Entitlements that depend on a capability someone has to tick by hand go in
`build-settings`, gated on a repo variable in the caller, e.g.
`APP_ENTITLEMENTS=${{ vars.CAPABILITIES_READY == 'true' && 'App/App.entitlements' || '' }}`.

A deploy that needs steps the workflow doesn't have composes the actions it is
made of: `actions/xcode-setup`, `actions/apple-signing` (OIDC, keychain, App
Store Connect key, profiles, ExportOptions.plist, optional Push),
`actions/testflight-upload` (archive, export, artifact, app-record check,
upload) and `actions/apple-signing-cleanup` (with `if: always()`). The
provisioning tool and `asc.py` live in `actions/apple-signing`; apps don't
carry copies.

## Dependabot

Each repo keeps its own `.github/dependabot.yml` (what to update, grouped,
with a cooldown) and a caller that lets the small updates merge themselves:

```yaml
# .github/workflows/dependabot.yml
name: Dependabot
on: pull_request_target
permissions: {}
jobs:
  automerge:
    if: github.event.pull_request.user.login == 'dependabot[bot]'
    permissions:
      contents: write
      pull-requests: write
      id-token: write   # Vault, for the valhalla-ci App token
    uses: peavers/.github/.github/workflows/dependabot-automerge.yml@v1
```

It only enables GitHub's auto-merge, so the repo must allow auto-merge and its
default branch must require at least one status check (a ruleset); without one
it fails and leaves the PR open rather than merge before CI runs. It never
checks out the PR, which is what makes `pull_request_target` safe here.
Application updates merge as the valhalla-ci App so the merge commit runs the
push-to-main build and deploy (a GITHUB_TOKEN merge starts no workflows);
GitHub Actions updates merge with GITHUB_TOKEN and deploy nothing.

A `dependabot.yml` in the same shape for every ecosystem:

```yaml
version: 2
updates:
  - package-ecosystem: npm
    directory: /web
    schedule:
      interval: weekly
    cooldown:
      default-days: 3        # let a bad release be yanked first; security updates skip it
    groups:
      npm:                   # patches and minors together: one PR that merges itself
        update-types: [minor, patch]
```

Majors arrive one PR each and wait for a person.

## Everything else

. Reference as:
#   uses: peavers/.github/.github/workflows/<file>@v1

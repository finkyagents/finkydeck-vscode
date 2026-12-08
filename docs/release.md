# Publishing to the Marketplace

The extension is published to the Visual Studio Marketplace from CI, with no stored token. GitHub hands the
release job a short-lived OIDC token, and the Marketplace trusts it through a **Trusted Publishing** policy that
names this repository, its release workflow and its `release` environment. The maintainer approves each run of
that environment before the job can publish.

Three pieces are set up once, by a maintainer, outside the code: the publisher, the environment and the policy.

## The publisher

The extension's manifest, `vscode/package.json`, says `"publisher": "finkyagents"`. That publisher is made at
<https://marketplace.visualstudio.com/manage>: sign in, choose **Create publisher**, and give it that same ID
and a display name. The ID cannot be changed later, and it must match the manifest.

## The release environment

The `release` environment has the maintainer as its only required reviewer, since any one listed reviewer
can approve a run; self-review allowed, since the maintainer starts a release and is its only reviewer; and
admin bypass off, so no one can skip the approval.
`scripts/release_environment.py` makes it through `gh api` and checks it, signed in as a repository admin:

```sh
uv run --locked python scripts/release_environment.py create   # make or update it, then check it
uv run --locked python scripts/release_environment.py check    # exits 1 and names each setting that differs
```

The repository comes from `vscode/package.json` and the reviewer from the `*` line of `.github/CODEOWNERS`;
`--repo OWNER/NAME` and `--reviewer LOGIN` override them. The same settings are under the repository's
**Settings → Environments → release**.

## The Trusted Publishing policy

On the publisher's page at <https://marketplace.visualstudio.com/manage>, open the **Trusted Publishing** tab,
expand **Create** and fill in:

| Field | Value |
|---|---|
| Policy name | `Release workflow` |
| Repository owner | the part of `finkyagents/finkydeck-vscode` before the slash |
| Repository | the part after it |
| Workflow | `release.yml` |
| Environment | `release` |

The policy then shows on that tab, for `release.yml` and `release`, with its status and last use. A job that
runs any other workflow, or outside the `release` environment, cannot publish.

The release job itself needs `id-token: write` in its `permissions` and runs `vsce publish --oidc` in the
`release` environment. If the token exchange fails, the publish fails: it does not fall back to a stored
token.

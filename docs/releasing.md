# Releasing EPUB to Audiobook

A tag only prepares Actions artifacts. Publication requires a separate
**Publish release** dispatch on `main`, the exact tag and the numeric ID of a
successful **Prepare release** run. Anyone with repository read access may be
able to download Actions artifacts.

## Release permissions

GitHub **Immutable Releases** is enabled. Published release tags and assets
cannot be changed. [CODEOWNERS](../.github/CODEOWNERS) assigns review of
release, build and dependency files to `@p0n1`. We recommend enabling
**Require review from Code Owners** in branch protection for `main`.

Only `p0n1` (GitHub user ID `36690236`) may start or rerun these workflows in
`p0n1/epub_to_audiobook`. Publish also checks the original actor and any
reported rerun actor and repository on the preparation run.

1. Protect the default branch `main` and require review for workflow changes.
   The `release-tags` ruleset protects `v*` tags. It restricts creation, updates
   and deletion and blocks non-fast-forward changes. Only repository admins
   can bypass it.
2. Both GitHub environments, `release` and `pypi`, allow only the `main` branch,
   require reviewer `p0n1` and set `can_admins_bypass: false`. Keep
   `prevent_self_review: false` for a single maintainer. Otherwise the only
   person who can dispatch a release cannot approve it.
3. Allow Actions to run the referenced actions and reusable CI. The `release`
   job needs repository contents and package write access. Grant the repository
   Actions write access to the existing GHCR package if necessary. Check package
   visibility separately. Reserve Actions storage for the two-platform OCI archive.
4. To publish to PyPI, configure a Trusted Publisher for `epub-to-audiobook`
   with owner `p0n1`, repository `epub_to_audiobook`, workflow `publish.yml`
   and environment `pypi`. Use a pending publisher for a new project.
   The upload job has only OIDC token permission and no checkout. The repository
   must allow anonymous Git reads for the post-approval ref checks. No long-lived
   PyPI credentials are required.

These checks cover the release workflows. Collaborators with repository
`write` access may still manage unlocked GitHub releases directly or create
custom workflows on new branches.

## Prepare and review

1. Merge matching versions in `pyproject.toml`, `frontend/package.json` and both
   root entries in `frontend/package-lock.json`. Run `uv lock` and review its diff.
   Check the installation examples in the README and guides before tagging.
   The README also becomes the package description. Keep a working GitHub
   wheel link until the new release is public. Before the first PyPI build,
   remove the unpublished notice from the package description. Document the
   new uv commands once the index install is verified.
   To write release notes for users, include `docs/releases/<tag>.md` in the
   tagged commit, for example `docs/releases/v0.13.0.md`. Preparation uses the
   file as the full GitHub release description. If it is missing, preparation
   lists commit subjects since the previous stable tag.
2. Create one new stable tag such as `v1.10.0` at the tip of `main`. Use three
   decimal components without leading zeros. Keep `main` and the tags unchanged
   through approval and publication. Only the highest stable version qualifies.
3. Wait for **Prepare release** to succeed. It calls the full CI workflow,
   including Windows, Chromium, Python, packaging and Docker tests. CI builds the
   SPA, creates the sdist, builds the release wheel from it, checks both with
   Twine and tests the installed UI. Before artifact upload and again before
   publication, `.github/check_dist.py` checks the archives for private files,
   local home paths and common credential patterns. The sdist must use the
   GitHub runner account or normalized root ownership. If a check fails,
   inspect the build privately and keep sensitive values out of public logs.
   Preparation also exports the amd64/arm64 image. Review `notes-<tag>`,
   `dist-<tag>` and `image-<tag>`. Record the number after `/actions/runs/`
   in the run URL. Use that same ID for every destination.

## Dispatch

In Actions, select **Publish release → Run workflow**, choose `main`, type the
full tag and preparation run ID, and select one target.

| Target | Effect |
| --- | --- |
| `github-ghcr` (default) | Publish GitHub release assets and GHCR only. |
| `github-ghcr-pypi` | Publish GitHub and GHCR first, then request PyPI approval. |

Before each approval, confirm the target, current main SHA, newest tag, run ID
and SHA-256 values in the verification summary. Reject stale requests. After
approval the workflow rechecks the highest stable tag and both commit IDs
before publishing. After upload it checks the complete set of filenames and
SHA-256 digests on PyPI, including skipped files. For production,
verify the public GitHub release, the GHCR version, commit and `latest` tags
on both architectures, and the PyPI file digests if enabled.

## Recovery

- For a failed preparation, rerun failed jobs only. Never replace a reviewed
  artifact. Use a new version if the build must change or artifacts expired.
- For publication, dispatch again with the **same preparation ID**. Every attempt
  needs fresh verification. Rerunning only a failed upload cannot reuse a prior
  attempt's staged packages. Dispatches are serialized.
- An existing GitHub release or draft must have exactly the prepared asset
  names and identical file bytes. Its description must match `notes.md`
  after normalizing CRLF to LF, allowing a single trailing newline difference.
- The workflow rejects drafts with missing or extra assets or mismatched notes.
  Confirm the reviewed tag is still a draft and check SHA-256 digests against
  the verification summary. Investigate any differences before restoring the
  exact assets from the same run's `dist-<tag>` and the reviewed `notes.md`.
  Leave the draft unpublished and dispatch again only once everything matches.
- GHCR retries reuse version and commit tags only when the raw image index
  matches exactly. Only `latest` can move. Resolve registry access errors
  before retrying. Keep this workflow the sole writer to avoid concurrent pushes.
- Index updates can take time. If verification still fails after the short
  retry window, compare all published files with the summary before retrying.
  Stop on unexpected files or different digests, even if the upload was skipped.
- If main advanced or a newer tag exists, prepare a new version. Never move a
  tag, overwrite published files or roll back `latest` by replaying an old run.

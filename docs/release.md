# Release h2run

A push runs CI. Only the manually dispatched [Publish to PyPI workflow](https://github.com/kumarsaaditya/h2run/blob/main/.github/workflows/publish.yml) can request a PyPI identity. It builds from the selected Git tag, checks the version and installs and tests the wheel. A separate job downloads those distributions and publishes them using [Trusted Publishing](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).

## One-time setup

1. In the repository settings, create the GitHub environment `pypi`. Restrict deployments to the protected `main` branch and configure any reviewers you want.
2. For a first publication, open [PyPI publishing settings](https://pypi.org/manage/account/publishing/) and add a pending GitHub publisher. If the project already exists under your account, configure its publisher on the project instead.

| PyPI field | Value |
| --- | --- |
| Project | `h2run` |
| Owner | `kumarsaaditya` |
| Repository | `h2run` |
| Workflow filename | `publish.yml` |
| Environment | `pypi` |

A pending publisher does not reserve the project name. Keep credentials out of the repository and distribution files.

## Release a tested revision

1. Push the reviewed commits and wait for [CI](https://github.com/kumarsaaditya/h2run/actions/workflows/ci.yml) to pass on the release commit.
2. Confirm that `src/h2run/__init__.py` contains the intended version. In [GitHub Releases](https://github.com/kumarsaaditya/h2run/releases/new), create the corresponding tag on that exact commit. For the first release use `v0.1.0` and the [release notes](v0.1.0.md). Publish the GitHub release.
3. Open [Publish to PyPI](https://github.com/kumarsaaditya/h2run/actions/workflows/publish.yml), choose **Run workflow** from `main` and enter that tag. This publishes the source distribution and wheel publicly. A published version cannot be overwritten.
4. After publication, check the install from a new environment outside the checkout.

```bash
CHECK_DIR=$(mktemp -d)
python3 -m venv "$CHECK_DIR"
"$CHECK_DIR"/bin/python -m pip install h2run==0.1.0
"$CHECK_DIR"/bin/h2run --version
"$CHECK_DIR"/bin/python -m h2run.benchmark
```

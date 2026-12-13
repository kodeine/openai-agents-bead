# Release checklist

1. Build both distributions from the reviewed checkout. Install `build` and
   `twine`, then run `python -m build` and
   `python -m twine check --strict dist/*`. Review the wheel and sdist contents.
2. Install the wheel and `pytest pytest-asyncio` in a fresh environment. Copy
   `tests/` outside the checkout and run
   `python -m pytest -q tests/test_contract.py` with that environment's Python.
3. From the same installation with `BEAD_API_KEY` set for a test account, run
   `BEAD_LIVE=1 python -m pytest -q tests/test_live.py`. The suite follows the
   [upstream provider checklist](https://github.com/openai/openai-agents-python/blob/v0.27.0/docs/sandbox/custom-providers.md#package-and-test-the-integration).
4. Register a [pending Trusted Publisher](https://pypi.org/manage/account/publishing/)
   from the PyPI account that will own the package. For an existing project,
   use the project's Publishing settings.

   | PyPI field | Value |
   | --- | --- |
   | Project name | `openai-agents-bead` |
   | Owner | `kodeine` |
   | Repository name | `openai-agents-bead` |
   | Workflow filename | `publish.yml` |
   | Environment name | `pypi` |

5. When the release is approved, tag the reviewed commit `v0.1.0` and publish
   its GitHub release. `.github/workflows/publish.yml` builds and checks the
   distributions and sends them to PyPI using Trusted Publishing.
6. Confirm the published PyPI install and the public GitHub issue tracker
   before updating the upstream integration issue.

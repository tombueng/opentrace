# Continuous integration and releases

The workflow is [`.github/workflows/ci.yml`](../.github/workflows/ci.yml); every job calls a step of
[`scripts/ci.sh`](../scripts/ci.sh), so a local run shows what CI does. [`.gitlab-ci.yml`](../.gitlab-ci.yml) uses the same script.
The workflow runs on pushes to `main`, on pull requests, on tags `v*` and by hand.

## Jobs

| Job | `scripts/ci.sh` step | What it checks |
|---|---|---|
| Firmware (ARM) and UI assets | `firmware` | Builds `otd`, `otdog`, `ownd` with the ARM cross compiler, with `-Wall -Wextra` and no undefined symbol; bakes `ui_build/bg.raw` and `font.bin`. |
| Host simulation and tests | `host` | Builds the PC simulation (`otd_host`) and the harnesses, runs the whole pytest suite (`tools/tests`) in parallel. A failed test is repeated once (`--lf`), because timing tests can flake on a loaded runner. |
| AddressSanitizer build and robustness tests | `asan` | Builds the firmware with AddressSanitizer and UBSan and runs the robustness tests and the link and interaction fuzzers against it. Lowers `vm.mmap_rnd_bits` to 28 first (see below). |
| Web tests, link check, publish check | `web` | `web/tests/run.mjs` (node), `tools/check_all_links.py` (every link in the Markdown files and the web app), `tools/publish_check.py` (no private paths, names or leftovers in the tree). |
| Installer scripts | none (inline) | `tools/install.py --help` and `--uninstall --dry-run` on Linux, macOS and Windows; syntax of `install.sh` and `install.ps1`. |
| Coverage and badges | `coverage`, `badges-push` | Only on pushes to `main`: measures coverage, writes the badge files, pushes them to the branch `badges`. |
| Release archives | `package` | After all other jobs: `dist/opentrace-<version>.tar.gz` and `.zip`; on a tag also attached to the GitHub release. |

AddressSanitizer maps its shadow memory at fixed addresses. Runner kernels with `vm.mmap_rnd_bits=32` can make the start fail with
`AddressSanitizer: DEADLYSIGNAL`; the `asan` step lowers the value with `sudo sysctl -w vm.mmap_rnd_bits=28` when `CI` is set. If a
sanitizer binary does not start, the test failure contains its stderr output.

## Running the steps locally

```bash
scripts/ci.sh firmware          # needs gcc-arm-linux-gnueabi, make, pillow, numpy, fonts-inter, fonts-firacode
scripts/ci.sh host              # needs gcc, make, qemu-user, numpy, pytest
scripts/ci.sh asan
scripts/ci.sh web               # needs node
PYTEST_ARGS="-n auto --timeout=300" scripts/ci.sh host    # parallel (pytest-xdist, pytest-timeout)
PYTEST_K="busview" scripts/ci.sh host                     # only tests matching an expression
```

Test work files go to `tools/work/ci`. Compiler warnings count as defects: the host, ARM and sanitizer builds are warning-free.

## Coverage

`python3 tools/coverage.py [--jobs N]` builds the host binaries with gcov instrumentation (`make COV=1`) in a copy of the tree
(`tools/work/covtree`), runs the whole test suite there and evaluates:

- C: line coverage of `target/otd/*.c` (gcov data of all host binaries merged per file),
- Python: line coverage of `tools/opentrace` and `tools/analysis` (pytest-cov),
- the number of passed pytest tests.

It needs gcc, gcov, pytest and pytest-cov (pytest-xdist for `--jobs`). The result is `tools/work/coverage/summary.json`, a table
per file is printed. The C figure counts only what the tests start through `target/otd` binaries; the unit programs
`tools/tests/*_unit.c`, which the tests compile on their own, are not instrumented. JavaScript is not measured.

## Badges

`python3 tools/make_badges.py` writes shields.io endpoint files to `tools/work/badges/`: `version`, `tests` (passed pytest and node
tests), `coverage-c`, `coverage-python`, `firmware-size` (KiB of the stripped ARM binary `target/otd/otd`). The job `coverage` pushes
them to the branch `badges`; the README refers to
`https://raw.githubusercontent.com/tombueng/opentrace/badges/<name>.json` through `img.shields.io/endpoint`. The CI status badge
comes from GitHub itself; the other badges in the README are static.

While the repository is private, `raw.githubusercontent.com` is not readable for shields.io, so the endpoint badges render only
after the repository is made public. The branch is created by the first run on `main`.

## Web app on GitHub Pages

[`.github/workflows/pages.yml`](../.github/workflows/pages.yml) publishes `web/` at `https://tombueng.github.io/opentrace/`. It is
switched off until the repository is public (the site is public, and Pages needs a public repository on a free account). To activate:

1. Make the repository public.
2. Settings > Pages > Source: GitHub Actions.
3. Set the repository variable `PAGES_ENABLED` to `true` (Settings > Secrets and variables > Actions > Variables).

WebUSB requires https; Pages serves it. Without Pages the app runs locally: `cd web && python3 -m http.server`, then open
`http://localhost:8000` in Chrome or Edge.

## Releasing

A tag `v<version>` starts the archive build: the job `package` builds `dist/opentrace-<version>.tar.gz` (Linux, macOS) and
`dist/opentrace-<version>.zip` (Windows) from the binaries of the `firmware` job, and attaches them to a GitHub release with generated
notes. The archives contain the repository layout with the prebuilt binaries, so the installer works without an ARM compiler.

Checklist before tagging:

1. The latest run of CI on `main` is green in all jobs.
2. Coverage did not drop: compare `tools/coverage.py` output (or the badges) with the previous release.
3. `python3 tools/publish_check.py` and `python3 tools/check_all_links.py` report nothing.
4. `VERSION` holds the new number; `CHANGELOG.md` has a dated section for it (move the entries of "Unreleased"), with the link list at the end of the file updated.
5. `docs/compatibility.md` and the status statements in `README.md` match what was tested.
6. Commit, then `git tag v<version>` and `git push origin main v<version>`.
7. After the run: download an archive, check `MANIFEST.md5`, run `./install.sh --dry-run` from the unpacked archive.

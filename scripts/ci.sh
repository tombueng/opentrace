#!/usr/bin/env bash
# The steps of the CI jobs (GitHub Actions and GitLab use the same script, so a local run shows what CI does).
#   scripts/ci.sh firmware   ARM firmware (otd, otdog, ownd) and the UI assets
#   scripts/ci.sh host       host simulation build and the test suite (pytest; needs gcc, make, numpy, pillow, pytest)
#   scripts/ci.sh asan       AddressSanitizer / UBSan builds (make host-asan) and the tests that use them
#   scripts/ci.sh web        web tests (node), link check, publish check
#   scripts/ci.sh package    release archives in dist/ (needs the output of "firmware")
#   scripts/ci.sh coverage   C and Python coverage of the test suite, badge files in tools/work/badges/ (needs pytest-cov, gcov)
#   scripts/ci.sh badges-push  commits tools/work/badges/*.json to the branch "badges" of origin (CI on main only)
# Environment: PYTEST_ARGS (extra pytest options, e.g. "-n auto --timeout=600"), PYTEST_K (a -k expression).
set -euo pipefail
cd "$(dirname "$0")/.."
BASETEMP=tools/work/ci
mkdir -p tools/work

pytest_run() {   # one retry of only the failed tests: a loaded runner can make timing tests flaky
  # shellcheck disable=SC2206
  # addopts of pytest.ini switch the cache off; the cache is needed for --lf, so it lives in tools/work (ignored by git)
  local args=(-q -o addopts= -o cache_dir=tools/work/cache --basetemp="$BASETEMP" ${PYTEST_ARGS:-})
  [ -n "${PYTEST_K:-}" ] && args+=(-k "$PYTEST_K")
  python3 -m pytest "${args[@]}" "$@" && return 0
  echo "== first run failed: repeating only the failed tests once =="
  python3 -m pytest "${args[@]}" --lf "$@"
}

case "${1:-}" in
  firmware)
    make -C target/otd arm
    make -C target otdog ownd
    python3 tools/ui_assets.py
    for f in target/otd/otd target/otdog target/ownd ui_build/bg.raw ui_build/font.bin; do
      [ -s "$f" ] || { echo "missing or empty: $f"; exit 1; }
    done
    ls -l target/otd/otd target/otdog target/ownd ui_build/bg.raw ui_build/font.bin
    ;;
  host)
    make -C target/otd host detect_host busview_host busstream_host
    python3 tools/ui_assets.py          # the host tests draw with the baked background and font
    pytest_run tools/tests
    ;;
  asan)
    # newer runner kernels use vm.mmap_rnd_bits=32, which the AddressSanitizer shadow memory does not survive (DEADLYSIGNAL at start)
    if [ -n "${CI:-}" ] && [ -r /proc/sys/vm/mmap_rnd_bits ] && [ "$(cat /proc/sys/vm/mmap_rnd_bits)" -gt 28 ]; then
      sudo -n sysctl -w vm.mmap_rnd_bits=28 || echo "could not lower vm.mmap_rnd_bits"
    fi
    make -C target/otd host-asan
    python3 tools/ui_assets.py
    pytest_run tools/tests/test_otd_robust.py tools/tests/test_otd_robust2.py tools/tests/test_otd_menu_cards.py tools/tests/test_otd_ui_details.py tools/tests/test_otd_horizontal.py tools/tests/test_otd_screen.py tools/tests/test_otd_profile.py
    ;;
  web)
    node web/tests/run.mjs
    python3 tools/check_all_links.py
    python3 tools/publish_check.py
    ;;
  coverage)
    # failing tests do not stop the run: the badges then show the failures
    python3 tools/coverage.py --jobs "${COV_JOBS:-auto}" || echo "== tests failed during the coverage run =="
    python3 tools/make_badges.py
    ;;
  badges-push)
    dir=tools/work/badges_branch
    rm -rf "$dir"; git worktree prune
    if git ls-remote --exit-code --heads origin badges >/dev/null 2>&1; then
      git fetch --quiet --depth 1 origin badges
      git worktree add --quiet --detach "$dir" FETCH_HEAD
    else
      git worktree add --quiet --detach "$dir" HEAD
      git -C "$dir" checkout --quiet --orphan badges
      git -C "$dir" rm -rfq . 2>/dev/null || true; git -C "$dir" clean -fdxq
    fi
    cp tools/work/badges/*.json "$dir"/
    git -C "$dir" add -A
    if git -C "$dir" diff --cached --quiet; then echo "badges unchanged"; exit 0; fi
    git -C "$dir" -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" commit -q -m "Update badges"
    git -C "$dir" push --quiet origin HEAD:refs/heads/badges
    ;;
  package)
    python3 tools/package.py "${2:-$(cat VERSION)}"
    ;;
  *)
    sed -n 2,11p "$0" | sed 's/^# \{0,1\}//'; exit 2
    ;;
esac

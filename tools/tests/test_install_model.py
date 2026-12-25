"""The model check of tools/install.py: before anything is written the scope is identified; unknown means no write of any kind."""
import json

import pytest

import install
from opentrace import profile as P
from test_install import FakeScope, PS_HANTEK, make_root, run, vendor_scope, PROFILE_CASES, VENDOR_RUN  # noqa: F401

CMDS = {c for _, c in P.DETECT_COMMANDS}


def scope_for(case, kind="hantek"):
    model = dict(PROFILE_CASES["base"])
    model.update(case["patch"])
    s = FakeScope(kind=kind, files={"/dso/run.sh": VENDOR_RUN}, model=model, identity=None)
    return s


def case_named(name):
    return next(c for c in PROFILE_CASES["cases"] if c["name"] == name)


def only_identification(scope):
    """True if the scope was only asked the read-only identification commands and nothing was written."""
    return all(c in CMDS for c in scope.log) and not scope.handed_over and not scope.started_otd and scope.files == {"/dso/run.sh": VENDOR_RUN}


@pytest.mark.parametrize("case", [c for c in PROFILE_CASES["cases"] if c["verdict"] != "match"], ids=lambda c: c["name"])
def test_unknown_scope_is_refused_and_nothing_is_written(tmp_path, case):
    root = make_root(tmp_path)
    s = scope_for(case)
    rc, text = run([], s, root)
    assert rc == install.EXIT_REFUSED, text
    assert only_identification(s), s.log
    assert "Nothing was changed" in text and "original program keeps running" in text
    assert "dump-system" in text and "CONTRIBUTING-DEVICES" in text           # what to do next


@pytest.mark.parametrize("flags", [["--install-boot"], ["--install-early"], ["--disable"], ["--install-logo"], ["--check"], ["--identify"]])
def test_every_mode_stops_at_an_unknown_scope(tmp_path, flags):
    s = scope_for(case_named("FPGA design 0x8108"))
    rc, _ = run(flags, s, make_root(tmp_path))
    assert rc == install.EXIT_REFUSED
    assert only_identification(s)


@pytest.mark.parametrize("name", [c["name"] for c in PROFILE_CASES["cases"] if c["verdict"] == "platform"])
def test_force_never_releases_an_unknown_board(tmp_path, name):
    s = scope_for(case_named(name))
    rc, text = run(["--force", "--install-boot", "--install-early"], s, make_root(tmp_path))
    assert rc == install.EXIT_REFUSED
    assert only_identification(s)
    assert "cannot be forced" in text


def test_force_releases_a_known_board_with_an_unknown_variant(tmp_path):
    s = scope_for(case_named("FPGA design 0x8108"), kind="otd")
    rc, text = run(["--force"], s, make_root(tmp_path))
    assert rc == 0, text
    assert "/own/profile.json" in s.files and "/own/otd" in s.files
    assert "read-only" in text
    assert json.loads(s.files["/own/profile.json"])["id"] == "dso5072p"          # the nearest profile: the firmware compares again at its start


def test_the_message_without_force_offers_force_only_for_a_variant(tmp_path):
    root = make_root(tmp_path)
    _, v = run([], scope_for(case_named("lcd 1")), root)
    assert "--force" in v and "cannot be forced" not in v
    _, p = run([], scope_for(case_named("other board")), root)
    assert "cannot be forced" in p


def test_known_unit_installs_and_the_profile_goes_first(tmp_path):
    s = scope_for({"patch": {}}, kind="otd")
    rc, text = run([], s, make_root(tmp_path))
    assert rc == 0, text
    puts = [c for c in s.log if c.startswith("PUT ")]
    assert puts[0] == "PUT /own/profile.json.new"
    assert puts.index("PUT /own/profile.json.new") < puts.index("PUT /own/otd.new")
    assert json.loads(s.files["/own/profile.json"])["support"] == "experimental"
    assert "DSO5072P" in text


def test_known_unit_on_the_original_program_is_identified_before_the_handover(tmp_path):
    s = scope_for({"patch": {}}, kind="hantek")
    s.files["/dso/run.sh"] = VENDOR_RUN
    seen = []
    orig = s.handover
    s.handover = lambda: (seen.append(list(s.log)), orig())[1]
    rc, _ = run([], s, make_root(tmp_path))
    assert rc == 0
    before = seen[0]
    first_write = next(i for i, c in enumerate(before) if c not in CMDS)
    assert CMDS <= set(before[:first_write])                                        # every identification command was asked before the first other command


def test_identify_only_reports_and_writes_nothing(tmp_path):
    s = scope_for({"patch": {}}, kind="otd")
    rc, text = run(["--identify"], s, make_root(tmp_path))
    assert rc == 0 and "Known model: DSO5072P (experimental)" in text
    assert all(c in CMDS for c in s.log) and "/own/profile.json" not in s.files


def test_write_functions_refuse_without_identification():
    s = FakeScope(kind="otd", identity=None)
    item = install.Item(__import__("pathlib").Path(__file__), "/own/x", "644")
    for fn in (lambda: install.put_verified(s, item, print), lambda: install.install(s, [item], [], print), lambda: install.install_boot(s, item, print),
               lambda: install.install_early(s, item, print), lambda: install.install_logo(s, b"x" * install.LOGO_SIZE, print),
               lambda: install.install_background(s, item, print)):
        with pytest.raises(install.ModelRefused):
            fn()
    assert s.files == {} and s.log == []


def test_uninstall_does_not_need_a_known_model(tmp_path):
    s = FakeScope(kind="otd", files={"/dso/run.sh": VENDOR_RUN}, identity=None)
    s.model = {k: "" for k in PROFILE_CASES["base"]}                               # an unreadable scope
    rc, _ = run(["--uninstall"], s, make_root(tmp_path))
    assert rc == 0
    assert not s.detect_log                                                         # not even asked


def test_detect_commands_fit_the_slow_shell_and_never_ask_for_the_serial_number():
    for _, c in P.DETECT_COMMANDS:
        assert len(c) <= 90 and "'" not in c
        assert "serial" not in c.lower()
    assert "i2c.log" in dict(P.DETECT_COMMANDS)["eeprom"] and "pcb|lcd|front|buf" in dict(P.DETECT_COMMANDS)["eeprom"]


def test_dry_run_mentions_the_model_check(tmp_path):
    lines = []
    assert install.main(["--dry-run", "--root", str(make_root(tmp_path))], out=lines.append) == 0
    assert "Which scope is this?" in "\n".join(lines)

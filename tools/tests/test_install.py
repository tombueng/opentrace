"""tools/install.py against an in-memory fake scope. Nothing here talks to USB."""
import hashlib
import json
from pathlib import Path

import pytest

import install
from opentrace import profile as P

ROOT = Path(__file__).resolve().parents[2]
PROFILE_CASES = json.loads((ROOT / "tools" / "tests" / "data" / "profile_cases.json").read_text())
DETECT_COMMANDS = P.DETECT_COMMANDS
VENDOR_RUN = b"#!/bin/sh\n# stand-in for the start script of the original program\nexec /dso/start_original\n"


@pytest.fixture(autouse=True)
def known_start_script(monkeypatch):
    monkeypatch.setattr(install, "VENDOR_RUN_MD5", hashlib.md5(VENDOR_RUN).hexdigest())


def make_root(tmp_path, with_ui=True):
    (tmp_path / "target" / "boot").mkdir(parents=True)
    (tmp_path / "target" / "otd").mkdir()
    (tmp_path / "ui_build").mkdir()
    (tmp_path / "target" / "otd" / "otd").write_bytes(b"OTD" * 20)
    (tmp_path / "target" / "otdog").write_bytes(b"DOG" * 5)
    (tmp_path / "target" / "ownd").write_bytes(b"OWND" * 10)
    (tmp_path / "target" / "ownui").write_bytes(b"OWNUI" * 10)      # still built, but never installed
    for n in ("boot.sh", "run.sh"):
        (tmp_path / "target" / "boot" / n).write_bytes((ROOT / "target" / "boot" / n).read_bytes())
    (tmp_path / "profiles").mkdir()
    for f in (ROOT / "profiles").glob("*.json"):
        (tmp_path / "profiles" / f.name).write_bytes(f.read_bytes())
    if with_ui:
        (tmp_path / "ui_build" / "bg.raw").write_bytes(b"\x01" * 100)
        (tmp_path / "ui_build" / "font.bin").write_bytes(b"\x02" * 50)
        (tmp_path / "ui_build" / "splash_00.raw").write_bytes(b"\x03" * 20)    # stale file of an old build: must be ignored
    return tmp_path


class FakeScope(install.Device):
    """Dict file system; sh() understands exactly the commands install.py issues."""

    def __init__(self, kind="otd", files=None, hantek_limit=None, identity="known", model=None):
        """identity: "known" = the scope was identified as a model with a profile (the tests of the upload logic do not repeat the identification),
        None = not identified (every write function has to refuse). model: replies of the read-only identification commands, see answer_detect()."""
        self.kind = kind
        self.identity = {"allowed_effective": True, "profile": "dso5072p", "name": "DSO5072P"} if identity == "known" else None
        self.model = model if model is not None else dict(PROFILE_CASES["base"])
        self.detect_log = []
        self.files = dict(files or {})
        self.logo, self.kernel_md5 = b"", install.VENDOR_KERNEL_MD5
        self.log, self.handed_over, self.started_otd, self.limit = [], False, False, hantek_limit

    def answer_detect(self, cmd):
        """The read-only identification commands (opentrace/profile.py DETECT_COMMANDS) answer from self.model; None = the command is none of them."""
        for key, c in DETECT_COMMANDS:
            if cmd == c:
                self.detect_log.append(key)
                text = self.model.get(key)
                return "" if text is None else text
        return None

    def sh(self, cmd):
        self.log.append(cmd)
        if self.kind == "hantek" and len(cmd) > 90:
            raise AssertionError(f"vendor shell command too long ({len(cmd)}): {cmd}")
        det = self.answer_detect(cmd)
        if det is not None:
            return det
        out = ""
        for part in [p.strip() for p in cmd.split(";")]:
            w = part.split()
            if not w or w[0] == "sync":
                continue
            if w[0] == "md5sum":
                p = w[1]
                out = f"{hashlib.md5(self.files[p]).hexdigest()}  {p}\n" if p in self.files else f"md5sum: {p}: No such file or directory\n"
            elif w[0] == "rm":
                for a in w[1:]:
                    if not a.startswith("-"):
                        self.files.pop(a, None)
                        for k in [k for k in self.files if k.startswith(a.rstrip("/") + "/")]:
                            self.files.pop(k)
            elif w[0] == "flash_eraseall":
                if w[1] == "/dev/mtd1":
                    self.logo = b""
            elif w[0] == "nandwrite":
                if w[-2] == "/dev/mtd1":
                    self.logo = self.files[w[-1]]
            elif w[0] == "dd" and "mtd1ro" in part:
                self.files["/tmp/logo_md5.txt"] = (hashlib.md5(self.logo[:768000].ljust(768000, b"\xff")).hexdigest() + "  -\n").encode()
            elif w[0] == "dd" and "mtd2ro" in part:
                self.files["/tmp/k_md5.txt"] = (self.kernel_md5 + "  -\n").encode()
            elif w[0] == "mkdir":
                pass
            elif w[0] == "chmod":
                pass
            elif w[0] == "mv":
                self.files[w[2]] = self.files.pop(w[1])
            elif w[0] == "cp":
                self.files[w[2]] = self.files[w[1]]
            elif w[0] == "touch":
                self.files.setdefault(w[1], b"")
            elif w[0] == "cat":
                out = self.files.get(w[1], b"cat: no such file").decode()
            elif w[0] == "[":
                out = "yes\n" if w[2] in self.files else "no\n"
            else:
                raise AssertionError(f"unexpected command {cmd!r}")
        return out

    def put(self, remote, data):
        self.files[remote] = bytes(data)
        self.log.append(f"PUT {remote}")

    def handover(self):
        self.handed_over = True
        self.kind = "ownd"

    def start_otd(self):
        self.started_otd = True
        self.kind = "otd"


def vendor_scope(**kw):
    return FakeScope(files={"/dso/run.sh": VENDOR_RUN}, **kw)


def run(argv, scope, root):
    lines = []
    rc = install.main(argv + ["--root", str(root)], device_factory=lambda: scope, out=lines.append)
    return rc, "\n".join(lines)


def test_dry_run_never_creates_a_device(tmp_path):
    root = make_root(tmp_path)

    def boom():
        raise AssertionError("dry run must not open the device")
    lines = []
    assert install.main(["--dry-run", "--root", str(root)], device_factory=boom, out=lines.append) == 0
    text = "\n".join(lines)
    for name in ("/own/otd ", "/own/otdog", "/own/boot.sh", "/own/ui/bg.raw", "/own/ui/font.bin", "/own/ownd "):
        assert name in text
    assert "ownui" not in text and "splash" not in text
    assert "/dso/run.sh:" not in text                          # only with --install-boot
    assert "/own/disable is not touched" in text
    assert md5(b"OTD" * 20) in text


def md5(b):
    return hashlib.md5(b).hexdigest()


def test_dry_run_with_boot_and_disable(tmp_path):
    lines = []
    install.main(["--dry-run", "--install-boot", "--disable", "--root", str(make_root(tmp_path))], out=lines.append)
    text = "\n".join(lines)
    assert "/dso/run.sh" in text and "will be created" in text


def test_file_list_and_modes(tmp_path):
    items = install.collect(make_root(tmp_path))
    assert [i.remote for i in items] == ["/own/otd", "/own/otdog", "/own/boot.sh", "/own/ui/bg.raw", "/own/ui/font.bin"]
    assert {i.remote: i.mode for i in items} == {"/own/otd": "755", "/own/otdog": "755", "/own/boot.sh": "755",
                                                 "/own/ui/bg.raw": "644", "/own/ui/font.bin": "644"}
    assert [i.remote for i in install.collect_bridge(tmp_path)] == ["/own/ownd", "/own/otdog"]
    assert install.collect(tmp_path, with_boot=True)[-1].remote == "/dso/run.sh"


def test_collect_reports_missing_ui_assets(tmp_path):
    with pytest.raises(install.InstallError, match="ui_assets.py"):
        install.collect(make_root(tmp_path, with_ui=False))


def test_collect_reports_missing_binaries(tmp_path):
    root = make_root(tmp_path)
    (root / "target" / "otd" / "otd").unlink()
    with pytest.raises(install.InstallError, match="otd"):
        install.collect(root)
    (root / "target" / "ownd").unlink()
    with pytest.raises(install.InstallError, match="ownd"):
        install.collect_bridge(root)


PS_HANTEK = """  PID USER       VSZ STAT COMMAND
    1 root      1700 S    init
  101 root      2300 S    /bin/sh /own/boot.sh
  210 root      1200 S    wdg
  230 root      9900 S    dsod
  231 root     30000 S    ./dso.exe
  300 root      1000 R    ps
"""
PS_OTD = """  PID USER       VSZ STAT COMMAND
  101 root      2300 S    /bin/sh /own/boot.sh
  205 root       900 S    /own/otdog
  240 root     50000 S    /own/otd -t 14 -L -S
  300 root      1000 R    ps
"""
PS_OWND = """  PID USER       VSZ STAT COMMAND
  205 root       900 S    /own/otdog
  240 root      6000 S    /own/ownd
  300 root      1000 R    ps
"""


@pytest.mark.parametrize("ps,kind", [(PS_HANTEK, "hantek"), (PS_OTD, "otd"), (PS_OWND, "ownd"),
                                     (PS_OTD.replace("-t 14 -L -S", "-t 14 -L"), "otd"),
                                     (PS_HANTEK + "  240 root 6000 S /own/ownd\n", "hantek"),     # handover in progress
                                     ("  PID COMMAND\n 1 init\n", "unknown"),
                                     ("  205 root 900 S /own/otdog\n", "unknown")])             # otdog alone is not otd
def test_classify_ps(ps, kind):
    assert install.classify_ps(ps) == kind


def test_otd_with_boot_sh_is_not_reported_as_hantek():
    # guards against --check reporting "original program" while otd runs (no "ownd" in ps)
    assert install.classify_ps(PS_OTD) == "otd"


def test_install_on_otd_uploads_everything_verified(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    rc, text = run([], scope, root)
    assert rc == 0, text
    for it in install.collect(root):
        assert scope.files[it.remote] == it.data
    assert not [k for k in scope.files if k.endswith(".new")]           # nothing half-done left behind
    assert not scope.handed_over and not scope.started_otd
    assert "/own/ownd" not in scope.files and not [k for k in scope.files if "ownui" in k]
    assert "still the old binary" in text                               # otd was replaced while running: restart needed


def test_install_from_vendor_program_uploads_bridge_first_then_hands_over(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope(kind="hantek")
    rc, text = run([], scope, root)
    assert rc == 0, text
    puts = [l for l in scope.log if l.startswith("PUT")]
    assert puts[:2] == ["PUT /own/ownd.new", "PUT /own/otdog.new"]       # the only slow uploads
    assert scope.handed_over and scope.started_otd and scope.kind == "otd"
    handover_pos = scope.log.index("PUT /own/otdog.new")
    after = scope.log[handover_pos:]
    assert "PUT /own/otd.new" in after and "PUT /own/ui/bg.raw.new" in after
    assert "PUT /own/otd.new" not in scope.log[:handover_pos]            # 50 KB never through the slow shell
    assert scope.files["/own/otd"] == b"OTD" * 20
    assert scope.files["/own/otdog"] == b"DOG" * 5                       # not uploaded a second time
    assert puts.count("PUT /own/otdog.new") == 1


def test_install_from_ownd_bridge_starts_otd(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope(kind="ownd")
    rc, text = run([], scope, root)
    assert rc == 0, text
    assert not scope.handed_over and scope.started_otd


def test_unknown_system_is_refused(tmp_path):
    scope = vendor_scope(kind="unknown")
    rc, text = run([], scope, make_root(tmp_path))
    assert rc == 2 and "cannot tell" in text and not [l for l in scope.log if l.startswith("PUT")]


def test_second_run_skips_identical_files(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    run([], scope, root)
    scope.log.clear()
    rc, text = run([], scope, root)
    assert rc == 0
    assert not [l for l in scope.log if l.startswith("PUT")]
    assert "already current" in text and "still the old binary" not in text


def test_corrupt_upload_is_removed_and_reported(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    real_put = scope.put
    scope.put = lambda r, d: real_put(r, d[:-1] if r.endswith("font.bin.new") else d)
    rc, text = run([], scope, root)
    assert rc == 2 and "md5 mismatch" in text
    assert "/own/ui/font.bin" not in scope.files and "/own/ui/font.bin.new" not in scope.files


def test_md5_helper_parses_device_output():
    scope = FakeScope(files={"/a": b"x"})
    assert scope.md5("/a") == md5(b"x")
    assert scope.md5("/nope") is None


def test_disable_file_only_on_request_and_never_removed(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    run([], scope, root)
    assert "/own/disable" not in scope.files                            # not created automatically
    rc, text = run(["--disable"], scope, root)
    assert rc == 0 and "/own/disable" in scope.files
    assert not any("rm" in l and "disable" in l for l in scope.log)


def test_existing_disable_file_is_kept(tmp_path):
    scope = vendor_scope()
    scope.files["/own/disable"] = b""
    run([], scope, make_root(tmp_path))
    assert "/own/disable" in scope.files


def test_plain_install_does_not_touch_run_sh(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    run([], scope, root)
    assert scope.files["/dso/run.sh"] == VENDOR_RUN
    assert "/dso/run.sh.orig" not in scope.files


def test_install_boot_saves_vendor_script_then_replaces(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    rc, text = run(["--install-boot"], scope, root)
    assert rc == 0, text
    assert scope.files["/dso/run.sh.orig"] == VENDOR_RUN
    assert b"/own/boot.sh" in scope.files["/dso/run.sh"]
    # run.sh is the very last file written, after boot.sh
    puts = [l for l in scope.log if l.startswith("PUT")]
    assert puts[-1] == "PUT /dso/run.sh.new"
    assert puts.index("PUT /own/boot.sh.new") < len(puts) - 1


def test_install_boot_refuses_unknown_run_sh(tmp_path):
    root = make_root(tmp_path)
    scope = FakeScope(files={"/dso/run.sh": b"#!/bin/sh\necho something else\n"})
    rc, text = run(["--install-boot"], scope, root)
    assert rc == 2 and "not the vendor script" in text
    assert scope.files["/dso/run.sh"].startswith(b"#!/bin/sh\necho something")
    assert "/dso/run.sh.orig" not in scope.files


def test_install_boot_never_overwrites_existing_fallback(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    scope.files["/dso/run.sh.orig"] = b"keep me"
    rc, _ = run(["--install-boot"], scope, root)
    assert rc == 0
    assert scope.files["/dso/run.sh.orig"] == b"keep me"


def test_check_is_read_only_and_reports_differences(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    rc, text = run(["--check"], scope, root)
    assert rc == 1 and "missing" in text and "running   otd" in text
    assert not [l for l in scope.log if l.startswith("PUT") or "mv " in l or "touch" in l or "rm " in l]
    run(["--disable"], scope, root)
    scope.log.clear()
    scope.files["/dso/run.sh.orig"] = VENDOR_RUN
    rc, text = run(["--check"], scope, root)
    assert rc == 0, text
    assert "present: next boot starts the vendor program only" in text
    assert not [l for l in scope.log if l.startswith("PUT")]


def test_check_without_bridge_files_still_works(tmp_path):
    root = make_root(tmp_path)
    (root / "target" / "ownd").unlink()                                  # --check never needs the bridge
    rc, _ = run(["--check"], vendor_scope(), root)
    assert rc == 1


def test_check_flags_missing_fallback_when_chain_installed(tmp_path):
    root = make_root(tmp_path)
    scope = FakeScope(files={"/dso/run.sh": b"... /own/boot.sh ..."})
    rc, text = run(["--check"], scope, root)
    assert rc == 1 and "run.sh.orig missing" in text


def test_old_splash_frames_and_ownui_are_not_uploaded(tmp_path):
    items = install.collect(make_root(tmp_path))
    assert not [i for i in items if "splash" in i.remote or "ownui" in i.remote]
    assert {i.remote for i in items if i.remote.startswith("/own/ui/")} == {"/own/ui/bg.raw", "/own/ui/font.bin"}


def test_real_boot_script_matches_the_architecture():
    text = (ROOT / "target" / "boot" / "boot.sh").read_text()
    assert "/own/otd" in text and "otdog" in text and "/own/disable" in text and "/dso/run.sh.orig" in text
    assert "ownd" not in text.replace("pidof dsod", "")


def test_sync_handshake_recovers_from_a_stale_reply(monkeypatch):
    """Probing without the kick frame can leave one reply behind; _sync() must send marked commands until the answer is the marker."""
    import types
    import install
    import ownd_client

    replies = ["stale output of an earlier command\n"]               # the first answer belongs to an earlier request
    sent = []

    def fake_shell(dso, cmd, timeout=3000):
        sent.append(cmd)
        marker = cmd.split("echo ", 1)[1].strip()
        if replies:
            return replies.pop(0)
        return marker + "\n"

    monkeypatch.setattr(ownd_client, "shell", fake_shell)
    dev = install.RealDevice.__new__(install.RealDevice)
    dev.dso = types.SimpleNamespace(_flush=lambda: None)
    dev._sync()
    assert len(sent) == 2 and sent[0] != sent[1]                      # a second, different marker was needed


def test_sync_handshake_gives_up(monkeypatch):
    import types
    import install
    import ownd_client

    monkeypatch.setattr(ownd_client, "shell", lambda dso, cmd, timeout=3000: "never the marker\n")
    dev = install.RealDevice.__new__(install.RealDevice)
    dev.dso = types.SimpleNamespace(_flush=lambda: None)
    with pytest.raises(install.InstallError):
        dev._sync(tries=2)



# early fill, boot logo, uninstall
RCS = (ROOT / "firmware" / "device" / "rootfs" / "etc" / "init.d" / "rcS").read_bytes() if (ROOT / "firmware" / "device" / "rootfs" / "etc" / "init.d" / "rcS").exists() else \
    b"ifconfig lo 127.0.0.1 up\nmount -a\nmdev -s\necho /sbin/mdev > /proc/sys/kernel/hotplug\n/dso/run.sh &\n"
MTD = b'dev:    size   erasesize  name\nmtd0: 00100000 00020000 "Bootloader"\nmtd1: 00200000 00020000 "LOGO"\nmtd2: 00400000 00020000 "Kernel"\n'


def early_scope(rcs=RCS, **kw):
    sc = FakeScope(files={"/etc/init.d/rcS": rcs, "/dso/run.sh": VENDOR_RUN, "/proc/mtd": MTD}, **kw)
    return sc


def test_install_early_adds_one_line_and_keeps_the_vendor_rcs(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "VENDOR_RCS_MD5", hashlib.md5(RCS).hexdigest())
    sc = early_scope()
    item = install.Item(make_root(tmp_path) / "target" / "otdog", "/own/bootfill", "755")
    lines = []
    install.install_early(sc, item, lines.append)
    assert install.RCS_HOOK.encode() in sc.files["/etc/init.d/rcS"]
    assert sc.files["/own/rcS.orig"] == RCS                              # the original script, byte for byte
    assert sc.files["/etc/init.d/rcS"].replace((install.RCS_HOOK + "\n").encode(), b"") == RCS
    sc.log.clear()
    install.install_early(sc, item, lines.append)                        # idempotent: nothing written twice
    assert not any("rcS.new" in l for l in sc.log) and sc.files["/own/rcS.orig"] == RCS


def test_install_early_refuses_an_unknown_rcs(tmp_path):
    sc = early_scope(rcs=b"mdev -s\nsomething else\n")
    item = install.Item(make_root(tmp_path) / "target" / "otdog", "/own/bootfill", "755")
    with pytest.raises(install.InstallError, match="not the vendor script"):
        install.install_early(sc, item, lambda m: None)
    assert "/own/rcS.orig" not in sc.files and install.RCS_HOOK.encode() not in sc.files["/etc/init.d/rcS"]


def test_install_logo_writes_reads_back_and_is_idempotent():
    sc = early_scope()
    data = bytes(range(256)) * 3000
    lines = []
    install.install_logo(sc, data, lines.append)
    assert sc.logo == data and sc.files[install.LOGO_MD5_FILE].decode().strip() == hashlib.md5(data).hexdigest()
    sc.log.clear()
    install.install_logo(sc, data, lines.append)
    assert not any("nandwrite" in l for l in sc.log)                     # already there: not written again


def test_install_logo_refuses_a_wrong_size_or_partition():
    sc = early_scope()
    with pytest.raises(install.InstallError, match="768000"):
        install.install_logo(sc, b"\x00" * 100, lambda m: None)
    sc.files["/proc/mtd"] = MTD.replace(b'"LOGO"', b'"Other"')
    with pytest.raises(install.InstallError, match="LOGO partition"):
        install.install_logo(sc, bytes(768000), lambda m: None)
    assert sc.logo == b""


def test_uninstall_restores_everything_and_erases_only_our_logo(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "VENDOR_RCS_MD5", hashlib.md5(RCS).hexdigest())
    sc = early_scope()
    root = make_root(tmp_path)
    install.install_early(sc, install.Item(root / "target" / "otdog", "/own/bootfill", "755"), lambda m: None)
    install.install_logo(sc, bytes(range(256)) * 3000, lambda m: None)
    sc.files["/dso/run.sh"] = b"#!/bin/sh\n/own/boot.sh\n"
    sc.files["/dso/run.sh.orig"] = VENDOR_RUN
    sc.files["/own/novendor"] = b"7,7\n"
    lines = []
    done = install.uninstall(sc, lines.append)
    assert sc.files["/etc/init.d/rcS"] == RCS and sc.files["/dso/run.sh"] == VENDOR_RUN
    assert "/own/novendor" not in sc.files and "/own/bootfill" not in sc.files and sc.logo == b"" and install.LOGO_MD5_FILE not in sc.files
    assert {"run.sh", "rcS", "novendor", "logo"} <= set(done)
    assert "/own/rcS.orig" in sc.files                                   # the backups stay without --purge


def test_uninstall_leaves_a_foreign_logo_and_reports_a_modified_kernel(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "VENDOR_RCS_MD5", hashlib.md5(RCS).hexdigest())
    sc = early_scope()
    install.install_logo(sc, bytes(range(256)) * 3000, lambda m: None)
    sc.logo = b"someone else's picture".ljust(768000, b"\x00")          # replaced after our install
    sc.kernel_md5 = "0" * 32
    lines = []
    done = install.uninstall(sc, lines.append)
    assert "logo" not in done and sc.logo.startswith(b"someone else")
    assert any("kernel partition is not the vendor kernel" in l for l in lines)


def test_uninstall_refuses_when_the_fallback_is_missing():
    sc = early_scope()
    sc.files["/dso/run.sh"] = b"#!/bin/sh\n/own/boot.sh\n"             # run.sh calls boot.sh, but run.sh.orig is gone
    with pytest.raises(install.InstallError, match="run.sh.orig"):
        install.uninstall(sc, lambda m: None)


def test_uninstall_purge_removes_our_files(tmp_path, monkeypatch):
    sc = early_scope()
    sc.files.update({"/own/otd": b"x", "/own/otdog": b"y", "/own/boot.sh": b"z", "/own/ui/bg.raw": b"b", "/own/count": b"0"})
    install.uninstall(sc, lambda m: None, purge=True)
    assert not any(k.startswith("/own/") for k in sc.files)


def test_uninstall_cli_dry_run_touches_nothing(tmp_path):
    root = make_root(tmp_path)
    rc, text = run(["--uninstall", "--dry-run", "--purge"], FakeScope(), root)
    assert rc == 0 and "restore /dso/run.sh" in text and "--purge" in text


# custom background (--background)

def test_background_raw_is_uploaded_verified_and_the_normal_install_still_runs(tmp_path):
    root = make_root(tmp_path)
    raw = tmp_path / "mine.raw"
    raw.write_bytes(bytes(range(256)) * 3000)                     # 768000 B
    scope = vendor_scope()
    rc, text = run(["--background", str(raw)], scope, root)
    assert rc == 0, text
    assert scope.files["/own/ui/bg/mine.raw"] == raw.read_bytes()
    assert not [k for k in scope.files if k.endswith(".new")]
    for it in install.collect(root):                              # the standard files went up as before
        assert scope.files[it.remote] == it.data
    assert any("mkdir -p /own/ui/bg" in c for c in scope.log)


def test_background_wrong_size_or_name_is_refused_before_anything_is_touched(tmp_path):
    root = make_root(tmp_path)
    short = tmp_path / "short.raw"
    short.write_bytes(b"\x00" * 1000)
    scope = vendor_scope()
    rc, text = run(["--background", str(short)], scope, root)
    assert rc == 2 and "768000" in text and "/own/otd" not in scope.files
    ok = tmp_path / "x.raw"
    ok.write_bytes(b"\x00" * 768000)
    for bad in ("a b", "x;rm", "../../etc", "n" * 24, ""):
        scope = vendor_scope()
        rc, text = run(["--background", str(ok), "--background-name", bad], scope, root)
        assert rc == 2 and "background name" in text and "/own/otd" not in scope.files, bad


def test_background_corrupt_upload_is_removed(tmp_path):
    root = make_root(tmp_path)
    raw = tmp_path / "mine.raw"
    raw.write_bytes(b"\x07" * 768000)

    class Bad(FakeScope):
        def put(self, remote, data):
            super().put(remote, data[:-1] + b"\x00" if remote.endswith("mine.raw.new") else data)
    scope = Bad(files={"/dso/run.sh": VENDOR_RUN})
    rc, text = run(["--background", str(raw)], scope, root)
    assert rc == 2 and "md5 mismatch" in text
    assert "/own/ui/bg/mine.raw" not in scope.files and "/own/ui/bg/mine.raw.new" not in scope.files


def test_background_is_refused_through_the_slow_vendor_shell(tmp_path):
    root = make_root(tmp_path)
    scope = vendor_scope()
    scope.kind = "ownd"
    item = install.background_item(_raw(tmp_path), None, root)
    scope.kind = "unknown"
    with pytest.raises(install.InstallError, match="fast link"):
        install.install_background(scope, item)


def _raw(tmp_path):
    p = tmp_path / "pic.raw"
    p.write_bytes(b"\x01" * 768000)
    return p


def test_background_dry_run_lists_it_and_check_compares_it(tmp_path):
    root = make_root(tmp_path)
    raw = _raw(tmp_path)
    lines = []
    assert install.main(["--dry-run", "--background", str(raw), "--root", str(root)], out=lines.append) == 0
    assert "/own/ui/bg/pic.raw" in "\n".join(lines)
    scope = vendor_scope()
    rc, text = run(["--check", "--background", str(raw)], scope, root)
    assert "/own/ui/bg/pic.raw" in text and "missing" in text and rc == 1
    assert "/own/ui/bg/pic.raw" not in scope.files                # --check never writes


def test_background_picture_is_converted_with_the_chrome_of_the_package(tmp_path):
    PIL = pytest.importorskip("PIL.Image")
    root = make_root(tmp_path)
    (root / "ui_build" / "bg.raw").write_bytes(b"\x00\x00" * (800 * 480))     # plain chrome
    png = tmp_path / "sky.png"
    PIL.new("RGB", (64, 48), (200, 100, 50)).save(png)
    item = install.background_item(png, None, root)
    assert item.remote == "/own/ui/bg/sky.raw" and len(item.data) == 768000

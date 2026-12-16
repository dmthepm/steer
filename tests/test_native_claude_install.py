"""Claude's native install: the executable is <versions root>/<version>, so hc names the foreground by version.

A single-user install (every Mac) reads no installer layout, so any native layout reaches the agent. A multi-user
Linux install keeps the versioned-folder rule."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import desk_d
import hc_transport
import steer_setup


VERSION = "9.8.765"
requires_proc = unittest.skipUnless(
    desk_d._proc_uid_and_start(os.getpid()) is not None,
    "the real local verifier reads process identity from Linux /proc or macOS libproc",
)
requires_procfs_exe = unittest.skipUnless(
    hc_transport.PROC_BACKEND == "procfs" and desk_d._proc_uid_and_start(os.getpid()) is not None,
    "the multi-user executable check reads Linux /proc only",
)
FIXTURE = json.loads((Path(__file__).parent / "fixtures/hc_get_local_agent.json").read_text())


def running_exe(pid):
    """The kernel's path for PID's executable (/proc/<pid>/exe), or ""."""
    found, _ = hc_transport._proc_exe(pid)
    return os.path.realpath(found[0]) if found else ""


@requires_proc
class SingleUserNativeLayoutTests(unittest.TestCase):
    """Claude 2.1.347's layout: ~/.local/bin/claude -> versions/2.1.347 -> bundles/<build>/claude, named "2.1.347"."""

    NEW = "2.1.347"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(os.path.realpath(tmp.name))
        share = self.home / ".local/share/claude"
        self.build = share / "bundles/b0a1c2/claude"
        self.build.parent.mkdir(parents=True)
        compiler = shutil.which("cc")
        if compiler:  # a real image, so the multi-user check below sees the bundled build itself
            subprocess.run([compiler, "-x", "c", "-o", str(self.build), "-"], check=True, capture_output=True,
                           text=True, input="#include <unistd.h>\nint main(void) { for (;;) pause(); }\n")
        else:  # the single-user route never reads the image: any long-lived process stands in for it
            self.build.write_text("#!/bin/sh\nwhile :; do sleep 1; done\n")
        self.build.chmod(0o755)
        (share / "versions").mkdir()
        (share / "versions" / self.NEW).symlink_to(self.build)
        (self.home / ".local/bin").mkdir()
        (self.home / ".local/bin/claude").symlink_to(share / "versions" / self.NEW)
        self.compiled = bool(compiler)
        self.proc = subprocess.Popen([str(self.home / ".local/bin/claude")])
        self.addCleanup(lambda: (self.proc.kill(), self.proc.wait(timeout=5)))
        self.term = copy.deepcopy(FIXTURE)
        self.term["foreground"].update(name=self.NEW, pid=self.proc.pid, argv=["claude"])

    def fake_hc(self, sends, term=None):
        def run(argv, **kwargs):
            if argv[1] == "get":
                return SimpleNamespace(returncode=0, stdout=json.dumps(term or self.term), stderr="")
            sends.append(json.loads(kwargs["input"]))
            return SimpleNamespace(returncode=0, stdout='{"jsonrpc": "2.0", "id": 1, "result": {}}\n', stderr="")
        return run

    def test_delivery_and_probe_reach_the_bundled_build(self):
        transport = desk_d.HCTransport(single_user=True, verify_local_proc=True)
        sends = []
        with mock.patch.object(hc_transport.subprocess, "run", self.fake_hc(sends)):
            probe = transport.probe(desk_d.LOCAL_OWNER, "ops-orchestrator")
            self.assertEqual((probe.reachable, probe.ready, probe.identity.pid), (True, True, self.proc.pid))
            self.assertEqual(transport.deliver(desk_d.LOCAL_OWNER, "ops-orchestrator", "Ship it"),
                             ("delivered", "t1"))
            # A bare shell in the same terminal is still refused.
            shell = copy.deepcopy(self.term)
            shell["foreground"]["name"] = "zsh"
            with mock.patch.object(hc_transport.subprocess, "run", self.fake_hc(sends, shell)):
                self.assertEqual(transport.deliver(desk_d.LOCAL_OWNER, "ops-orchestrator", "Ship it")[0], "error")
        self.assertEqual([s["params"]["text"] for s in sends], ["Ship it"])

    def test_doctor_passes_the_bundled_build_on_a_single_user_install(self):
        cfg = {"local_owner": desk_d.LOCAL_OWNER, "runtime": {"single_user": True, "local_apps": ["claude"]},
               "workspaces": [{"id": desk_d.LOCAL_OWNER, "orchestrator": "ops-orchestrator"}]}
        for system in ("Darwin", "Linux"):
            with self.subTest(system=system):
                env = SimpleNamespace(system=system, paths=SimpleNamespace(home=self.home))
                with mock.patch.object(hc_transport.subprocess, "run", self.fake_hc([])):
                    row, = steer_setup.check_routes(env, cfg)
                self.assertEqual(row["status"], "pass", row)

    @requires_procfs_exe
    def test_multi_user_linux_keeps_its_executable_rule(self):
        if not self.compiled:
            self.skipTest("the bundled build fixture needs a compiled image")
        transport = desk_d.HCTransport(single_user=False, verify_local_proc=True,
                                       local_exe_prefixes={"claude": (self.home / ".local/share/claude/versions",)},
                                       versioned_exe_roots={"claude": (self.home / ".local/share/claude/versions",)})
        for _ in range(100):
            if running_exe(self.proc.pid) == str(self.build):
                break
            time.sleep(0.01)
        binding, reason = transport._verify_local_term("ops-orchestrator", self.term, oldest_age_sec=0)
        self.assertIsNone(binding)
        self.assertEqual(reason[1], f"foreground pid {self.proc.pid} executable failed verification for claude: "
                                    f"{desk_d.EXE_OUTSIDE_ROOTS} (argv[0] claude)")


@requires_procfs_exe
class NativeClaudeInstallTests(unittest.TestCase):
    """The multi-user Linux executable check (runtime.single_user false)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.versions = self.root / "share/claude/versions"
        self.versions.mkdir(parents=True)
        self.versions.chmod(0o755)
        (self.root / "bin").mkdir()
        compiler = shutil.which("cc")
        if not compiler:
            self.skipTest("real verifier executable fixture requires a C compiler")
        self.image = self.root / "image"
        subprocess.run([compiler, "-x", "c", "-o", str(self.image), "-"],
                       input="#include <unistd.h>\nint main(void) { for (;;) pause(); }\n",
                       text=True, check=True, capture_output=True)
        self.image.chmod(0o755)
        self.term = json.loads((Path(__file__).parent / "fixtures/hc_get_local_agent.json").read_text())
        self.term["foreground"]["name"] = VERSION

    def transport(self, *, verify=True, roots=None, versioned=None):
        return desk_d.HCTransport(
            single_user=False, verify_local_proc=verify, local_apps=["claude", "codex"],
            local_exe_prefixes={"claude": roots or (self.versions,), "codex": roots or (self.versions,)},
            versioned_exe_roots={"claude": versioned or (self.versions,)},
        )

    def install(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.image, path)
        path.chmod(0o755)
        return path

    def launch(self, exe, via_link=True):
        """Start the build the way the native installer does: through ~/.local/bin/claude -> versions/<v>."""
        target = exe
        if via_link:
            target = self.root / "bin/claude"
            if target.is_symlink():
                target.unlink()
            target.symlink_to(exe)
        proc = subprocess.Popen([str(target)])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        for _ in range(100):  # until the kernel shows the new image
            if running_exe(proc.pid) == os.path.realpath(exe):
                break
            time.sleep(0.01)
        self.term["foreground"]["pid"] = proc.pid
        return proc

    def verify(self, transport=None, term=None):
        return (transport or self.transport())._verify_local_term(
            "ops-orchestrator", self.term if term is None else term, oldest_age_sec=0)

    def test_native_install_through_its_symlink_is_accepted(self):
        exe = self.install(self.versions / VERSION)
        self.launch(exe)
        binding, reason = self.verify()
        self.assertIsNotNone(binding, reason)
        self.assertEqual(binding[3], str(exe))
        self.assertEqual(binding[5], "claude")

    def test_same_version_name_outside_the_root_is_refused(self):
        self.launch(self.install(self.root / "elsewhere" / VERSION))
        binding, reason = self.verify()
        self.assertIsNone(binding)
        self.assertIn("must sit directly in claude's versioned install folder", reason[1])
        self.assertNotIn(desk_d.EXE_OUTSIDE_ROOTS, reason[1])
        # A subfolder of the root is not the root, even though the root is an allowed folder.
        self.launch(self.install(self.versions / "nested" / VERSION))
        self.assertIsNone(self.verify()[0])

    def test_group_or_world_writable_root_is_refused(self):
        exe = self.install(self.versions / VERSION)
        self.launch(exe)
        self.addCleanup(self.versions.chmod, 0o755)
        for mode in (0o775, 0o757):
            with self.subTest(mode=oct(mode)):
                self.versions.chmod(mode)
                binding, reason = self.verify()
                self.assertIsNone(binding)
                self.assertIn("group- or world-writable", reason[1])

    def test_symlink_escaping_the_root_is_refused(self):
        outside = self.install(self.root / "outside" / VERSION)
        (self.versions / VERSION).symlink_to(outside)
        self.launch(self.versions / VERSION)
        binding, reason = self.verify()
        self.assertIsNone(binding)
        self.assertIn("versioned install folder", reason[1])

    def test_version_root_must_also_be_an_allowed_folder(self):
        self.launch(self.install(self.versions / VERSION))
        binding, reason = self.verify(self.transport(roots=(self.root / "share/mise",)))
        self.assertIsNone(binding)

    def test_name_alone_is_never_proof(self):
        self.launch(self.install(self.versions / VERSION))
        # Process check off: the version name is refused even with a real native build in the foreground.
        binding, reason = self.verify(self.transport(verify=False))
        self.assertIsNone(binding)
        self.assertIn("needs the process check", reason[1])
        self.assertIn("argv[0] claude", reason[1])  # logged as a hint only
        # A version name that is not its executable's name (another build, or a plain `claude`) is refused.
        term = copy.deepcopy(self.term)
        term["foreground"]["name"] = "9.8.766"
        self.assertIsNone(self.verify(term=term)[0])
        self.launch(self.install(self.versions.parent / "mise" / "claude"), via_link=False)
        binding, reason = self.verify(self.transport(roots=(self.versions.parent,)))
        self.assertIsNone(binding)
        self.assertIn("is not its executable's name", reason[1])
        # A process that is not a native build cannot borrow the name, nor can argv[0] stand in for it.
        self.term["foreground"]["pid"] = os.getpid()
        self.assertIsNone(self.verify()[0])
        # Only Claude has a versioned folder: a codex terminal with a version name is refused before any check.
        self.term["status"]["app"] = "codex"
        binding, reason = self.verify()
        self.assertIsNone(binding)
        self.assertEqual(reason[1], "unverified foreground=unknown for app=codex")

    def test_versions_root_holds_only_direct_version_named_builds(self):
        self.term["foreground"]["name"] = "claude"
        broader = self.transport(roots=(self.versions, self.versions.parent))
        for exe in (self.versions / "claude", self.versions / VERSION / "bin/claude", self.versions / "sub/claude"):
            with self.subTest(exe=str(exe.relative_to(self.root))):
                self.launch(self.install(exe), via_link=False)
                for transport in (self.transport(), broader):
                    binding, reason = self.verify(transport)
                    self.assertIsNone(binding)
                    self.assertIn("accepts only version-named builds directly inside it", reason[1])
        # Control: an ordinary claude in an allowed folder outside the versions root still passes.
        mise = self.install(self.root / "share/mise/installs/claude/2.0.0/bin/claude")
        self.launch(mise, via_link=False)
        binding, reason = self.verify(self.transport(roots=(self.root / "share/mise/installs/claude", self.versions)))
        self.assertIsNotNone(binding, reason)

    def test_group_or_world_writable_native_executable_is_refused(self):
        exe = self.install(self.versions / VERSION)
        self.launch(exe)
        self.addCleanup(exe.chmod, 0o755)
        expected = {0o775: "version-named executable is group- or world-writable",
                    0o757: "executable is world-writable"}
        for mode, why in expected.items():
            with self.subTest(mode=oct(mode)):
                exe.chmod(mode)
                binding, reason = self.verify()
                self.assertIsNone(binding)
                self.assertIn(why, reason[1])
        exe.chmod(0o755)  # control: the same build with a clean mode passes inside the 0755 root
        binding, reason = self.verify()
        self.assertIsNotNone(binding, reason)

    def test_looping_native_root_is_unusable_and_never_raises(self):
        # Python 3.11/3.12 raise RuntimeError (3.13+ OSError) when resolving a symlink loop.
        loop = self.root / "share/claude/loop"
        loop.symlink_to(loop)
        mise_root = self.root / "share/mise/installs/claude"
        mise = self.install(mise_root / "2.0.0/bin/claude")
        self.launch(mise, via_link=False)
        self.term["foreground"]["name"] = "claude"
        for roots in ((mise_root, loop), (loop, mise_root)):
            with self.subTest(order=[r.name for r in roots]):
                binding, reason = self.verify(self.transport(roots=roots, versioned=(loop,)))
                self.assertIsNotNone(binding, reason)  # a working mise install does not depend on the native root
                self.assertEqual(binding[3], str(mise))
        # A native build outside any usable root is refused, never authorized through the looping root.
        native = self.install(self.root / "share/claude/real" / VERSION)
        self.launch(native)
        self.term["foreground"]["name"] = VERSION
        for roots in ((loop,), (loop, self.root / "share/claude")):
            with self.subTest(roots=[r.name for r in roots]):
                binding, reason = self.verify(self.transport(roots=roots, versioned=(loop,)))
                self.assertIsNone(binding)
                self.assertEqual(reason[0], "error")

    def test_claude_and_claude_code_names_are_unaffected(self):
        mise = self.root / "share/mise/installs/claude/2.0.0/bin"
        exe = self.install(mise / "claude")
        self.launch(exe, via_link=False)
        transport = self.transport(roots=(self.root / "share/mise/installs/claude", self.versions))
        for name in ("claude", "claude-code"):
            with self.subTest(name=name):
                self.term["foreground"]["name"] = name
                binding, reason = self.verify(transport)
                self.assertIsNotNone(binding, reason)
                self.assertEqual(binding[3], str(exe))
        # The exact-name rule still holds without the process check, as before.
        self.term["foreground"]["name"] = "claude"
        self.assertIsNotNone(self.verify(self.transport(verify=False))[0])

    def test_default_roots_include_the_native_folder(self):
        native = Path.home() / ".local/share/claude/versions"
        self.assertIn(native, desk_d.DEFAULT_LOCAL_AGENT_EXE_PREFIXES["claude"])
        self.assertEqual(desk_d.VERSIONED_LOCAL_AGENT_EXE_ROOTS, {"claude": (native,)})


if __name__ == "__main__":
    unittest.main()

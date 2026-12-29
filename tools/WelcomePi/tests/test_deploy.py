from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from zipfile import ZipFile, ZipInfo

from deploy import release, update


BASE = {"welcomepi/__init__.py": b"", "welcomepi/__main__.py": b"# original\n",
        "pi0/check.py": b"# check\n", "requirements.txt": b"nfcpy==1.0.4\n"}
PUBLISHER = Path(__file__).resolve().parents[1] / "deploy/publish.py"


def write_tree(root, entries):
    for name, data in entries.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def installation_root(test):
    if sys.platform == "win32":
        # Windows kiosk developers can exercise POSIX directory links without administrator privileges.
        from pyfakefs.fake_filesystem import OSType
        from pyfakefs.fake_filesystem_unittest import Patcher
        patcher = Patcher()
        patcher.setUp()
        test.addCleanup(patcher.tearDown)
        patcher.fs.os = OSType.LINUX
        # Windows shutil probes NTFS reparse attributes even on the simulated Linux filesystem.
        test.enterContext(patch.object(update.shutil, "rmtree", patcher.fs.remove_object))
        root = Path("/kiosk-tests")
    else:
        temp = TemporaryDirectory()
        test.addCleanup(temp.cleanup)
        root = Path(temp.name)
    return root


class Publication(unittest.TestCase):
    """Use real Git pushes against a disposable local origin, including the first orphan commit."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.work = root / "work"
        self.origin = root / "origin.git"
        self.work.mkdir()
        self.git("init", "--bare", str(self.origin))
        self.git("init", "-b", "master")
        self.git("config", "user.name", "Kiosk Test")
        self.git("config", "user.email", "kiosk@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.git("remote", "add", "origin", self.origin.as_uri())
        self.tool = self.work / "tools/WelcomePi"
        write_tree(self.tool, BASE)
        self.commit()

    def git(self, *args):
        result = subprocess.run(["git", *args], cwd=self.work, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result.stdout

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        self.git("push", "origin", "HEAD:refs/heads/master")
        return self.git("rev-parse", "HEAD").decode().strip()

    def publisher(self, *args):
        result = subprocess.run([sys.executable, "-B", str(PUBLISHER), *args], cwd=self.work,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def inspect(self):
        return dict(line.split("=", 1) for line in self.publisher("check").splitlines())

    def remote(self, *args):
        return self.git("--git-dir", str(self.origin), *args)

    def test_svg_only_publication_reaches_an_enrolled_pi(self):
        original = self.inspect()["sha256"]
        self.publisher("publish", original)
        added = {"welcomepi/North Wing.svg": b"<svg id='north'/>",
                 "welcomepi/shop_tiles/Laser.svg": b"<svg id='laser'/>",
                 "welcomepi/upper.SVG": b"<svg id='upper'/>"}
        write_tree(self.tool, added)
        revision = self.commit()
        changed = self.inspect()
        self.assertEqual(changed["changed"], "true")
        self.assertNotEqual(changed["sha256"], original)
        self.publisher("publish", changed["sha256"])
        ref = "welcomepi-deploy"
        manifest = self.remote("show", ref + ":manifest.json")
        archive = self.remote("show", ref + ":welcomepi.zip")
        self.assertEqual(release.read_manifest(manifest)["source"], revision)
        channel = Mock(spec=update.Channel)
        channel.head.return_value = (self.remote("rev-parse", ref).decode().strip(), '"new"')
        channel.file.side_effect = [manifest, archive]
        root = installation_root(self)
        write_tree(root, {**BASE, ".venv/bin/python": b"interpreter"})
        ram = root / "run"
        ram.mkdir()
        host = Mock(spec=update.Host)
        host.active.return_value = True
        pi = update.Installation(root, ram, host, channel)
        pi.enroll()
        pi.poll()
        host.restart.assert_called_once_with()
        for name, data in added.items():
            self.assertEqual((pi.current / name).read_bytes(), data)

    def test_subdirectory_filter_and_atomic_reproducible_publication(self):
        original = self.inspect()
        self.assertEqual(original["changed"], "true")
        self.publisher("publish", original["sha256"])
        channel = "welcomepi-deploy"
        initial = self.remote("rev-parse", channel)
        self.assertEqual(self.remote("ls-tree", "--name-only", channel).splitlines(),
                         [b"manifest.json", b"welcomepi.zip"])
        self.assertEqual(self.remote("rev-list", "--count", channel).strip(), b"1")
        manifest = release.read_manifest(self.remote("show", channel + ":manifest.json"))
        self.assertEqual(manifest["source"], original["source"])
        self.assertEqual(release.unpack(self.remote("show", channel + ":welcomepi.zip"), manifest["sha256"]), BASE)
        for folder, name in ((self.work, "rails.rb"), (self.tool, "setup-pi0.MD"), (self.tool, "tests/test.py")):
            write_tree(folder, {name: b"# change outside the runtime"})
            self.commit()
            self.assertEqual(self.inspect()["changed"], "false")
        self.publisher("publish", original["sha256"])
        self.assertEqual(self.remote("rev-parse", channel), initial)

        write_tree(self.tool, {"welcomepi/shop_indicators_strip_named.svg": b"<svg/>"})
        intermediate = self.commit()
        outdated = self.inspect()
        write_tree(self.tool, {"requirements.txt": b"new requirement"})
        latest = self.commit()
        self.git("checkout", "--detach", intermediate)
        self.publisher("publish", outdated["sha256"])
        self.assertEqual(self.remote("rev-parse", channel), initial)
        self.git("checkout", "--detach", latest)
        tested = self.inspect()["sha256"]
        write_tree(self.work, {"unrelated.rb": b"# a later unrelated master push"})
        self.commit()
        self.git("checkout", "--detach", latest)
        self.publisher("publish", tested)
        self.assertEqual(self.remote("rev-parse", channel + "^"), initial)
        self.assertEqual(release.read_manifest(self.remote("show", channel + ":manifest.json"))["source"], latest)


class ReleaseFormat(unittest.TestCase):
    def test_deterministic_archive_and_deletion(self):
        archive = release.pack(BASE)
        self.assertEqual(archive, release.pack(dict(reversed(list(BASE.items())))))
        self.assertNotEqual(archive, release.pack({**BASE, "welcomepi/extra.py": b""}))
        with self.assertRaises(ValueError):
            release.unpack(archive, "a" * 64)

    def test_only_bounded_regular_runtime_files_are_accepted(self):
        for name in ("README.md", ".venv/config", "welcomepi/../config", "welcomepi/.env",
                     "welcomepi/../North Wing.svg", "welcomepi/sub dir/art.svg", "welcomepi/foo\\bar.svg"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                release.pack({**BASE, name: b"x"})
        stream = io.BytesIO(release.pack(BASE))
        with ZipFile(stream, "a") as archive:
            entry = ZipInfo("welcomepi/link")
            entry.external_attr = 0o120777 << 16
            archive.writestr(entry, "some-file")
        with self.assertRaises(ValueError):
            release.unpack(stream.getvalue(), release.digest(stream.getvalue()))

    def test_anonymous_conditional_get_and_immutable_file_urls(self):
        http = update.Channel()
        def unchanged(request, timeout):
            self.assertEqual(request.get_header("If-none-match"), '"head"')
            self.assertIsNone(request.get_header("Authorization"))
            raise HTTPError(request.full_url, 304, "unchanged", {}, None)
        with patch.object(update, "urlopen", side_effect=unchanged):
            self.assertEqual(http.head('"head"'), (None, '"head"'))
        revision = "a" * 40
        with patch.object(http, "get", return_value=(b"contents", None)) as get:
            self.assertEqual(http.file(revision, release.ARCHIVE, 4096), b"contents")
            self.assertIn("/" + revision + "/welcomepi.zip", get.call_args.args[0])


class Feed:
    def __init__(self):
        self.reads = []
        self.tags = []
        self.put(BASE)

    def put(self, files):
        self.archive = release.pack(files)
        self.checksum = release.digest(self.archive)
        self.revision = self.checksum[:40]
        self.etag = '"' + self.revision + '"'
        self.manifest = json.dumps({"format": 1, "source": "0" * 40, "sha256": self.checksum}).encode()

    def head(self, tag):
        self.tags.append(tag)
        return (None if tag == self.etag else self.revision), self.etag

    def file(self, revision, name, limit):
        if revision != self.revision:
            raise AssertionError("Archive and manifest must use the observed commit")
        self.reads.append(name)
        return self.manifest if name == release.MANIFEST else self.archive


class StartupCheck(unittest.TestCase):
    def test_only_enrollment_orders_boot_check_kiosk_and_verifier(self):
        deploy = PUBLISHER.parent
        kiosk = (deploy.parent / "welcomepi.service").read_text()
        enrolled = (deploy / "current.conf").read_text().splitlines()
        timer_service = (deploy / "welcomepi-update.service").read_text()
        self.assertIn("StandardOutput=journal", timer_service)
        self.assertIn("StandardError=journal", timer_service)
        self.assertIn("-u /usr/local/lib/welcomepi-update/update.py poll", timer_service)
        boot = (deploy / "welcomepi-update-boot.service").read_text().splitlines()
        verifier = (deploy / update.VERIFY_UNIT).read_text().splitlines()
        self.assertNotIn("welcomepi-update", kiosk)
        self.assertIn("Wants=welcomepi-update-boot.service " + update.VERIFY_UNIT, enrolled)
        self.assertIn("After=welcomepi-update-boot.service", enrolled)
        self.assertIn("After=" + update.UNIT, verifier)
        self.assertIn("PartOf=" + update.UNIT, verifier)
        self.assertNotIn("network-online.target", "\n".join(boot))
        self.assertIn("TimeoutStartSec=60s", boot)
        self.assertIn("TimeoutStartFailureMode=kill", boot)
        self.assertIn("ConditionPathExists=!/run/welcomepi-update/boot-attempt", boot)
        gates = [line for line in boot if line.startswith("ExecCondition=")]
        self.assertIn("--types overlay --mountpoint /", gates[0])
        self.assertIn("touch /run/welcomepi-update/boot-attempt", gates[1])
        self.assertIn("is-enabled --quiet welcomepi-update.timer", gates[2])

    def test_first_launch_detects_an_early_automatic_restart(self):
        restarted = b"ActiveState=active\nSubState=running\nInvocationID=second\nNRestarts=1"
        with patch.object(update.subprocess, "check_output", return_value=restarted), \
                patch.object(update.time, "sleep") as sleep, self.assertRaises(RuntimeError):
            update.Host().check_running(first_launch=True)
        sleep.assert_not_called()

    def test_flapping_or_inactive_service_fails_the_health_check(self):
        running = b"ActiveState=active\nSubState=running\nInvocationID=first\n"
        for after in (running, running.replace(b"first", b"second"), b"ActiveState=failed\n"):
            with self.subTest(after=after), patch.object(update.subprocess, "run") as run, \
                    patch.object(update.subprocess, "check_output", side_effect=[running, after]), \
                    patch.object(update.time, "sleep"):
                if after == running:
                    update.Host().restart()
                else:
                    with self.assertRaises(RuntimeError):
                        update.Host().restart()
                run.assert_called_once_with(["systemctl", "restart", "welcomepi.service"], check=True)


class PiUpdates(unittest.TestCase):
    def setUp(self):
        self.journal = self.enterContext(redirect_stdout(io.StringIO()))
        root = installation_root(self)
        self.app = root / "app"
        ram = root / "run"
        ram.mkdir(parents=True)
        self.feed = Feed()
        self.host = Mock(spec=update.Host)
        self.host.active.return_value = True
        self.host.failed.return_value = False
        self.pi = update.Installation(self.app, ram, self.host, self.feed)
        boot_id = root / "boot_id"
        boot_id.write_text("first-boot\n")
        self.enterContext(patch.object(update, "BOOT_ID", boot_id))
        write_tree(self.app, {**BASE, ".venv/bin/python": b"installed interpreter"})
        self.pi.enroll()
        self.baseline = self.pi.active_release(self.pi.current)
        self.read_journal()

    def read_journal(self):
        messages = self.journal.getvalue()
        self.journal.seek(0)
        self.journal.truncate()
        return messages

    def assert_versions(self, messages, installed):
        self.assertIn(f"Installed WelcomePi sha256={installed}", messages)
        self.assertIn(f"Latest WelcomePi sha256={self.feed.checksum} source={'0' * 40} "
                      f"deployment={self.feed.revision}", messages)

    def test_versions_and_skip_reason_on_fresh_cached_and_same_revision_checks(self):
        for response in ("fresh", "HTTP 304", "unchanged deployment"):
            with self.subTest(response=response):
                if response == "unchanged deployment":
                    self.feed.etag = '"different-tag"'
                self.pi.poll()
                messages = self.read_journal()
                self.assert_versions(messages, self.baseline.name)
                self.assertIn("Installed release is already current", messages)
                if response != "fresh":
                    self.assertIn(response, messages)
        self.assertEqual(self.feed.reads, [release.MANIFEST])
        self.host.restart.assert_not_called()

    def test_older_cache_and_hold_records_preserve_skip_decisions(self):
        update.save(self.pi.cache, {"active": self.baseline.name, "revision": self.feed.revision,
                                    "rejected": None, "etag": self.feed.etag})
        self.pi.poll()
        self.assertIn(f"Latest WelcomePi sha256={self.baseline.name} source=unknown", self.read_journal())
        self.feed.put({**BASE, "welcomepi/change.py": b"# previously rejected"})
        update.save(self.pi.rejected, {"revision": self.feed.revision})
        for _ in range(2):
            self.pi.poll()
            messages = self.read_journal()
            self.assertIn(f"Latest WelcomePi sha256=unknown source=unknown deployment={self.feed.revision}", messages)
            self.assertIn("Previously rejected deployment is held", messages)
            self.assertNotIn("already current", messages)
        self.assertEqual(self.feed.reads, [])
        self.host.restart.assert_not_called()

    def test_enroll_twice_and_unchanged_polls_only_read_the_ref(self):
        self.pi.enroll()
        self.pi.poll()
        self.pi.poll()
        self.assertEqual(self.feed.tags, [None, self.feed.etag])
        self.assertEqual(self.feed.reads, [release.MANIFEST])
        self.assertEqual(list(self.pi.releases.iterdir()), [self.baseline])
        self.assertEqual(self.host.mock_calls, [])
        with patch.object(update, "write_file") as write:
            self.pi.poll()
            write.assert_not_called()

    def test_overlay_boot_selects_before_launch_and_timer_defers_to_verifier(self):
        self.host.active.return_value = False
        self.feed.put({**BASE, "welcomepi/change.py": b"# updated"})
        self.pi.boot_check()
        self.assertEqual(self.pi.active_release(self.pi.current).name, self.feed.checksum)
        self.assertTrue(self.pi.pending.exists())
        self.host.check_imports.assert_called_once()
        self.host.active.assert_not_called()
        self.host.restart.assert_not_called()
        self.pi.poll()  # The kiosk has not started yet.
        self.assertIn("Waiting for welcomepi.service to start", self.read_journal())
        self.host.queue_verification.assert_not_called()
        self.host.active.return_value = True
        self.pi.poll()  # The kiosk has started and the verifier owns this switch.
        self.assertIn("First launch verification queued", self.read_journal())
        self.host.queue_verification.assert_called_once_with()
        self.assertEqual(len(self.feed.tags), 1)
        self.pi.verify_boot()
        self.pi.verify_boot()
        self.host.check_running.assert_called_once_with(first_launch=True)
        self.assertEqual(self.pi.active_release(self.pi.previous), self.baseline)
        self.assertFalse(self.pi.pending.exists())
        self.pi.poll()
        self.host.restart.assert_not_called()

    def test_boot_unchanged_offline_and_corrupt_release_keep_baseline(self):
        self.pi.boot_check()
        with patch.object(self.feed, "head", side_effect=URLError("Wi-Fi offline")), \
                patch.object(update.time, "sleep", side_effect=TimeoutError("boot budget")), \
                self.assertRaisesRegex(TimeoutError, "budget"):
            self.pi.boot_check()
        self.feed.put({**BASE, "welcomepi/change.py": b"# updated"})
        self.feed.archive = self.feed.archive[:-1]
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.pi.boot_check()
        self.pi.verify_boot()
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.assertFalse(self.pi.pending.exists())
        self.assertEqual(self.host.mock_calls, [])

    def test_boot_recovers_when_network_becomes_ready(self):
        with patch.object(self.feed, "head", side_effect=[URLError("DNS"), (self.feed.revision, None)]), \
                patch.object(update.time, "sleep") as sleep:
            self.pi.boot_check()
        sleep.assert_called_once()
        self.assertEqual(update.load(self.pi.cache)["active"], self.baseline.name)

    def test_failed_first_launch_rolls_back_and_holds_revision(self):
        self.feed.put({**BASE, "welcomepi/change.py": b"# broken"})
        self.pi.boot_check()
        self.host.check_running.side_effect = RuntimeError("crashed")
        with self.assertRaisesRegex(RuntimeError, "crashed"):
            self.pi.verify_boot()
        messages = self.read_journal()
        self.assertIn("First launch verification failed", messages)
        self.assertIn(f"Restored the last working WelcomePi release sha256={self.baseline.name}", messages)
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.assertFalse(self.pi.pending.exists())
        self.host.queue_restored_start.assert_called_once_with()
        self.pi.poll()
        messages = self.read_journal()
        self.assert_versions(messages, self.baseline.name)
        self.assertIn("First launch verification failed", messages)
        self.assertEqual(update.load(self.pi.rejected)["revision"], self.feed.revision)
        self.host.check_imports.assert_called_once()
        self.host.restart.assert_not_called()

    def test_timer_recovers_interrupted_boot_rollback_even_offline(self):
        self.feed.put({**BASE, "welcomepi/change.py": b"# broken"})
        self.pi.boot_check()
        self.host.active.return_value = False
        self.host.failed.return_value = True
        self.pi.poll()
        self.host.queue_verification.assert_called_once_with()
        self.host.check_running.side_effect = RuntimeError("crashed")
        self.host.queue_restored_start.side_effect = OSError("restart interrupted")
        with self.assertRaisesRegex(OSError, "restart interrupted"):
            self.pi.verify_boot()
        self.assertTrue(self.pi.pending.exists())
        with patch.object(self.feed, "head", side_effect=URLError("offline")), self.assertRaises(URLError):
            self.pi.poll()
        self.host.restart.assert_called_once_with(restoring=True)
        self.assertFalse(self.pi.pending.exists())
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)

    def test_interrupted_boot_build_is_pruned_and_retried_by_timer(self):
        self.feed.put({**BASE, "requirements.txt": b"changed"})
        # SIGKILL during pip leaves incomplete trees but never changes current.
        with patch.object(self.pi, "prune", side_effect=[None, KeyboardInterrupt]), \
                self.assertRaises(KeyboardInterrupt):
            self.host.build_venv.side_effect = KeyboardInterrupt
            self.pi.boot_check()
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.assertTrue(list(self.pi.venvs.iterdir()))
        self.assertFalse(self.pi.pending.exists())
        self.assertFalse(self.pi.retry.exists())
        self.host.build_venv.side_effect = None
        self.pi.poll()
        self.assertEqual(self.pi.active_release(self.pi.current).name, self.feed.checksum)
        self.host.restart.assert_called_once_with()

    def test_next_boot_recovers_an_interrupted_selection_before_network(self):
        self.feed.put({**BASE, "welcomepi/change.py": b"# updated"})
        self.pi.boot_check()
        update.BOOT_ID.write_text("second-boot\n")
        with patch.object(self.feed, "head", side_effect=URLError("offline")), self.assertRaises(URLError):
            self.pi.poll(boot=True)
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.host.restart.assert_not_called()
        self.assertFalse(self.pi.pending.exists())

    def test_enrollment_includes_installed_svg_in_the_baseline(self):
        app = self.app.parent / "kiosk-with-lamps"
        artwork = {"welcomepi/shop_indicators_strip_named.svg": b"<svg/>",
                   "welcomepi/shop_tiles/Laser.svg": b"<svg id='laser'/>",
                   "welcomepi/North Wing.svg": b"<svg id='north'/>"}
        write_tree(app, {**BASE, **artwork, ".venv/bin/python": b"interpreter",
                         "welcomepi/shop_tiles/notes.txt": b"ignore", "welcomepi/other/art.svg": b"ignore"})
        (app / "welcomepi/shop_tiles/linked.svg").symlink_to("Laser.svg")
        install = update.Installation(app, self.app.parent / "run", self.host, self.feed)
        install.enroll()
        for name, data in artwork.items():
            self.assertEqual((install.current / name).read_bytes(), data)
        for name in ("shop_tiles/notes.txt", "shop_tiles/linked.svg", "other/art.svg"):
            self.assertFalse((install.current / "welcomepi" / name).exists())

    def test_app_only_restarts_once_reuses_venv_and_removes_old_modules(self):
        first = {**BASE, "welcomepi/temporary.py": b"# extra"}
        self.feed.put(first)
        self.pi.poll()
        messages = self.read_journal()
        self.assert_versions(messages, self.baseline.name)
        self.assertIn(f"Activated WelcomePi {self.feed.checksum}", messages)
        intermediate = self.pi.active_release(self.pi.current)
        self.assertEqual((intermediate / ".venv").resolve(), self.app / ".venv")
        self.assertTrue(os.path.samefile(intermediate / "pi0/check.py", self.baseline / "pi0/check.py"))
        self.pi.poll()
        self.assert_versions(self.read_journal(), intermediate.name)
        self.host.restart.assert_called_once_with()
        self.feed.put({**BASE, "welcomepi/__main__.py": b"# new"})
        self.pi.poll()
        self.host.build_venv.assert_not_called()
        self.assertEqual(self.pi.active_release(self.pi.previous), intermediate)
        self.assertFalse((self.pi.current / "welcomepi/temporary.py").exists())
        self.assertFalse(self.baseline.exists())
        self.assertEqual(len(list(self.pi.releases.iterdir())), 2)

    def test_requirements_build_once_and_reuse_matching_venv(self):
        def build(dest, requirements, ram):
            self.assertEqual(dest.parent, self.pi.venvs)
            self.assertEqual(requirements.read_bytes(), b"changed")
            write_tree(dest, {"bin/python": b"new interpreter"})
        self.host.build_venv.side_effect = build
        files = {**BASE, "requirements.txt": b"changed"}
        self.feed.put(files)
        self.pi.poll()
        new_env = (self.pi.current / ".venv").resolve()
        self.assertEqual(new_env.parent, self.pi.venvs)
        self.feed.put({**files, "welcomepi/__main__.py": b"# next"})
        self.pi.poll()
        self.assertEqual((self.pi.current / ".venv").resolve(), new_env)
        self.host.build_venv.assert_called_once()

    def test_unreachable_corrupt_or_stopped_kiosk_preserves_active_installation(self):
        self.feed.put({**BASE, "welcomepi/change.py": b"x"})
        with patch.object(self.feed, "head", side_effect=URLError("offline")), self.assertRaises(URLError):
            self.pi.poll()
        messages = self.read_journal()
        self.assertIn(f"Installed WelcomePi sha256={self.baseline.name}", messages)
        self.assertIn("Latest WelcomePi unavailable", messages)
        self.assertIn("offline", messages)
        with patch.object(self.feed, "manifest", b"{}"), self.assertRaisesRegex(ValueError, "manifest"):
            self.pi.poll()
        self.assertIn(f"Cannot read manifest for deployment={self.feed.revision}", self.read_journal())
        archive = self.feed.archive
        self.feed.archive = archive[:-1]
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.pi.poll()
        messages = self.read_journal()
        self.assert_versions(messages, self.baseline.name)
        self.assertIn("checksum or size mismatch", messages)
        self.assertFalse(self.pi.rejected.exists())
        self.host.active.return_value = False
        self.feed.archive = archive
        self.pi.poll()
        self.assertIn("welcomepi.service is inactive", self.read_journal())
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.assertEqual(list(self.pi.releases.iterdir()), [self.baseline])
        self.host.restart.assert_not_called()
        self.host.active.return_value = True
        self.pi.poll()
        self.host.restart.assert_called_once_with()

    def test_bad_imports_and_failed_startup_hold_the_revision(self):
        self.feed.put({**BASE, "welcomepi/change.py": b"bad import"})
        self.host.check_imports.side_effect = subprocess.CalledProcessError(1, "python")
        with self.assertRaisesRegex(RuntimeError, "imports"):
            self.pi.poll()
        self.assertIn("Candidate imports failed", self.read_journal())
        self.pi.poll()
        messages = self.read_journal()
        self.assert_versions(messages, self.baseline.name)
        self.assertIn("Previously rejected deployment is held. Candidate imports failed", messages)
        self.host.restart.assert_not_called()
        self.feed.put({**BASE, "welcomepi/change.py": b"bad startup"})
        self.host.check_imports.side_effect = None
        self.host.restart.side_effect = [RuntimeError("crash loop"), None]
        with self.assertRaisesRegex(RuntimeError, "crash loop"):
            self.pi.poll()
        self.assertIn("Kiosk restart or startup verification failed", self.read_journal())
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.assertEqual(self.host.restart.call_count, 2)
        self.host.restart.assert_called_with(restoring=True)
        self.assertFalse(self.pi.pending.exists())
        before = self.feed.reads.copy()
        for _ in range(2):
            self.pi.poll()
            messages = self.read_journal()
            self.assert_versions(messages, self.baseline.name)
            self.assertIn("Previously rejected deployment is held. Kiosk restart or startup verification failed",
                          messages)
            self.assertNotIn("already current", messages)
        self.assertEqual(self.feed.reads, before)
        self.assertEqual(self.host.restart.call_count, 2)
        self.assertEqual(list(self.pi.releases.iterdir()), [self.baseline])
        self.pi.rejected.unlink()  # Operator has repaired the cause and requests a retry.
        self.host.restart.side_effect = None
        self.pi.poll()
        self.assertEqual(self.pi.active_release(self.pi.current).name, self.feed.checksum)

    def test_interrupted_activation_recovers_before_contacting_github(self):
        self.feed.put({**BASE, "welcomepi/fresh.py": b""})
        self.host.restart.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.pi.poll()
        self.assertNotEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.host.restart.side_effect = None
        with patch.object(self.feed, "head", side_effect=URLError("offline")), self.assertRaises(URLError):
            self.pi.poll()
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.assertFalse(self.pi.pending.exists())
        self.host.restart.assert_called_with(restoring=True)

    def test_stop_during_preparation_defers_publication_until_service_resumes(self):
        self.feed.put({**BASE, "welcomepi/change.py": b"updated"})
        self.host.active.side_effect = [True, False]
        self.pi.poll()
        self.assertIn("welcomepi.service stopped during preparation", self.read_journal())
        self.host.restart.assert_not_called()
        self.assertEqual(self.pi.active_release(self.pi.current), self.baseline)
        self.host.active.side_effect = None
        self.pi.poll()
        self.host.restart.assert_called_once_with()

    def test_dependency_fetch_failure_backs_off_in_ram_and_retries(self):
        self.feed.put({**BASE, "requirements.txt": b"new"})
        self.host.build_venv.side_effect = subprocess.CalledProcessError(1, "pip")
        with patch.object(update.time, "monotonic", return_value=100):
            with self.assertRaises(update.DependencyBuildError):
                self.pi.poll()
        self.assertIn("Deferring this deployment for 3600 seconds", self.read_journal())
        with patch.object(update.time, "monotonic", return_value=400.5):
            self.pi.poll()
        messages = self.read_journal()
        self.assert_versions(messages, self.baseline.name)
        self.assertIn("Dependency installation failed. Retry in 3300 seconds", messages)
        self.assertEqual(self.feed.reads, [release.MANIFEST, release.ARCHIVE])
        self.host.build_venv.assert_called_once()
        self.assertEqual(list(self.pi.venvs.iterdir()), [])
        self.host.build_venv.side_effect = None
        with patch.object(update.time, "monotonic", return_value=3701):
            self.pi.poll()
        self.assertEqual(self.host.build_venv.call_count, 2)
        self.host.restart.assert_called_once_with()

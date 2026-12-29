"""WelcomePi updater installed by setup.sh. Runs independently of the kiosk venv."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from functools import partial
from math import ceil
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile

if __package__:
    from . import release
else:
    import release


REPO = "ManchesterMakerspace/makerspace-rails-2026"
CHANNEL = "refs/heads/welcomepi-deploy"
UNIT = "welcomepi.service"
APP = Path("/opt/welcomepi")
RAM = Path("/run/welcomepi-update")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
VERIFY_UNIT = "welcomepi-update-verify.service"


def report_latest(version, note=""):
    # Older holds and retry records contain only the deployment commit.
    print(f"Latest WelcomePi sha256={version.get('sha256', 'unknown')} "
          f"source={version.get('source', 'unknown')} deployment={version['revision']}{note}")


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_file(path, data):
    with path.open("wb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def save(path, record):
    tmp = path.with_suffix(".tmp")
    write_file(tmp, json.dumps(record, sort_keys=True).encode())
    os.replace(tmp, path)
    sync_dir(path.parent)


def load(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def point(link, target):
    temporary = link.with_suffix(".new")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target, target_is_directory=True)
    os.replace(temporary, link)
    sync_dir(link.parent)


class Channel:
    def get(self, url, limit, etag=None):
        headers = {"User-Agent": "ManchesterMakerspace-WelcomePi"}
        if etag:
            headers["If-None-Match"] = etag
        try:
            with urlopen(Request(url, headers=headers), timeout=30) as response:
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise ValueError("Release download exceeds the staging limit")
                return data, response.headers.get("ETag")
        except HTTPError as exc:
            if exc.code == 304 and etag:
                return None, etag
            raise

    def head(self, etag):
        data, tag = self.get(f"https://api.github.com/repos/{REPO}/git/ref/heads/welcomepi-deploy",
                             32 * 1024, etag)
        if data is None:
            return None, tag
        ref = json.loads(data)
        obj = ref.get("object", {})
        if ref.get("ref") != CHANNEL or obj.get("type") != "commit" or not release.is_hash(obj.get("sha"), 40):
            raise ValueError("GitHub returned an unexpected deployment reference")
        return obj["sha"], tag

    def file(self, revision, name, limit):
        data, _ = self.get(f"https://raw.githubusercontent.com/{REPO}/{revision}/{name}", limit)
        return data


class Host:
    def active(self):
        return subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0

    def failed(self):
        return subprocess.run(["systemctl", "is-failed", "--quiet", UNIT]).returncode == 0

    def restart(self, restoring=False):
        if restoring:
            subprocess.run(["systemctl", "reset-failed", UNIT], check=True)
        subprocess.run(["systemctl", "restart", UNIT], check=True)
        self.check_running()

    def check_running(self, first_launch=False):
        args = ["systemctl", "show", UNIT, "-p", "ActiveState", "-p", "SubState", "-p", "InvocationID"]
        if first_launch:
            args.extend(["-p", "NRestarts"])
        initial = subprocess.check_output(args).splitlines()
        if first_launch and b"NRestarts=0" not in initial:
            raise RuntimeError("WelcomePi restarted during its first launch")
        time.sleep(12)  # More than two RestartSec intervals for this service.
        final = subprocess.check_output(args).splitlines()
        if (initial != final or b"ActiveState=active" not in final or b"SubState=running" not in final or
                not any(line.startswith(b"InvocationID=") and len(line) > 13 for line in final)):
            raise RuntimeError("WelcomePi did not stay running after launch")

    def queue_restored_start(self):
        # The verifier is ordered after the kiosk. Waiting on its restart here can deadlock.
        subprocess.run(["systemctl", "reset-failed", UNIT], check=True)
        subprocess.run(["systemctl", "--no-block", "restart", UNIT], check=True)

    def queue_verification(self):
        subprocess.run(["systemctl", "--no-block", "start", VERIFY_UNIT], check=True)

    def as_builder(self, args, cwd, ram, writable=None):
        import pwd
        account = pwd.getpwnam("welcomepi-build")
        if writable:
            os.chown(writable, account.pw_uid, account.pw_gid)
        with tempfile.TemporaryDirectory(dir=ram) as temp:
            os.chown(temp, account.pw_uid, account.pw_gid)
            env = {"PATH": "/usr/bin:/bin", "HOME": temp, "TMPDIR": temp, "LC_ALL": "C.UTF-8",
                   "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
            subprocess.run(args, cwd=cwd, env=env, user=account.pw_uid, group=account.pw_gid,
                           extra_groups=[], umask=0o022, check=True)

    def build_venv(self, dest, requirements, ram):
        self.as_builder(["/usr/bin/python3", "-m", "venv", "--system-site-packages", dest],
                        Path("/"), ram, writable=dest)
        self.as_builder([dest / "bin/python", "-B", "-m", "pip", "--disable-pip-version-check",
                         "--no-input", "install", "--no-cache-dir", "--no-compile", "-r", requirements],
                        Path("/"), ram)

    def check_imports(self, candidate, ram):
        self.as_builder([candidate / ".venv/bin/python", "-B", "-s", "-c",
                         "from PIL import Image; import pykms, pymongo, paho.mqtt.client, qrcode, nfc; "
                         "import welcomepi.__main__, pi0.check"], candidate, ram)


class DependencyBuildError(RuntimeError):
    pass


class Installation:
    def __init__(self, root=APP, ram=RAM, host=None, channel=None):
        self.root = root
        self.ram = ram
        self.releases = root / "releases"
        self.venvs = root / "venvs"
        self.current = root / "current"
        self.previous = root / "previous"
        self.pending = root / "update-pending.json"
        self.rejected = root / "update-rejected.json"
        self.cache = ram / "channel.json"
        self.retry = ram / "dependency-retry.json"
        self.host = host or Host()
        self.channel = channel or Channel()

    def active_release(self, link):
        target = link.readlink()
        if target.parent != Path("releases") or not release.is_hash(target.name, 64):
            raise ValueError(f"Unexpected release link {link}")
        return self.root / target

    def select(self, link, checksum):
        if not release.is_hash(checksum, 64) or not (self.releases / checksum).is_dir():
            raise ValueError("Missing local release")
        point(link, Path("releases") / checksum)

    def write_release(self, files, target, base):
        target.mkdir()
        for name, content in files.items():
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            old = base / name
            if old.is_file() and old.read_bytes() == content:
                os.link(old, dest)
            else:
                write_file(dest, content)
        for directory, _, _ in os.walk(target, topdown=False):
            sync_dir(directory)

    def enroll(self):
        if self.current.is_symlink():
            if not (self.active_release(self.current) / ".venv/bin/python").is_file():
                raise ValueError("The active release is missing its Python interpreter")
            return
        if not (self.root / ".venv/bin/python").is_file():
            raise ValueError("Install WelcomePi and check the working kiosk before enabling updates")
        paths = list((self.root / "welcomepi").glob("*.py"))
        for directory in (self.root / "welcomepi", self.root / "welcomepi/shop_tiles"):
            if directory.is_dir() and not directory.is_symlink():
                paths.extend(path for path in directory.iterdir()
                             if path.suffix.lower() == ".svg" and not path.is_symlink() and path.is_file())
        paths.extend((self.root / "pi0/check.py", self.root / "requirements.txt"))
        files = {p.relative_to(self.root).as_posix(): p.read_bytes() for p in paths}
        checksum = release.digest(release.pack(files))
        self.releases.mkdir(exist_ok=True)
        self.venvs.mkdir(exist_ok=True)
        initial = self.releases / checksum
        if initial.exists():  # A previous enrollment stopped before selecting the baseline.
            shutil.rmtree(initial)
        self.write_release(files, initial, self.root)
        point(initial / ".venv", self.root / ".venv")
        sync_dir(self.releases)
        self.select(self.current, checksum)
        print(f"Enrolled the installed kiosk as {checksum}.")

    def prune(self):
        keep = {self.active_release(link) for link in (self.current, self.previous) if link.is_symlink()}
        environments = {(path / ".venv").resolve() for path in keep}
        for parent, retained in ((self.releases, keep), (self.venvs, environments)):
            for path in parent.iterdir():
                if release.is_hash(path.name, 64) and path not in retained:
                    shutil.rmtree(path)

    def prepare(self, files, checksum, active, scratch):
        candidate = self.releases / checksum
        if candidate.exists():  # Previously deployed rollback release, already complete.
            return candidate
        self.write_release(files, candidate, active)
        requirements = files["requirements.txt"]
        for link in (self.current, self.previous):
            if link.is_symlink() and (link / "requirements.txt").read_bytes() == requirements:
                env = (link / ".venv").resolve()
                break
        else:
            env = self.venvs / release.digest(requirements)
            env.mkdir()
            try:
                self.host.build_venv(env, candidate / "requirements.txt", scratch)
            except (subprocess.CalledProcessError, OSError) as exc:
                raise DependencyBuildError("Dependency installation failed") from exc
        point(candidate / ".venv", env)
        sync_dir(self.releases)
        return candidate

    def recover(self, pending, restart=None):
        self.select(self.current, pending["previous"])
        if restart:
            restart()
        if pending["rollback"]:
            self.select(self.previous, pending["rollback"])
        else:
            self.previous.unlink(missing_ok=True)
        self.pending.unlink()
        sync_dir(self.root)
        self.prune()
        print(f"Restored the last working WelcomePi release sha256={pending['previous']}.")

    def confirm(self, previous):
        self.select(self.previous, previous)
        self.pending.unlink()
        sync_dir(self.root)
        print(f"Activated WelcomePi {self.active_release(self.current).name}.")

    def reject(self, version, reason):
        # Persist the failure stage for later checks, without saving subprocess output.
        record = {key: version[key] for key in ("revision", "sha256", "source") if key in version}
        save(self.rejected, {**record, "reason": reason})
        print(f"Update rejected for deployment={version['revision']}. {reason}. Holding this revision.")

    def verify_boot(self):
        pending = load(self.pending)
        if not pending.get("boot_id") or pending["boot_id"] != BOOT_ID.read_text().strip():
            return
        selected = self.active_release(self.current).name
        if selected == pending["previous"]:
            # The pre-launch worker was interrupted before switching the link.
            print("First launch selection was interrupted. Restoring the previous release.")
            self.recover(pending)
            return
        print(f"Verifying first launch of WelcomePi sha256={selected} deployment={pending['revision']}")
        try:
            self.host.check_running(first_launch=True)
        except (OSError, subprocess.CalledProcessError, RuntimeError):
            try:
                self.reject(pending, "First launch verification failed")
            finally:
                # If the rollback is interrupted (including while requesting the restart),
                # the next normal poll must finish restoring the kiosk, even offline.
                rollback = {"previous": pending["previous"], "rollback": pending["rollback"]}
                save(self.pending, rollback)
                self.recover(rollback, self.host.queue_restored_start)
            raise
        self.confirm(pending["previous"])
        self.prune()

    def activate(self, files, version, active, boot):
        # systemd disposes of the boot unit's PrivateTmp even if the builder times out.
        scratch = Path(tempfile.gettempdir()) if boot else self.ram
        checksum = version["sha256"]
        try:
            candidate = self.prepare(files, checksum, active, scratch)
            try:
                self.host.check_imports(candidate, scratch)
            except (OSError, subprocess.CalledProcessError) as exc:
                self.reject(version, "Candidate imports failed")
                raise RuntimeError("Candidate imports failed; this revision is held") from exc
            if not boot and not self.host.active():  # Maintenance may start during a build.
                print(f"Update skipped because {UNIT} stopped during preparation.")
                return False

            rollback = self.active_release(self.previous).name if self.previous.is_symlink() else None
            pending = {"previous": active.name, "rollback": rollback}
            if boot:
                pending.update(boot_id=BOOT_ID.read_text().strip(), **version)
            save(self.pending, pending)
            self.select(self.current, checksum)
            if boot:
                print(f"Selected WelcomePi {checksum} for its first launch.")
                return True
            try:
                self.host.restart()
            except (OSError, subprocess.CalledProcessError, RuntimeError):
                try:
                    self.reject(version, "Kiosk restart or startup verification failed")
                finally:
                    self.recover(pending, partial(self.host.restart, restoring=True))
                raise
            self.confirm(active.name)
            return True
        finally:
            if not self.pending.exists():
                self.prune()

    def download_and_activate(self, version, active, boot):
        if not boot and not self.host.active():  # Leave stopped kiosks in maintenance.
            print(f"Update skipped because {UNIT} is inactive. Leaving the kiosk in maintenance.")
            return False
        print("Downloading and verifying the new WelcomePi release.")
        try:
            data = self.channel.file(version["revision"], release.ARCHIVE, release.MAX_BYTES)
            files = release.unpack(data, version["sha256"])
        except (OSError, ValueError, BadZipFile) as exc:
            print(f"Update failed during download or archive verification ({exc}). Will retry next check.")
            raise
        try:
            return self.activate(files, version, active, boot)
        except DependencyBuildError:
            if boot:
                print("Dependency installation failed before launch. The timer can retry.")
            else:
                save(self.retry, {**version, "after": time.monotonic() + 3600})
                print("Dependency installation failed. Deferring this deployment for 3600 seconds.")
            raise

    def poll(self, boot=False):
        pending = load(self.pending)
        if not boot and pending.get("boot_id") and pending["boot_id"] == BOOT_ID.read_text().strip():
            # The first launch owns this switch. A timer can also retry an interrupted verifier.
            print(f"Installed WelcomePi sha256={self.active_release(self.current).name} (pending verification)")
            print(f"Latest WelcomePi not checked while verifying deployment={pending['revision']}.")
            if self.host.active() or self.host.failed():
                self.host.queue_verification()
                print(f"Update skipped. First launch verification queued with {VERIFY_UNIT}.")
            else:
                print(f"Update skipped. Waiting for {UNIT} to start for first launch verification.")
            return
        if pending:
            print("Recovering an interrupted update before checking GitHub.")
            restart = None if boot else partial(self.host.restart, restoring=True)
            self.recover(pending, restart)  # Restore the working link even when GitHub is offline.
        active = self.active_release(self.current)
        print(f"Installed WelcomePi sha256={active.name}")
        self.prune()  # Reclaim incomplete staging after a timeout, including while offline.
        held = load(self.rejected)
        rejected = held.get("revision")
        cached = load(self.cache)
        if cached.get("active") != active.name or cached.get("rejected") != rejected:
            cached = {}
        try:
            revision, etag = self.channel.head(cached.get("etag"))
        except (OSError, ValueError) as exc:
            print(f"Latest WelcomePi unavailable. Could not check welcomepi-deploy ({exc}).")
            raise

        unchanged = revision is None or revision == cached.get("revision")
        note = ""
        if unchanged:
            note = " (HTTP 304, cached)" if revision is None else " (unchanged deployment)"
            revision = cached["revision"]
        if revision == rejected:
            report_latest(held, note)
            reason = held.get("reason", "Earlier updater did not record the reason")
            print(f"Update skipped. Previously rejected deployment is held. {reason}.")
            if unchanged:
                return
            version = {"revision": revision}
        elif unchanged:
            # Only successfully handled or held revisions reach the cache.
            report_latest({**cached, "sha256": active.name}, note)
            print("Update skipped. Installed release is already current.")
            return
        else:
            retry = load(self.retry)
            if retry.get("revision") == revision:
                remaining = ceil(retry["after"] - time.monotonic())
                if remaining > 0:
                    report_latest(retry)
                    print(f"Update skipped. Dependency installation failed. Retry in {remaining} seconds.")
                    return
            try:
                manifest = release.read_manifest(self.channel.file(revision, release.MANIFEST, 4096))
            except (OSError, ValueError) as exc:
                print(f"Latest WelcomePi unavailable. Cannot read manifest for deployment={revision} ({exc}).")
                raise
            checksum = manifest["sha256"]
            version = {"revision": revision, "sha256": checksum, "source": manifest["source"]}
            report_latest(version)
            if checksum == active.name:
                print("Update skipped. Installed release is already current.")
            else:
                if not self.download_and_activate(version, active, boot):
                    return
                if boot:
                    return  # The verifier will commit the selection after the kiosk launches.
                active = self.active_release(self.current)
        # Remember only a handled revision. A failed fetch or build is retried, even with ETags.
        save(self.cache, {**version, "active": active.name, "rejected": rejected, "etag": etag})

    def boot_check(self):
        # systemd limits the entire oneshot, including flock and all builder subprocesses.
        # Wi-Fi, DNS and the clock can still be coming up after network.target.
        while True:
            try:
                self.poll(boot=True)
                return
            except HTTPError:
                raise
            except URLError as exc:
                print(f"Waiting for the release channel: {exc.reason}", file=sys.stderr, flush=True)
                time.sleep(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("enroll", "poll", "boot", "verify"))
    args = parser.parse_args()
    try:
        installation = Installation()
        if args.command == "enroll":
            installation.enroll()
        elif args.command == "boot":
            installation.boot_check()
        elif args.command == "verify":
            installation.verify_boot()
        else:
            installation.poll()
    except (OSError, RuntimeError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(f"WelcomePi update: {error}")

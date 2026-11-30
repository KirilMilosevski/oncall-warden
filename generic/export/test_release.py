"""tools/build-release.sh and install.sh: the release is free of private strings and verified, and install.sh refuses a bad file.

The builds run on a small made-up repo (as test_export_public.py does), so no private string of this repo is needed.
"""

import hashlib
import io
import os
import stat
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXPORT = ["tools/export-public.sh", "tools/deny_scan.py", "tools/unlink_dropped.py"]  # not in the public repo
TOOLS = ["tools/check_links.py", "tools/build-release.sh", "install.sh"]
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
INSTALL = REPO / "install.sh"


def run(*cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False, env=env)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Fixture(unittest.TestCase):
    tools = TOOLS + [t for t in EXPORT if (REPO / t).is_file()]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / "src"
        files = {
            "README.md": "# Tool\nSee [setup](docs/setup/ORDER.md).\n",
            "docs/setup/ORDER.md": "the order\n",
            "setup": "#!/bin/sh\necho wizard\n",
            "generic/bootstrap/bootstrap-all.sh": "echo go\n",
            "docs/notes.md": "written for AcmeCorp\n",
            "instances/acme/deny-list.txt": "acmecorp\n",
            "instances/acme/acme.env": "NAME=acme\n",
            "instances/ci/deny-list.txt": "# none\n",
            "instances/ci/ci.env": "NAME=ci\n",
            "instances/example.env": "NAME=\n",
        }
        if EXPORT[0] not in self.tools:  # the public repo has no private instance
            files = {n: t for n, t in files.items() if not n.startswith("instances/acme/")}
        for name, text in files.items():
            path = self.src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        for tool in self.tools:
            path = self.src / tool
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((REPO / tool).read_bytes())
            path.chmod((REPO / tool).stat().st_mode)
        (self.src / "tools/export-public.drop").write_text("")

    def commit(self):
        run("git", "init", "-q", "-b", "main", cwd=self.src)
        run("git", "add", "-A", cwd=self.src)
        run(*GIT, "commit", "-qm", "first", cwd=self.src)

    def build(self, version="1.2.0", name="out"):
        done = run(str(self.src / "tools/build-release.sh"), version, str(self.tmp / name), cwd=self.src)
        return done, self.tmp / name


class TestRealRepo(unittest.TestCase):
    def test_this_repo_builds_a_release_and_it_installs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, dest = Path(tmp) / "out", Path(tmp) / "dest"
            dest.mkdir()
            done = run(str(REPO / "tools/build-release.sh"), "0.0.1", str(out))
            self.assertEqual(done.returncode, 0, "the strict export of HEAD failed:\n" + done.stderr + done.stdout)
            done = run(str(INSTALL), "--tarball", str(out / "hermes-ops-0.0.1.tar.gz"), "--dir", str(dest))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue((dest / "hermes-ops-0.0.1/generic/bootstrap/cron-job.sh").is_file())


@unittest.skipUnless((REPO / EXPORT[0]).is_file(), "no export tool here: this is the public repo")
class TestBuild(Fixture):
    def setUp(self):
        super().setUp()
        # The one file that holds a private string is dropped by the export, not built in (--strict stops on it).
        (self.src / "docs/notes.md").write_text("fine\n")
        self.commit()

    def test_builds_one_folder_with_a_version_and_a_matching_checksum(self):
        done, out = self.build("v1.2.0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        tar_path = out / "hermes-ops-1.2.0.tar.gz"
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(["install.sh", tar_path.name, tar_path.name + ".sha256"]))
        self.assertEqual((out / "install.sh").read_bytes(), INSTALL.read_bytes())
        self.assertEqual((out / (tar_path.name + ".sha256")).read_text(), f"{sha(tar_path)}  {tar_path.name}\n")
        with tarfile.open(tar_path) as t:
            names = t.getnames()
            self.assertEqual({n.split("/")[0] for n in names}, {"hermes-ops-1.2.0"})
            self.assertIn("hermes-ops-1.2.0/VERSION", names)
            self.assertIn("hermes-ops-1.2.0/install.sh", names)
            self.assertFalse([n for n in names if "/.git/" in n or n.endswith("/.git")], "history went into the release")
            self.assertEqual(t.extractfile("hermes-ops-1.2.0/VERSION").read(), b"1.2.0\n")
            self.assertNotIn("instances/acme", " ".join(names))

    def test_a_private_string_stops_the_build_and_leaves_no_files(self):
        (self.src / "docs/notes.md").write_text("written for AcmeCorp\n")
        run("git", "add", "-A", cwd=self.src)
        run(*GIT, "commit", "-qm", "second", cwd=self.src)
        done, out = self.build()
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list(out.iterdir()), [], "a failed build must leave no tarball behind")
        self.assertNotIn("acmecorp", (done.stdout + done.stderr).lower())

    def test_only_what_is_committed_goes_in(self):
        (self.src / "untracked.txt").write_text("not committed\n")
        done, out = self.build()
        self.assertEqual(done.returncode, 0, done.stderr)
        with tarfile.open(out / "hermes-ops-1.2.0.tar.gz") as t:
            self.assertNotIn("hermes-ops-1.2.0/untracked.txt", t.getnames())

    def test_a_bad_version_or_a_used_folder_is_refused(self):
        self.assertEqual(self.build("latest")[0].returncode, 2)
        done, out = self.build()
        self.assertEqual(done.returncode, 0)
        self.assertEqual(self.build("1.2.0", name="out")[0].returncode, 2, "an output folder with files in it was reused")


class TestPublicBuild(Fixture):
    """The public repo: no export tool, so the committed tree is the release."""
    tools = TOOLS

    def setUp(self):
        super().setUp()
        (self.src / "docs/notes.md").write_text("fine\n")
        (self.src / "tools/export-public.drop").unlink()

    def test_the_tree_is_the_release(self):
        self.commit()
        (self.src / "untracked.txt").write_text("no\n")
        done, out = self.build()
        self.assertEqual(done.returncode, 0, done.stderr)
        with tarfile.open(out / "hermes-ops-1.2.0.tar.gz") as tar:
            names = tar.getnames()
        self.assertIn("hermes-ops-1.2.0/VERSION", names)
        self.assertIn("hermes-ops-1.2.0/instances/ci/ci.env", names)
        self.assertFalse([n for n in names if "untracked" in n or "/.git/" in n])

    def test_a_private_instance_stops_the_build(self):
        self.commit()
        for i, (name, count) in enumerate((("acme/acme.env", 1), ("acme.env", 1), ("example.acme/x", 1), ("zoë/a.env", 1), ("many/f", 2000))):
            with self.subTest(name):
                for n in range(count):
                    path = self.src / "instances" / (name + (str(n) if count > 1 else ""))
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("x\n")
                run("git", "add", "-A", cwd=self.src)
                run(*GIT, "commit", "-qm", "instance", cwd=self.src)
                done, out = self.build(name=f"out{i}")
                self.assertEqual(done.returncode, 1)
                self.assertIn("private instance", done.stderr)
                self.assertEqual(list(out.iterdir()), [])
                run("git", "reset", "-q", "--hard", "HEAD~1", cwd=self.src)


class TestInstall(Fixture):
    def setUp(self):
        super().setUp()
        (self.src / "docs/notes.md").write_text("fine\n")
        self.commit()
        done, self.out = self.build()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.tar = self.out / "hermes-ops-1.2.0.tar.gz"
        self.dest = self.tmp / "dest"
        self.dest.mkdir()

    def install(self, *args, env=None):
        return run(str(INSTALL), *args, cwd=self.tmp, env=env)

    def test_verifies_unpacks_and_prints_the_next_commands(self):
        done = self.install("--tarball", str(self.tar), "--dir", str(self.dest))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.dest / "hermes-ops-1.2.0/setup").is_file())
        self.assertIn("./setup", done.stdout)
        self.assertIn("bootstrap-all.sh", done.stdout)

    def test_a_changed_file_is_refused_and_nothing_is_unpacked(self):
        bad = self.tmp / "bad"
        bad.mkdir()
        evil = bad / self.tar.name
        evil.write_bytes(self.tar.read_bytes() + b"x")
        (bad / (self.tar.name + ".sha256")).write_text((self.out / (self.tar.name + ".sha256")).read_text())
        done = self.install("--tarball", str(evil), "--dir", str(self.dest))
        self.assertEqual(done.returncode, 1)
        self.assertIn("checksum mismatch", done.stderr)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_no_checksum_is_an_error_not_a_skip(self):
        lone = self.tmp / "lone"
        lone.mkdir()
        (lone / self.tar.name).write_bytes(self.tar.read_bytes())
        done = self.install("--tarball", str(lone / self.tar.name), "--dir", str(self.dest))
        self.assertEqual(done.returncode, 1)
        self.assertIn("no checksum", done.stderr)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_a_checksum_from_the_command_line_works_without_a_file(self):
        lone = self.tmp / "lone"
        lone.mkdir()
        (lone / self.tar.name).write_bytes(self.tar.read_bytes())
        done = self.install("--tarball", str(lone / self.tar.name), "--sha256", sha(self.tar), "--dir", str(self.dest))
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_existing_release_folder_is_not_overwritten(self):
        (self.dest / "hermes-ops-1.2.0").mkdir()
        done = self.install("--tarball", str(self.tar), "--dir", str(self.dest))
        self.assertEqual(done.returncode, 1)
        self.assertIn("already exists", done.stderr)

    def hostile(self, members):
        """A tarball whose checksum is right but whose contents are not what a release holds."""
        path = self.tmp / "hostile" / "hermes-ops-9.9.9.tar.gz"
        path.parent.mkdir(exist_ok=True)
        with tarfile.open(path, "w:gz") as t:
            for info, data in members:
                t.addfile(info, io.BytesIO(data) if data is not None else None)
        Path(str(path) + ".sha256").write_text(f"{sha(path)}  {path.name}\n")
        return path

    def test_paths_that_escape_and_links_are_refused_even_with_a_right_checksum(self):
        def file(name, data=b"x"):
            i = tarfile.TarInfo(name)
            i.size = len(data)
            return i, data
        link = tarfile.TarInfo("hermes-ops-9.9.9/evil")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        cases = {
            "parent": [file("hermes-ops-9.9.9/../outside")],
            "absolute": [file("/tmp/outside")],
            "two folders": [file("hermes-ops-9.9.9/a"), file("other/b")],
            "wrong name": [file("anything/a")],
            "symlink": [file("hermes-ops-9.9.9/a"), (link, None)],
        }
        for label, members in cases.items():
            with self.subTest(label):
                path = self.hostile(members)
                dest = self.tmp / f"dest-{label.replace(' ', '-')}"
                dest.mkdir()
                done = self.install("--tarball", str(path), "--dir", str(dest))
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertEqual(list(dest.iterdir()), [])
                self.assertFalse((self.tmp / "outside").exists())

    def test_a_version_file_that_disagrees_with_the_folder_is_refused(self):
        data = b"9.9.8\n"
        v = tarfile.TarInfo("hermes-ops-9.9.9/VERSION")
        v.size = len(data)
        path = self.hostile([(v, data)])
        done = self.install("--tarball", str(path), "--dir", str(self.dest))
        self.assertEqual(done.returncode, 1)
        self.assertIn("VERSION", done.stderr)

    def test_only_https_addresses_are_taken(self):
        done = self.install("--url", "http://example.invalid/hermes-ops-1.2.0.tar.gz", "--dir", str(self.dest))
        self.assertEqual(done.returncode, 1)
        self.assertIn("https://", done.stderr)

    def test_download_gets_the_tarball_and_its_checksum_then_verifies(self):
        stub = self.tmp / "bin"
        stub.mkdir()
        curl = stub / "curl"
        curl.write_text(
            '#!/bin/sh\n'
            'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac; done\n'
            'echo "$url" >> "$CURL_LOG"\n'
            'cp "$SERVED/$(basename "$url")" "$out"\n')
        curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
        env = {**os.environ, "PATH": f"{stub}:{os.environ['PATH']}", "SERVED": str(self.out), "CURL_LOG": str(self.tmp / "curl.log")}
        done = self.install("--url", "https://example.invalid/r/hermes-ops-1.2.0.tar.gz", "--dir", str(self.dest), env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.tmp / "curl.log").read_text().split(), [
            "https://example.invalid/r/hermes-ops-1.2.0.tar.gz", "https://example.invalid/r/hermes-ops-1.2.0.tar.gz.sha256"])
        self.assertTrue((self.dest / "hermes-ops-1.2.0/VERSION").is_file())

    def test_no_arguments_prints_usage(self):
        done = self.install()
        self.assertEqual(done.returncode, 2)
        self.assertIn("--tarball", done.stderr)


if __name__ == "__main__":
    unittest.main()

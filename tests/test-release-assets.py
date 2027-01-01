#!/usr/bin/env python3
"""Exercise the shared build and tag-release staging on disk."""
import hashlib
import os
import runpy
import tarfile
from unittest.mock import patch
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]

BASE = Path("build/universal")
IMAGE = "image/jh7110-desktop-universal-8g.img.xz"
TREES = ["jh7110-starfive-visionfive-2-v1.3b.dtb", "jh7110-milkv-mars.dtb"]
ASSETS = [IMAGE, IMAGE + ".sha256", "packages/linux-headers-6.12.5-jh7110-universal_1_riscv64.deb",
          "packages/jh7110-pvr-rogue_1_riscv64.deb", "packages/jh7110-pvr-mesa_1_riscv64.deb",
          "u-boot/u-boot.itb", "u-boot/spl/u-boot-spl.bin.normal.out",
          "opensbi/platform/generic/firmware/fw_dynamic.bin",
          *["release/" + name for name in TREES]]


class ReleaseAssets(unittest.TestCase):
    def job(self, workflow, name):
        return yaml.safe_load((REPO / ".github/workflows" / workflow).read_text())["jobs"][name]

    def step(self, job, name):
        return next(s for s in job["steps"] if s.get("name") == name)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "scripts").mkdir()
        shutil.copy2(REPO / "scripts/verify-universal.py", self.root / "scripts")
        shutil.copy2(REPO / "sources.lock", self.root)
        self.base = self.root / BASE
        self.manifest = self.base / "build-manifest.txt"
        for name in ASSETS:
            path = self.base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        image = self.base / IMAGE
        image.with_name(image.name + ".sha256").write_text(
            f"{hashlib.sha256(image.read_bytes()).hexdigest()}  {image.name}\n")
        self.make_manifest()

    def make_manifest(self):
        header = ("board=universal\nsupported_boards=visionfive2 mars\nimage_format=xz\n"
                  "target_arch=riscv64\nbuild_type=release\nrepository_commit=test-sha\n"
                  "repository_patch_sha256=none\nxz_preset=9e\nkernel_release=6.12.5-jh7110-universal\n"
                  f"kernel_dtbs={' '.join(TREES)}\n"
                  f"source_lock_sha256={hashlib.sha256((self.root / 'sources.lock').read_bytes()).hexdigest()}\n"
                  "\nartifacts:\n")
        self.manifest.write_text(header + "".join(
            f"{hashlib.sha256((self.base / name).read_bytes()).hexdigest()}  {BASE / name}\n"
            for name in ASSETS))

    def run_step(self, job, valid):
        name = "Determine release assets" if job == "publish" else "Verify the universal artifact set"
        step = self.step(self.job("build.yml", job), name)
        output = self.root / "output"
        output.write_text("")
        status = subprocess.run(["bash", "-euc", step["run"]], cwd=self.root,
                                env=dict(PATH=os.environ["PATH"], GITHUB_OUTPUT=str(output),
                                         GITHUB_SHA="test-sha"), capture_output=True, text=True)
        self.assertEqual(status.returncode == 0, valid, status.stderr)
        lines = output.read_text().splitlines()
        if valid:
            self.assertEqual(lines[0], "files<<" + lines[-1])
            self.assertEqual(lines[1:-1], sorted(str(BASE / p) for p in ASSETS + ["build-manifest.txt"]))
        else:
            self.assertLessEqual(len(lines), 1, "failed validation listed partial files")

    def test_compressed_image_roundtrip(self):
        # Run the actual packaging step against a tiny preassembled image.
        # Capture the manifest arguments without running sudo or mounting disks.
        step = self.step(self.job("build.yml", "build"), "Assemble and package image")
        runner = """
            nproc() { echo 2; }
            sudo() {
                [[ "$1" == make ]] || return 1
                shift
                case "${!#}" in
                    image) return 0 ;;
                    compress) make "$@" ;;
                    manifest) printf '%s\\n' "$@" > manifest.args ;;
                    *) return 1 ;;
                esac
            }
        """
        for fast, preset, threads in (("0", "9e", "1"), ("1", "1", "2")):
            with self.subTest(fast=fast), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                for directory in ("board", "configs"):
                    shutil.copytree(REPO / directory, root / directory)
                (root / "scripts").mkdir()
                shutil.copy2(REPO / "scripts/compress-image.sh", root / "scripts")
                shutil.copy2(REPO / "Makefile", root)
                image_dir = root / "build/universal/image"
                image_dir.mkdir(parents=True)
                image = image_dir / "jh7110-desktop-universal-8g.img"
                image.write_bytes(b"header" + bytes(1024 * 1024))
                result = subprocess.run(
                    ["bash", "-ec", runner + step["run"]], cwd=root, check=True,
                    env=dict(PATH=os.environ["PATH"], BOARD="universal", FAST=fast,
                             BUILD_TYPE="release", BSP_SOURCE_DATE_EPOCH="1234"),
                    capture_output=True, text=True)
                compressed = image.with_suffix(".img.xz")
                self.assertIn(f"{compressed.stat().st_size} bytes, xz -{preset} -T{threads}", result.stdout)
                args = (root / "manifest.args").read_text().splitlines()
                self.assertIn("manifest", args)
                self.assertEqual([a for a in args if a.startswith("XZ_PRESET=")],
                                 ["XZ_PRESET=1"] if fast == "1" else [])
                self.assertEqual(subprocess.check_output(["xz", "-dc", str(compressed)]), image.read_bytes())
                subprocess.run(["sha256sum", "-c", compressed.name + ".sha256"],
                               cwd=image_dir, check=True, capture_output=True)

    def test_preflight_allows_the_shared_target_and_legacy_all_only(self):
        job = self.job("build.yml", "preflight")
        step = self.step(job, "Validate board and build type")
        self.assertEqual(step["env"]["BOARD"], "${{ inputs.board }}")
        for event, board, publish, valid in (
                ("workflow_call", "", "true", False),
                ("workflow_call", " ", "false", False),
                ("workflow_dispatch", "", "false", True),
                ("workflow_call", "universal", "true", True),
                ("workflow_call", "mars", "false", False),
                ("workflow_call", "all", "true", True),
                ("workflow_dispatch", "visionfive2", "false", False),
                ("pull_request", "", "", True),
                ("pull_request", "", "false", False),
                ("pull_request", "unknown", "false", False)):
            with self.subTest(event=event, board=board, publish=publish):
                result = subprocess.run(
                    ["bash", "-ec", step["run"]], text=True, capture_output=True,
                    env=dict(PATH=os.environ["PATH"], GITHUB_EVENT_NAME=event,
                             BOARD=board, BUILD_TYPE="release", PUBLISH=publish))
                self.assertEqual(result.returncode == 0, valid, result.stderr)
                if valid:
                    self.assertIn("building board=universal ", result.stdout)
                else:
                    self.assertIn("unsupported board", result.stderr)
        self.assertIn("preflight", self.job("build.yml", "build")["needs"])

    def test_preflight_rejects_conflicting_release_options(self):
        step = self.step(self.job("build.yml", "preflight"), "Validate board and build type")
        for mode, preview, publish, valid in (("debug", "false", "true", False),
                                               ("release", "true", "true", False),
                                               ("debug", "false", "false", True)):
            with self.subTest(mode=mode, preview=preview, publish=publish):
                result = subprocess.run(
                    ["bash", "-ec", step["run"]], text=True, capture_output=True,
                    env=dict(PATH=os.environ["PATH"], GITHUB_EVENT_NAME="workflow_dispatch",
                             BOARD="", BUILD_TYPE=mode, PUBLISH=publish, PREVIEW_ONLY=preview))
                self.assertEqual(result.returncode == 0, valid, result.stderr)

    def test_mac_receives_one_complete_universal_build(self):
        receive = runpy.run_path(str(REPO / "scripts/mac-build.py"))["receive"]
        target = Path("build/fast-123/universal")
        for mode in ("xz", "raw"):
            for missing in ("", "release/" + TREES[0], "u-boot/u-boot.itb", ASSETS[2]):
                with self.subTest(mode=mode, missing=missing), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    content = self.manifest.read_text().replace(str(BASE), str(target))
                    if mode == "raw":
                        content = content.replace("image_format=xz", "image_format=raw")
                    header = content.split("\nartifacts:\n")[0] + "\nartifacts:\n"
                    image = IMAGE if mode == "xz" else IMAGE.removesuffix(".xz")
                    with tarfile.open(root / "build.tar", "w") as output:
                        for name in ASSETS:
                            if name == missing:
                                continue
                            file = target / name.replace(IMAGE, image)
                            src = self.base / name
                            if name == IMAGE + ".sha256":
                                src = root / "checksum"
                                src.write_text((self.base / name).read_text().replace(
                                    Path(IMAGE).name, Path(image).name))
                            output.add(src, arcname=str(file))
                            header += f"{hashlib.sha256(src.read_bytes()).hexdigest()}  {file}\n"
                        (root / "manifest").write_text(header)
                        output.add(root / "manifest", arcname=str(target / "build-manifest.txt"))
                    args = (root / "build.tar", root / "out", "universal", "fast", mode)
                    with patch.dict(os.environ, GITHUB_SHA="test-sha"):
                        if missing:
                            with self.assertRaises(ValueError):
                                receive(*args)
                        else:
                            self.assertEqual(receive(*args), target)

    def test_manual_and_tag_runs_have_one_image_job_and_one_release_path(self):
        job = self.job("build.yml", "build")
        self.assertNotIn("strategy", job)
        self.assertEqual(job["env"]["BOARD"], "universal")
        upload = self.step(job, "Upload build artifacts")["with"]
        self.assertEqual(upload["name"], "jh7110-desktop-universal-${{ env.BUILD_TYPE }}")
        self.assertEqual(upload["path"], "${{ steps.artifacts.outputs.files }}")
        publish = self.job("build.yml", "publish")
        downloads = [s["with"] for s in publish["steps"] if "download-artifact" in s.get("uses", "")]
        self.assertEqual(downloads, [{"name": "jh7110-desktop-universal-release", "path": str(BASE)}])
        action = self.step(publish, "Publish automatic GitHub Release")["with"]
        # A manual dispatch from a tag must not replace that tag's release.
        for key in ("tag_name", "name"):
            self.assertIn("github.event_name == 'push' && github.ref_type == 'tag'", action[key])
        self.assertIn("github.ref_name", action["tag_name"])
        self.assertIn("github.run_id", action["tag_name"])
        self.assertEqual(action["files"], "${{ steps.patterns.outputs.files }}")
        self.assertTrue(action["fail_on_unmatched_files"])
        release = self.job("release.yml", "build")
        self.assertEqual(release["uses"], "./.github/workflows/build.yml")
        self.assertEqual(release["with"], dict(board="universal", build_type="release",
                                                fast_build=False, publish_release=True))

    def test_upload_and_download_verify_all_files(self):
        self.run_step("build", True)
        self.run_step("publish", True)

    def test_every_artifact_must_exist_and_match(self):
        for name in ASSETS + ["build-manifest.txt"]:
            with self.subTest(asset=name):
                path = self.base / name
                data = path.read_bytes()
                path.unlink()
                self.run_step("publish", False)
                path.write_bytes(b"bad")
                self.run_step("build", False)
                path.write_bytes(data)

    def test_one_unambiguous_image_and_no_other_board_or_build_files(self):
        for name in ("image/second.img.xz", "release/other.dtb", "packages/linux-libc-dev.deb",
                     "u-boot/u-boot.img", "packages/linux-image.deb"):
            with self.subTest(extra=name):
                path = self.base / name
                path.write_bytes(b"unexpected")
                self.run_step("publish", False)
                path.unlink()

    def test_source_lock_must_match_checkout(self):
        lock = self.root / "sources.lock"
        self.run_step("build", True)
        lock.write_bytes(b"different inputs")
        self.run_step("publish", False)
        lock.unlink()
        self.run_step("build", False)

    def test_recomputed_manifest_cannot_hide_wrong_checksum(self):
        (self.base / (IMAGE + ".sha256")).write_text("0" * 64 + "  wrong.img.xz\n")
        self.make_manifest()
        self.run_step("publish", False)

    def test_release_rejects_wrong_build_or_incomplete_manifest(self):
        clean = self.manifest.read_text()
        for before, after in (("9e", "1"), ("test-sha", "old"), ("none", "edited"),
                              ("release", "debug"), ("board=universal", "board=mars"),
                              ("visionfive2 mars", "mars"), ("-universal\n", "-visionfive2\n"),
                              ("riscv64", "amd64"), (TREES[0], TREES[1]), ("artifacts:", "files:")):
            with self.subTest(field=before):
                self.manifest.write_text(clean.replace(before, after, 1))
                self.run_step("publish", False)
        for listing in (clean.rsplit("\n", 2)[0], clean + clean.splitlines()[-1] + "\n",
                        clean.replace("build/universal/", "build/universal/../", 1)):
            self.manifest.write_text(listing)
            self.run_step("publish", False)

    def test_fast_and_debug_artifacts_can_be_uploaded_but_never_published(self):
        self.manifest.write_text(self.manifest.read_text().replace("9e", "1", 1)
                                 .replace("build_type=release", "build_type=debug"))
        self.run_step("build", True)
        self.run_step("publish", False)


if __name__ == "__main__":
    unittest.main()

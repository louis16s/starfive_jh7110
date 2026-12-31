#!/usr/bin/env python3
"""Execute both workflows' release staging and verify their actual asset sets."""
import hashlib
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]

# Everything upload-artifact captures for one board, laid out the way
# download-artifact restores it: an artifact keeps the paths below the least
# common ancestor of its upload list, which is build/<board>.
ARTIFACTS = {
    'image/jh7110-desktop-{board}-8g.img.xz': b'compressed image',
    'packages/linux-image-6.12_1_riscv64.deb': b'kernel package',
    'packages/jh7110-pvr-rogue_1_riscv64.deb': b'gpu package',
    'u-boot/u-boot.bin': b'u-boot',
    'u-boot/u-boot.itb': b'u-boot fit',
    'u-boot/spl/u-boot-spl.bin.normal.out': b'spl',
    'opensbi/fw_dynamic.bin': b'opensbi',
    'release/jh7110-{dtb}.dtb': b'dtb',
    'build-manifest.txt': b'manifest',
}
BOARD_DTB = {'mars': 'milkv-mars', 'visionfive2': 'starfive-visionfive-2-v1.3b'}
STAGING_STEPS = ("Prefix release assets by board", "Determine release assets")


class ReleaseAssets(unittest.TestCase):
    def job(self, workflow, name):
        return yaml.safe_load((REPO / ".github/workflows" / workflow).read_text())["jobs"][name]

    def step(self, job, name):
        return next(s for s in job["steps"] if s.get("name") == name)

    def stage(self, root, boards):
        """Recreate what the download-artifact steps leave on disk."""
        for board in boards:
            for relative, data in ARTIFACTS.items():
                path = root / "release" / board / relative.format(board=board, dtb=BOARD_DTB[board])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            image = root / "release" / board / "image" / f"jh7110-desktop-{board}-8g.img.xz"
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            image.with_name(image.name + ".sha256").write_text(f"{digest}  {image.name}\n")

    def run_staging(self, job, root, env, output):
        """Run the staging steps and return the enumerated release assets."""
        env = dict(env, GITHUB_OUTPUT=str(output), PATH=os.environ["PATH"])
        for name in STAGING_STEPS:
            subprocess.run(["bash", "-Eeuo", "pipefail", "-c", self.step(job, name)["run"]],
                           cwd=root, env=env, check=True)
        return self.parse_output(output)

    @staticmethod
    def parse_output(output):
        """Read the files= heredoc out of a $GITHUB_OUTPUT capture."""
        lines = output.read_text().splitlines()
        start = lines.index("files<<RELEASE_ASSETS")
        end = lines.index("RELEASE_ASSETS", start)
        return lines[start + 1:end]

    def run_determine_step(self, job, root, env, output):
        """Run only the enumeration step, to observe its failure modes."""
        return subprocess.run(
            ["bash", "-Eeuo", "pipefail", "-c", self.step(job, "Determine release assets")["run"]],
            cwd=root, env=dict(env, GITHUB_OUTPUT=str(output), PATH=os.environ["PATH"]),
            text=True, capture_output=True)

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
                image_dir = root / "build/mars/image"
                image_dir.mkdir(parents=True)
                image = image_dir / "jh7110-desktop-mars-8g.img"
                image.write_bytes(b"header" + bytes(1024 * 1024))
                result = subprocess.run(
                    ["bash", "-ec", runner + step["run"]], cwd=root, check=True,
                    env=dict(PATH=os.environ["PATH"], BOARD="mars", FAST=fast,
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

    def test_preflight_validates_boards_before_expanding_the_matrix(self):
        job = self.job("build.yml", "preflight")
        step = self.step(job, "Validate board and build type")
        self.assertEqual(step["env"]["BOARD"], "${{ inputs.board }}")
        for event, board, publish, valid in (
                ("workflow_call", "", "true", False),
                ("workflow_call", " ", "false", False),
                ("workflow_dispatch", "", "false", False),
                ("workflow_call", "mars", "false", True),
                ("workflow_call", "all", "true", True),
                ("workflow_dispatch", "visionfive2", "false", True),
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
                    self.assertIn(f"building board={board or 'all'} ", result.stdout)
                else:
                    self.assertIn("unsupported board", result.stderr)
        self.assertIn("preflight", self.job("build.yml", "build")["needs"])

    def test_build_workflow_assets(self):
        job = self.job("build.yml", "publish")
        for board, staged in (("mars", ["mars"]), ("all", ["mars", "visionfive2"])):
            with self.subTest(board=board), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.stage(root, staged)
                assets = self.run_staging(job, root, {"BOARD": board}, root / "assets.txt")
                self.assertTrue(assets)
                # Every listed path is handed to the release action verbatim, so
                # one that does not exist fails fail_on_unmatched_files.
                for asset in assets:
                    self.assertTrue((root / asset).is_file(), asset)
                # One image per staged board, and no board's assets leak into a
                # board-specific run.
                boards = {Path(a).parts[1] for a in assets}
                self.assertEqual(boards, set(staged))
                self.assertEqual(sorted(a for a in assets if a.endswith(".img.xz")), sorted(
                    f"release/{b}/image/jh7110-desktop-{b}-8g.img.xz" for b in staged))
                # The images already carry the board in their filename; every
                # other asset has to gain the prefix so both boards can share a
                # single release without colliding.
                for asset in assets:
                    name = os.path.basename(asset)
                    if name.endswith(".img.xz") or name.endswith(".img.xz.sha256"):
                        continue
                    self.assertTrue(name.startswith("jh7110-"), asset)

    def test_build_workflow_rejects_unknown_board(self):
        # workflow_call passes a free-form board.  It must fail here rather
        # than reach the action with no assets and report a green job.
        job = self.job("build.yml", "publish")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self.run_determine_step(job, root, {"BOARD": "visionfive3"}, root / "assets.txt")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsupported board", result.stderr)

    def test_build_workflow_rejects_empty_staging(self):
        # This is the failure the strict unmatched-files check exists for.
        job = self.job("build.yml", "publish")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self.run_determine_step(job, root, {"BOARD": "mars"}, root / "assets.txt")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no release assets", result.stderr)

    def test_release_workflow_assets(self):
        job = self.job("release.yml", "release")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.stage(root, ["mars", "visionfive2"])
            assets = self.run_staging(job, root, {}, root / "assets.txt")
            self.assertTrue(assets)
            for asset in assets:
                self.assertTrue((root / asset).is_file(), asset)
            # A tag release always builds both boards, and both must be there.
            self.assertEqual({Path(a).parts[1] for a in assets}, {"mars", "visionfive2"})

    def test_release_workflow_rejects_empty_staging(self):
        job = self.job("release.yml", "release")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self.run_determine_step(job, root, {}, root / "assets.txt")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no release assets", result.stderr)

    def test_both_board_releases_require_both_images_and_correct_digests(self):
        for workflow, job in (("build.yml", "publish"), ("release.yml", "release")):
            with self.subTest(workflow=workflow), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.stage(root, ["mars"])
                check = lambda: self.run_determine_step(self.job(workflow, job), root,
                                                        {"BOARD": "all"}, root / "assets.txt")
                self.assertNotEqual(check().returncode, 0)
                self.stage(root, ["visionfive2"])
                image = next((root / "release/mars/image").glob("*.img.xz"))
                image.write_bytes(b"truncated image")
                self.assertNotEqual(check().returncode, 0)

    def test_checksum_sidecars_stay_paired(self):
        # The prefixing step renames the manifest, DTB and bootloader assets.
        # The image and its checksum must survive untouched: the sidecar is what
        # a flashed card is verified against.
        for workflow, job_name, boards in (("build.yml", "publish", ["mars"]),
                                           ("release.yml", "release", ["mars", "visionfive2"])):
            with self.subTest(workflow=workflow), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.stage(root, boards)
                assets = self.run_staging(self.job(workflow, job_name), root, {"BOARD": "mars" if len(boards) == 1 else "all"},
                                          root / "assets.txt")
                checksums = [a for a in assets if a.endswith(".sha256")]
                self.assertEqual(len(checksums), len(boards), workflow)
                for checksum in checksums:
                    expected, name = (root / checksum).read_text().split()
                    image = (root / checksum).parent / name
                    self.assertTrue(image.is_file(), image)
                    self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), expected)

    def test_workflows_agree_on_the_prefixing_rule(self):
        # Two copies of the same staging logic is a bug waiting to happen, so
        # at least pin them to identical behaviour on the same input.
        build = self.job("build.yml", "publish")
        release = self.job("release.yml", "release")
        self.assertEqual(self.step(build, "Prefix release assets by board")["run"],
                         self.step(release, "Prefix release assets by board")["run"])


if __name__ == "__main__":
    unittest.main()

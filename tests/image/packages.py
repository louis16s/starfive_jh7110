"""Compare the published packages with the running RISC-V system."""
import os
from pathlib import Path
import subprocess
import tarfile

RELEASE = os.uname().release


def output(*argv):
    return subprocess.check_output(argv, text=True).strip()


def package(name):
    path = Path("/run/ci") / (name + ".deb")
    assert output("dpkg-deb", "-f", path, "Package") == name
    assert output("dpkg-deb", "-f", path, "Architecture") == "riscv64"
    return path


def installed(path, name):
    version = output("dpkg-deb", "-f", path, "Version")
    status = output("dpkg-query", "-W", "-f=${Status} ${Architecture} ${Version}", name)
    assert status == f"install ok installed riscv64 {version}", name


def verify_runtime(name):
    path = package(name)
    installed(path, name)
    # Compare uncompressed content and link targets. The two build modes
    # use different .deb compression settings and the same on-disk layout.
    seen = set()
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", path], stdout=subprocess.PIPE) as deb:
        with tarfile.open(fileobj=deb.stdout, mode="r|") as files:
            for item in files:
                if item.isdir():
                    continue
                target = Path("/") / item.name
                assert target not in seen and ".." not in target.parts, item.name
                seen.add(target)
                if item.issym():
                    assert os.readlink(target) == item.linkname, item.name
                elif item.islnk():
                    assert target.samefile(Path("/") / item.linkname), item.name
                else:
                    assert item.isfile() and target.is_file() and not target.is_symlink(), item.name
                    with files.extractfile(item) as source:
                        assert source.read() == target.read_bytes(), item.name
        # Drain tar padding before waiting for dpkg-deb.
        deb.stdout.read()
        assert deb.wait() == 0
    assert seen, name


def verify_headers():
    name = "linux-headers-" + RELEASE
    path = package(name)
    subprocess.run(["dpkg", "--install", path], check=True)
    installed(path, name)
    build = Path("/lib/modules") / RELEASE / "build"
    assert build.resolve() == Path("/usr/src") / name
    assert (build / "include/config/kernel.release").read_text().strip() == RELEASE
    assert (build / "include/generated/utsrelease.h").read_text().strip() == f'#define UTS_RELEASE "{RELEASE}"'
    for file in ("Makefile", "Module.symvers", "include/config/auto.conf"):
        assert (build / file).stat().st_size, file
    for tool in ("scripts/basic/fixdep", "scripts/mod/modpost"):
        binary = build / tool
        assert os.access(binary, os.X_OK), tool
        header = binary.read_bytes()[:20]
        assert header[:6] == b"\x7fELF\x02\x01" and header[18:20] == b"\xf3\x00", tool


if __name__ == "__main__":
    verify_runtime("jh7110-pvr-mesa")
    verify_runtime("jh7110-pvr-rogue")
    verify_headers()

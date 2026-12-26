"""Build the pinned MuPDF static archives for Go's current CGO target."""

import hashlib
import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tarfile
import tempfile

from ocr_runtime import download

VERSION = "1.28.7"
SOURCE = f"mupdf-{VERSION}-source"
URL = f"https://casper.mupdf.com/downloads/archive/{SOURCE}.tar.gz"
SHA256 = "4052527c5064dc15033f8c2d842665afd409be520c9f52945ef703e5dec9d3ea"
LIBRARIES = ("libmupdf.a", "libmupdf-third.a")
TAGS = "extlib,static"


def go_environment():
    goos, arch, cc, cxx = subprocess.check_output(
        ["go", "env", "GOOS", "GOARCH", "CC", "CXX"], text=True
    ).splitlines()
    root = Path.cwd()
    cache = root / "build" / "mupdf"
    compiler_args = [cc] if Path(cc).is_file() else shlex.split(cc)
    compiler = subprocess.check_output([*compiler_args, "--version"], text=True)
    # Keep tests on newer Linux distributions from populating release ABI caches.
    toolchain = repr((platform.system(), platform.libc_ver(), cc, cxx, compiler))
    key = hashlib.sha256(toolchain.encode()).hexdigest()[:12]
    libraries = cache / f"{VERSION}-{goos}-{arch}-{key}"
    if not all((libraries / name).is_file() for name in LIBRARIES):
        cache.mkdir(parents=True, exist_ok=True)
        archive = cache / f"{SOURCE}.tar.gz"
        download(URL, archive, SHA256)
        with tempfile.TemporaryDirectory(dir=cache) as temporary:
            work = Path(temporary)
            with tarfile.open(archive) as source:
                # Symlinks in unused FreeGLUT examples and ZXing wrappers
                # require Windows privileges and are outside the archive build.
                members = (member for member in source if not member.issym())
                source.extractall(work, members, filter="data")
            options = []
            system = platform.system()
            if goos == "darwin":
                cpu = "arm64" if arch == "arm64" else "x86_64"
                options.append(f"XCFLAGS=-arch {cpu} -mmacosx-version-min=11.0")
            if goos == "windows":
                system = "Windows"
                # MuPDF's Windows deskew kernel assumes SSE4.1 at compile time.
                options.append("XCFLAGS=-D__USE_MINGW_SETJMP_NON_SEH -DARCH_HAS_SSE=0")
                if os.name == "nt":
                    options.append("SHELL=sh")
                else:
                    options.extend(["AR=x86_64-w64-mingw32-ar", "RANLIB=x86_64-w64-mingw32-ranlib"])
            make = "mingw32-make" if os.name == "nt" else "make"
            subprocess.run(
                [make, f"-j{min(os.cpu_count() or 1, 8)}", "libs",
                 "build=release", "OUT=build/proview", "HAVE_LIBCRYPTO=no",
                 "HAVE_X11=no", "HAVE_GLUT=no", "HAVE_SYS_CURL=no",
                 "USE_SYSTEM_LIBS=no", f"OS={system}",
                 f"CC={cc}", f"CXX={cxx}", *options],
                cwd=work / SOURCE, check=True,
            )
            built = work / SOURCE / "build/proview"
            ready = work / "archives"
            ready.mkdir()
            for name in LIBRARIES:
                (built / name).replace(ready / name)
            try:
                ready.rename(libraries)
            except OSError:
                if not all((libraries / name).is_file() for name in LIBRARIES):
                    raise

    env = os.environ.copy()
    flags = {
        "GOFLAGS": f"-tags={TAGS}",
        "CGO_CFLAGS": '"-I' + (root / "internal/pdfengine/include").as_posix() + '"',
        "CGO_LDFLAGS": '"-L' + libraries.as_posix() + '"',
    }
    for key, value in flags.items():
        default = "-O2 -g" if key.startswith("CGO_") else ""
        previous = env.get(key, default)
        if key == "GOFLAGS":
            env[key] = previous if previous.endswith(value) else f"{previous} {value}".strip()
        elif not previous.startswith(value):
            env[key] = f"{value} {previous}".strip()
    return env


def main():
    env = go_environment()
    if sys.argv[1:] == ["--github-env"]:
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
            for key in ("GOFLAGS", "CGO_CFLAGS", "CGO_LDFLAGS"):
                print(f"{key}={env[key]}", file=output)
        return 0
    return subprocess.call(["go", *sys.argv[1:]], env=env)


if __name__ == "__main__":
    raise SystemExit(main())

"""Generate license notices from the Cargo sources for both supported build targets."""
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess as sp

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("aarch64-apple-darwin", "x86_64-unknown-linux-musl")
# Select the MIT option when offered. New expressions require an explicit review.
TERMS = {"MIT", "MIT OR Apache-2.0", "MIT/Apache-2.0", "Apache-2.0 OR MIT",
         "Unlicense OR MIT", "BSD-2-Clause OR Apache-2.0 OR MIT",
         "(MIT OR Apache-2.0) AND Unicode-3.0"}


def generate():
    packages = {}
    for target in TARGETS:
        data = json.loads(sp.check_output([
            "cargo", "metadata", "--format-version", "1", "--offline", "--locked",
            "--filter-platform", target], cwd=ROOT))
        for pkg in data["packages"]:
            if pkg["id"] not in data["workspace_members"]:
                packages[pkg["id"]] = pkg
    groups = defaultdict(list)
    for key in sorted(packages):
        pkg = packages[key]
        terms = pkg["license"]
        if terms not in TERMS:
            raise ValueError(f"review the license for {pkg['name']}: {terms}")
        path = Path(pkg["manifest_path"]).parent
        files = [next(f for f in (path/"LICENSE-MIT", path/"LICENSE") if f.exists())]
        if "Unicode-3.0" in terms:
            files.append(path / "LICENSE-UNICODE")
        files.extend(sorted(path.glob("NOTICE*")))
        for f in files:
            text = "\n".join(line.rstrip() for line in f.read_text(encoding="utf-8").splitlines()).strip()
            if not text or (f == files[0] and "Permission is hereby granted" not in text):
                raise ValueError("review license file for " + pkg["name"])
            groups[text].append(pkg["name"] + " " + pkg["version"])
        if pkg["name"] == "libsqlite3-sys":
            code = (path / "sqlite3/sqlite3.c").read_text()
            sqlite = re.search(r'#define SQLITE_VERSION\s+"([0-9.]+)"', code)[1]
    print("Mica • Third-party notices\n")
    print("Cargo dependency and build-tool sources resolved for " + " and ".join(TARGETS) + ".")
    print("The MIT option is used where available. Identical notices are grouped.")
    print("The Unicode notice also applies to unicode-ident.")
    print("This inventory does not cover the toolchain, system libraries or separately supplied software.")
    print(f"\nBundled SQLite {sqlite} is dedicated to the public domain by its authors.")
    print("https://www.sqlite.org/copyright.html")
    for text, names in sorted(groups.items(), key=lambda entry: sorted(entry[1])):
        print("\n" + "-" * 72 + "\n")
        print("\n".join(sorted(names)) + "\n")
        print(text)


if __name__ == "__main__":
    generate()

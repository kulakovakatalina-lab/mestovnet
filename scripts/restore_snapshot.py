"""Export a verified, independent copy of a main revision. Never writes to main."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


def export(revision, destination):
    def git(*args):
        return subprocess.check_output(["git", *args], env=env)

    env = os.environ.copy()
    sha = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    git("merge-base", "--is-ancestor", sha, "origin/main")
    files = git("ls-tree", "-rz", sha).split(b"\0")[:-1]
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as temp:
        env["GIT_INDEX_FILE"] = str(Path(temp) / "index")
        git("read-tree", sha)
        git("checkout-index", "--all", "--prefix=" + str(destination) + "/")
    for row in files:
        meta, name = row.split(b"\t", 1)
        mode, kind, expected = meta.split()
        path = destination / os.fsdecode(name)
        if kind != b"blob" or mode not in (b"100644", b"100755") or path.is_symlink():
            raise ValueError(f"Unsupported entry: {path}")
        data = path.read_bytes()
        digest = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        if digest != expected.decode():
            raise ValueError(f"Hash mismatch: {path}")
    print(f"Verified {len(files)} files at {sha} in {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    export(args.revision, args.destination)

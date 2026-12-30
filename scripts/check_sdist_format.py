"""Check that source distributions use pax tar headers, not GNU ones.

PyPI warns about GNU-format sdists and will reject them in the future.

Usage: python scripts/check_sdist_format.py dist/*.tar.gz
"""

import sys
import tarfile

# "ustar" + NUL + "00" is POSIX (ustar or pax); GNU tar writes "ustar  " + NUL.
POSIX_MAGIC = b"ustar\x0000"


def non_posix_members(path: str) -> list[str]:
    """Names of the members of ``path`` whose header is not POSIX."""
    bad = []
    with tarfile.open(path, "r:gz") as tar:
        members = tar.getmembers()
        if not members:
            raise ValueError(f"{path} is empty")
        for member in members:
            # Offset of the member's first header, which for a long name is the
            # pax or GNU extension header.
            tar.fileobj.seek(member.offset)
            if tar.fileobj.read(512)[257:265] != POSIX_MAGIC:
                bad.append(member.name)
    return bad


def main(paths: list[str]) -> int:
    if not paths:
        print("usage: check_sdist_format.py SDIST.tar.gz ...")
        return 2
    status = 0
    for path in paths:
        bad = non_posix_members(path)
        if bad:
            print(f"{path}: {len(bad)} members use GNU tar headers, e.g. {bad[0]}")
            print("Build with uv_build >= 0.13 (see [build-system] in pyproject.toml).")
            status = 1
        else:
            print(f"{path}: pax headers, OK")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

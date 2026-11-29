import fnmatch
import sys
import tempfile
import zipfile
from pathlib import Path

from samcli.lib.package.utils import make_zip_with_lambda_permissions

source, start, *required = sys.argv[1:]
archive = make_zip_with_lambda_permissions(
    str(Path(tempfile.mkdtemp()) / "function"), source
)

with zipfile.ZipFile(archive) as zf:
    modes = {info.filename: info.external_attr >> 16 for info in zf.infolist()}
    script = zf.read(start)

if not modes[start] & 0o111:
    raise SystemExit(f"{start} is not executable in the zip: {oct(modes[start])}")

if script.startswith(b"#!") and b"\r" in script:
    raise SystemExit(f"{start} has CRLF line endings")

for pattern in required:
    if not fnmatch.filter(modes, pattern):
        raise SystemExit(f"the zip has nothing matching {pattern}")

print(f"{len(modes)} files, {start} {oct(modes[start])}")

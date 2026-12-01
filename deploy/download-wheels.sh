#!/bin/sh
# Download everything the image needs from PyPI into deploy/wheels, for an
# offline build (`docker build` then installs from there).
#
#   sh deploy/download-wheels.sh                 # for the default image (Python 3.12, x86-64)
#   PY=3.11 ARCH=aarch64 sh deploy/download-wheels.sh
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
out="$root/deploy/wheels"
py=${PY:-3.12}
arch=${ARCH:-x86_64}
extras=${OTAB_EXTRAS:-excel,postgres,mcp}
pip=${PIP:-python3 -m pip}

rm -f "$out"/*.whl
$pip wheel --quiet --no-deps --wheel-dir "$out" "$root"
# The dependencies, resolved for the image's Python and processor, as binary wheels.
$pip download --quiet --dest "$out" --find-links "$out" --only-binary=:all: --python-version "$py" \
  --implementation cp --platform "manylinux2014_$arch" --platform "manylinux_2_17_$arch" \
  --platform "manylinux_2_28_$arch" --platform "manylinux_2_34_$arch" --platform any \
  "opentabular[$extras]"
echo "$(find "$out" -name "*.whl" | wc -l) wheels for Python $py on $arch in $out"

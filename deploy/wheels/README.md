Wheels placed here are installed instead of downloading from PyPI when the
image is built, for servers with no internet access. Fill this folder on a
connected machine with `sh deploy/download-wheels.sh`, then copy the
repository to the build machine. The `.whl` files are not committed.

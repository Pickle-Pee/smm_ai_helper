# Backend runtime image

The runtime uses the digest-pinned Python 3.11 image on Alpine 3.24. The dependency stage installs binary musllinux wheels for Python 3.11. The final image uses an independent supported Alpine base and receives the installed dependencies and the explicit application allowlist.

The previous Debian runtime exposed identified findings in Debian's util-linux, SQLite, systemd/udev, ncurses, ACL and Perl packages. Alpine uses its own SQLite and system libraries, and the final image retains the Alpine package database for scanning. The image includes DejaVu fonts for document rendering. Its runtime omits pip, setuptools, ensurepip and the dependency stage.

Before each promotion, scan the final OCI digest with the current Trivy database. Require recognition of the supported distribution and both OS and Python packages. Retain the SBOM and confirm native dependencies with container migration, PostgreSQL and Redis, document export, image delivery and recovery tests. Review the [Alpine support schedule](https://www.alpinelinux.org/releases/) before advancing the base.

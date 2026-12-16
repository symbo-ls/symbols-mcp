from importlib.metadata import version as _pkg_version, PackageNotFoundError

try:
    PACKAGE_VERSION = _pkg_version("symbols-mcp")
except PackageNotFoundError:
    PACKAGE_VERSION = "dev"

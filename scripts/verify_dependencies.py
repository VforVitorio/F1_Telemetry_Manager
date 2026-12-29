"""Check core backend imports after syncing the Telemetry environment."""

from importlib import import_module
from importlib.metadata import PackageNotFoundError, version


def main() -> int:
    """Report each import and return a nonzero exit code if any fail."""
    packages = ("fastapi", "uvicorn", "pydantic", "numpy", "pandas", "fastf1")
    failures = 0

    for package in packages:
        try:
            import_module(package)
        except Exception as exc:
            print(f"FAIL {package}: {type(exc).__name__}: {exc}")
            failures += 1
            continue

        try:
            installed_version = version(package)
        except PackageNotFoundError:
            installed_version = "version metadata unavailable"
        print(f"OK   {package}: {installed_version}")

    if failures:
        print(f"{failures}/{len(packages)} imports failed. Run uv sync --frozen --no-dev and retry.")
        return 1

    print(f"All {len(packages)} core backend packages are importable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

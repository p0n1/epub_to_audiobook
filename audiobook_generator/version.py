import tomllib
from importlib import metadata
from pathlib import Path


def package_version() -> str:
    try:
        return metadata.version("epub-to-audiobook")
    except metadata.PackageNotFoundError:
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        with project.open("rb") as file:
            return tomllib.load(file)["project"]["version"]

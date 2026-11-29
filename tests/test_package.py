from importlib.metadata import metadata
from pathlib import Path

import pipelinedoctor


def test_version_comes_from_installed_metadata() -> None:
    assert pipelinedoctor.__version__ == metadata("pipelinedoctor")["Version"]


def test_package_ships_type_information() -> None:
    assert (Path(pipelinedoctor.__file__).parent / "py.typed").is_file()

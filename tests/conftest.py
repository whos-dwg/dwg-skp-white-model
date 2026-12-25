import pytest

from tools.package_skill import build_pair


@pytest.fixture(scope="session")
def packaged_skills(tmp_path_factory):
    directory = tmp_path_factory.mktemp("packaged-skills")
    build_pair(directory)
    return directory

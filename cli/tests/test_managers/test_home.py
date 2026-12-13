from mock import patch
import os
import pytest
import tempfile

from polyaxon._config.spec import ConfigSpec
from polyaxon._managers.home import HomeConfigManager
from polyaxon._schemas.home import HomeConfig
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.managers_mark
class TestHomeConfigManager(BaseTestCase):
    def test_default_props(self):
        assert HomeConfigManager.is_global() is True
        assert HomeConfigManager.is_local() is False
        assert HomeConfigManager.IN_PROJECT_DIR is False
        assert HomeConfigManager.CONFIG_FILE_NAME == ".home"
        assert HomeConfigManager.CONFIG == HomeConfig

    @patch.object(ConfigSpec, "_ALLOW_FILES", False)
    def test_get_config_from_env_reads_its_file_when_files_are_off(self):
        filepath = os.path.join(tempfile.mkdtemp(), ".home")
        with open(filepath, "w") as f:
            f.write("POLYAXON_HOME: /tmp/plx-home\n")
        with patch.object(
            HomeConfigManager, "get_global_config_path", return_value=filepath
        ):
            assert HomeConfigManager.get_config_from_env().path == "/tmp/plx-home"

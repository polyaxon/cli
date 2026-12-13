from mock import patch
import os
import pytest
import tempfile

from polyaxon._config.spec import ConfigSpec
from polyaxon._managers.client import ClientConfigManager
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.managers_mark
class TestClientConfigManager(BaseTestCase):
    @patch.object(ConfigSpec, "_ALLOW_FILES", False)
    def test_get_config_from_env_reads_its_file_when_files_are_off(self):
        filepath = os.path.join(tempfile.mkdtemp(), ".client")
        with open(filepath, "w") as f:
            f.write('{"POLYAXON_HOST": "http://plx.test"}')
        with patch.object(
            ClientConfigManager, "get_global_config_path", return_value=filepath
        ):
            assert ClientConfigManager.get_config_from_env().host == "http://plx.test"

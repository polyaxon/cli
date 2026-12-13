from mock import patch
import os
import pytest
import tempfile

from polyaxon._config.spec import ConfigSpec
from polyaxon._managers.auth import AuthConfigManager
from polyaxon._schemas.authentication import AccessTokenConfig
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.managers_mark
class TestAuthConfigManager(BaseTestCase):
    def test_default_props(self):
        assert AuthConfigManager.is_global() is True
        assert AuthConfigManager.is_local() is False
        assert AuthConfigManager.IN_PROJECT_DIR is False
        assert AuthConfigManager.CONFIG_FILE_NAME == ".auth"
        assert AuthConfigManager.CONFIG == AccessTokenConfig

    @patch.object(ConfigSpec, "_ALLOW_FILES", False)
    def test_get_config_from_env_reads_its_file_when_files_are_off(self):
        filepath = os.path.join(tempfile.mkdtemp(), ".auth")
        with open(filepath, "w") as f:
            f.write('{"POLYAXON_AUTH_TOKEN": "token-value"}')
        with patch.object(
            AuthConfigManager, "get_global_config_path", return_value=filepath
        ):
            assert AuthConfigManager.get_config_from_env().token == "token-value"

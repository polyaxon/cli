from mock import patch
import os
import pytest
import tempfile

from polyaxon._config.spec import ConfigSpec
from polyaxon._managers.agent import AgentConfigManager
from polyaxon._schemas.agent import AgentConfig
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.managers_mark
class TestAgentConfigManager(BaseTestCase):
    def test_default_props(self):
        assert AgentConfigManager.is_global() is True
        assert AgentConfigManager.CONFIG_PATH is None
        assert AgentConfigManager.IN_PROJECT_DIR is False
        assert AgentConfigManager.CONFIG_FILE_NAME == ".agent"
        assert AgentConfigManager.CONFIG == AgentConfig

    @patch.object(ConfigSpec, "_ALLOW_FILES", False)
    def test_get_config_from_env_reads_its_file_when_files_are_off(self):
        filepath = os.path.join(tempfile.mkdtemp(), ".agent")
        with open(filepath, "w") as f:
            f.write("POLYAXON_K8S_NAMESPACE: plx-ns\n")
        with patch.object(
            AgentConfigManager, "get_global_config_path", return_value=filepath
        ):
            assert AgentConfigManager.get_config_from_env().namespace == "plx-ns"

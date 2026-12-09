import os
import pytest

from polyaxon._config.manager import ConfigManager
from polyaxon._contexts import paths as ctx_paths
from polyaxon._managers.user import UserConfigManager
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.utils_mark
class TestPatchSettings(BaseTestCase):
    def test_configs_never_use_the_user_folder(self):
        # `patch_settings` deletes this path in every test's setUp.
        user_folder = os.path.join(os.path.expanduser("~"), ".polyaxon")
        assert ctx_paths.CONTEXT_USER_POLYAXON_PATH != user_folder
        assert ConfigManager._PROJECT_PATH == ctx_paths.CONTEXT_USER_POLYAXON_PATH
        assert UserConfigManager.get_global_config_path().startswith(
            ctx_paths.CONTEXT_USER_POLYAXON_PATH
        )

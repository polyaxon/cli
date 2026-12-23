from mock import patch
import os
import pytest
import tempfile

from polyaxon._config.spec import ConfigSpec
from polyaxon._env_vars.keys import ENV_KEYS_CONFIG_ALLOW_FILES
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.exceptions import PolyaxonSchemaError


class TestConfigSpec(BaseTestCase):
    def test_files_can_be_turned_off_after_the_import(self):
        filepath = os.path.join(tempfile.mkdtemp(), "content.yaml")
        with open(filepath, "w") as f:
            f.write("foo: bar\n")
        assert ConfigSpec.read_from(filepath) == {"foo": "bar"}

        # A server's settings turn them off, and can load after this module
        with patch.dict(os.environ, {ENV_KEYS_CONFIG_ALLOW_FILES: "false"}):
            with pytest.raises(PolyaxonSchemaError):
                ConfigSpec.read_from(filepath)

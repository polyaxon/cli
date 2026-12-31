from mock import patch
import pytest

from polyaxon._cli.auth import login, logout, whoami
from polyaxon._managers.client import ClientConfigManager
from polyaxon._managers.user import UserConfigManager
from polyaxon._schemas.client import ClientConfig
from polyaxon._sdk.schemas.v1_user import V1User
from tests.test_cli.utils import BaseCommandTestCase


@pytest.mark.cli_mark
@patch.object(ClientConfigManager, "CONFIG_PATH", None)
class TestCliAuth(BaseCommandTestCase):
    @patch("polyaxon._cli.session.set_versions_config")
    @patch("polyaxon._sdk.api.users_v1_api.UsersV1Api.get_user")
    def test_login_and_whoami_save_timezone(self, get_user, _):
        ClientConfigManager.set_config(ClientConfig(host="http://plx.test"))
        for command, args, timezone in (
            (login, ["--token=token"], "Europe/Paris"),
            (whoami, [], "Asia/Tokyo"),
            (whoami, [], None),
        ):
            get_user.return_value = V1User(username="user", timezone=timezone)
            result = self.runner.invoke(command, args)
            assert result.exit_code == 0
            assert UserConfigManager.get_config().timezone == timezone
            config = ClientConfigManager.get_config()
            assert config.timezone == timezone
            assert config.host == "http://plx.test"

    @patch("polyaxon._managers.auth.AuthConfigManager.purge")
    @patch("polyaxon._managers.user.UserConfigManager.purge")
    def test_logout(self, get_user, get_auth):
        self.runner.invoke(logout)
        assert get_auth.call_count == 1
        assert get_user.call_count == 1

    @patch("polyaxon._sdk.api.users_v1_api.UsersV1Api.get_user")
    def test_whoami(self, get_user):
        get_user.return_value = V1User(username="user")
        self.runner.invoke(whoami)
        assert get_user.call_count == 1

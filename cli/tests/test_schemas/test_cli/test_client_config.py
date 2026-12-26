import http.client
import logging
import pytest

from polyaxon._env_vars.keys import (
    ENV_KEYS_DEBUG,
    ENV_KEYS_HOST,
    ENV_KEYS_RETRIES,
    ENV_KEYS_TRACKING_FLUSH_DELAY,
    ENV_KEYS_VERIFY_SSL,
)
from polyaxon._schemas.client import ClientConfig
from polyaxon._services.auth import AuthenticationTypes
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.schemas_mark
class TestClientConfig(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.host = "http://localhost:8000"
        self.config = ClientConfig(host=self.host, version="v1", token="token")

    def test_client_config(self):
        config_dict = {
            ENV_KEYS_DEBUG: True,
            ENV_KEYS_HOST: "http://localhost:8000",
            ENV_KEYS_VERIFY_SSL: True,
        }
        config = ClientConfig.from_dict(config_dict)
        assert config.debug is True
        assert config.host == "http://localhost:8000"
        assert config.base_url == "http://localhost:8000/api/v1"
        assert config.verify_ssl is True

    def test_debug_sdk_config_does_not_trace_http(self):
        config = ClientConfig(host=self.host, token="token", debug=True).sdk_config

        assert config.debug is False
        assert http.client.HTTPConnection.debuglevel == 0
        assert logging.getLogger("urllib3").level == logging.DEBUG

    def test_tracking_flush_delay(self):
        assert self.config.tracking_flush_delay == 1

        config = ClientConfig.from_dict({ENV_KEYS_TRACKING_FLUSH_DELAY: 0})
        assert config.tracking_flush_delay == 0

    def test_retries(self):
        assert self.config.retries is None

        config = ClientConfig.from_dict({ENV_KEYS_RETRIES: "5"})
        assert config.sdk_config.retries == 5
        assert config.async_sdk_config.retries == 5
        assert ClientConfig.patch_from(config).retries == 5
        # An explicit count wins
        assert ClientConfig.patch_from(config, retries=0).retries == 0
        assert ClientConfig(host=self.host, retries=2).retries == 2
        assert ClientConfig(use_cloud_host=True, retries=2).retries == 0

    def test_base_urls(self):
        assert self.config.base_url == "{}/api/v1".format(self.host)

    def test_is_managed(self):
        config = ClientConfig(host=None, is_managed=True)
        assert config.is_managed is True
        assert config.version == "v1"
        assert config.host == "http://localhost:8000"

    def test_get_headers(self):
        config = ClientConfig(host=None, is_managed=True)
        assert config.get_full_headers() == {}
        assert config.get_full_headers({"foo": "bar"}) == {"foo": "bar"}

        config = ClientConfig(token="token", host="host")

        assert config.get_full_headers() == {
            "Authorization": "{} {}".format(AuthenticationTypes.TOKEN, "token")
        }
        assert config.get_full_headers({"foo": "bar"}) == {
            "foo": "bar",
            "Authorization": "{} {}".format(AuthenticationTypes.TOKEN, "token"),
        }

        config.authentication_type = AuthenticationTypes.INTERNAL_TOKEN
        assert config.get_full_headers() == {
            "Authorization": "{} {}".format(AuthenticationTypes.INTERNAL_TOKEN, "token")
        }
        assert config.get_full_headers({"foo": "bar"}) == {
            "foo": "bar",
            "Authorization": "{} {}".format(
                AuthenticationTypes.INTERNAL_TOKEN, "token"
            ),
        }

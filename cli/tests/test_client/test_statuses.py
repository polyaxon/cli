from mock import MagicMock, mock
import pytest
import uuid

from polyaxon import settings
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.client import RunClient
from polyaxon.exceptions import ApiException, PolyaxonClientException
from polyaxon.schemas import V1Statuses


@pytest.mark.client_mark
class TestStatuses(BaseTestCase):
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run_statuses")
    def test_get_statuses(self, sdk_get_run_statuses):
        client = RunClient(owner="owner", project="project", run_uuid=uuid.uuid4().hex)
        for _ in client.get_statuses():
            pass
        assert sdk_get_run_statuses.call_count == 1

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run_statuses")
    def test_get_statuses_watch(self, sdk_get_run_statuses):
        settings.CLIENT_CONFIG.watch_interval = 1
        client = RunClient(owner="owner", project="project", run_uuid=uuid.uuid4().hex)
        sdk_get_run_statuses.return_value = MagicMock(
            status=V1Statuses.RUNNING, status_conditions=[]
        )
        for _ in client.watch_statuses():
            sdk_get_run_statuses.return_value = MagicMock(
                status=V1Statuses.FAILED, status_conditions=[]
            )
        assert sdk_get_run_statuses.call_count == 2

    @mock.patch("polyaxon._client.run.time.sleep")
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run_statuses")
    def test_watch_retries_5xx(self, sdk_get_run_statuses, sleep):
        client = RunClient(owner="owner", project="project", run_uuid=uuid.uuid4().hex)
        # A 502 before the first status, then a 503 after it.
        sdk_get_run_statuses.side_effect = [
            ApiException(status=502),
            MagicMock(status=V1Statuses.RUNNING, status_conditions=[]),
            ApiException(status=503),
            MagicMock(status=V1Statuses.FAILED, status_conditions=[]),
        ]
        statuses = [status for status, _ in client.watch_statuses()]
        assert statuses == [V1Statuses.RUNNING, V1Statuses.FAILED]
        assert sleep.call_count == 4

    @mock.patch("polyaxon._client.run.time.sleep")
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run_statuses")
    def test_watch_raises_other_errors(self, sdk_get_run_statuses, sleep):
        client = RunClient(owner="owner", project="project", run_uuid=uuid.uuid4().hex)
        sdk_get_run_statuses.side_effect = ApiException(status=404)
        with pytest.raises(PolyaxonClientException):
            client.wait_for_condition()
        sleep.assert_not_called()

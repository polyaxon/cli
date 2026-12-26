import asyncio
from http.server import BaseHTTPRequestHandler
from io import StringIO
from mock import MagicMock, patch
import os
import pytest
import random
from socketserver import ThreadingTCPServer
import tempfile
from threading import Thread
import time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from urllib3 import HTTPResponse

from polyaxon._cli.errors import handle_cli_error
from polyaxon._contexts import paths as ctx_paths
from polyaxon._schemas.client import ClientConfig
from polyaxon._sdk.async_client.api_client import AsyncApiClient
from polyaxon._sdk.async_client.rest import RESTClientObject as AsyncRESTClientObject
from polyaxon._sdk.configuration import Configuration
from polyaxon._sdk.retry import RequestRetry, retry_deadline
from polyaxon._sdk.schemas.v1_list_runs_response import V1ListRunsResponse
from polyaxon._sdk.sync_client.api_client import ApiClient
from polyaxon._sdk.sync_client.rest import RESTClientObject as SyncRESTClientObject
from polyaxon._utils.test_utils import AsyncMock, BaseTestCase
from polyaxon.client import PolyaxonClient
from polyaxon.exceptions import (
    ApiException,
    ApiValueError,
    ForbiddenException,
    NotFoundException,
    ServiceException,
)


@pytest.mark.client_mark
class TestSDKTransport(BaseTestCase, IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patcher = patch.object(
            ctx_paths,
            "CONTEXT_USER_POLYAXON_PATH",
            os.path.join(directory.name, ".polyaxon"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    async def get_async_request_timeout(self, configuration, request_timeout=None):
        rest_client = AsyncRESTClientObject(configuration)
        pool_manager = MagicMock()
        pool_manager.request = AsyncMock(return_value=MagicMock())
        with patch.object(rest_client, "_get_pool_manager", return_value=pool_manager):
            await rest_client.request(
                method="GET",
                url="http://localhost",
                _preload_content=False,
                _request_timeout=request_timeout,
            )
        return pool_manager.request.call_args.kwargs["timeout"]

    def get_sync_request_timeout(self, configuration, request_timeout=None):
        rest_client = SyncRESTClientObject(configuration)
        pool_manager = MagicMock()
        pool_manager.request.return_value = MagicMock(status=200)
        rest_client.pool_manager = pool_manager
        rest_client.request(
            method="GET",
            url="http://localhost",
            _preload_content=False,
            _request_timeout=request_timeout,
        )
        return pool_manager.request.call_args.kwargs["timeout"]

    def test_list_runs_response_accepts_schedule_pipeline_kind(self):
        response = V1ListRunsResponse.from_dict(
            {"results": [{"pipeline": {"kind": "schedule"}}]}
        )

        assert response.results[0].pipeline.kind == "schedule"

    def test_async_api_client_rejects_async_req(self):
        client = AsyncApiClient(ClientConfig(host="localhost").async_sdk_config)

        with self.assertRaises(ApiValueError):
            client.call_api(
                resource_path="/api/v1/test",
                method="GET",
                async_req=True,
            )

    def test_async_rest_does_not_open_session_on_init(self):
        rest_client = AsyncRESTClientObject(
            ClientConfig(host="localhost").async_sdk_config
        )

        assert rest_client.pool_manager is None

    def test_sync_rest_uses_configured_timeout(self):
        configuration = ClientConfig(host="localhost", timeout=17).sdk_config

        timeout = self.get_sync_request_timeout(configuration)

        assert timeout.total == 17

    def test_sync_rest_request_timeout_overrides_config(self):
        configuration = ClientConfig(host="localhost", timeout=17).sdk_config

        timeout = self.get_sync_request_timeout(configuration, request_timeout=3)

        assert timeout.total == 3

    def test_sync_rest_uses_no_timeout_without_configured_timeout(self):
        configuration = Configuration(timeout=None)

        assert self.get_sync_request_timeout(configuration) is None

    def test_sync_rest_keeps_connect_and_read_timeout_support(self):
        configuration = Configuration(timeout=None)

        timeout = self.get_sync_request_timeout(configuration, request_timeout=(2, 4))

        assert timeout.connect_timeout == 2
        assert timeout.read_timeout == 4

    def test_sync_api_client_close_calls_rest_close(self):
        client = ApiClient(ClientConfig(host="localhost").sdk_config)

        with patch.object(client.rest_client, "close") as rest_close:
            client.close()

        assert rest_close.call_count == 1

    def test_sync_rest_close_clears_pool_manager(self):
        client = ApiClient(ClientConfig(host="localhost").sdk_config)

        with patch.object(client.rest_client.pool_manager, "clear") as clear:
            client.rest_client.close()

        assert clear.call_count == 1

    def test_sync_api_client_query_bools_are_lowercase(self):
        client = ApiClient(ClientConfig(host="localhost").sdk_config)

        assert (
            client.parameters_to_url_query(
                {"enabled": True, "recursive": False, "limit": 3},
                collection_formats=None,
            )
            == "enabled=true&recursive=false&limit=3"
        )

    def test_async_api_client_query_bools_are_lowercase(self):
        client = AsyncApiClient(ClientConfig(host="localhost").async_sdk_config)

        assert (
            client.parameters_to_url_query(
                {"enabled": True, "recursive": False, "limit": 3},
                collection_formats=None,
            )
            == "enabled=true&recursive=false&limit=3"
        )

    async def test_async_rest_uses_configured_timeout(self):
        configuration = ClientConfig(host="localhost", timeout=17).async_sdk_config

        assert configuration.timeout == 17
        assert await self.get_async_request_timeout(configuration) == 17

    async def test_async_rest_request_timeout_overrides_config(self):
        configuration = ClientConfig(host="localhost", timeout=17).async_sdk_config

        assert (
            await self.get_async_request_timeout(configuration, request_timeout=3) == 3
        )

    async def test_async_rest_uses_no_timeout_without_configured_timeout(self):
        configuration = Configuration(timeout=None)

        assert await self.get_async_request_timeout(configuration) is None

    def test_sync_api_error_preserves_exception_and_adds_request_context(self):
        for status, error_type in (
            (403, ForbiddenException),
            (404, NotFoundException),
            (500, ServiceException),
            (599, ServiceException),
        ):
            with self.subTest(status=status):
                client = ApiClient(ClientConfig(host="localhost").sdk_config)
                error = error_type(status=status, reason="Request failed")
                error.body = b'{"detail":"Request failed"}'
                error.headers = {"X-Request-ID": "request-id"}

                with patch.object(client, "request", side_effect=error):
                    with self.assertRaises(error_type) as raised:
                        client.call_api(
                            resource_path="/api/v1/{owner}/{entity}/versions/{kind}/{name}",
                            method="GET",
                            path_params={
                                "owner": "my org",
                                "entity": "my/project",
                                "kind": "component",
                                "name": "latest",
                            },
                            query_params={"token": "query-secret"},
                            header_params={"Authorization": "Bearer header-secret"},
                            _host="https://user:host-secret@private.example",
                        )

                assert raised.exception is error
                assert error.status == status
                assert error.reason == "Request failed"
                assert error.body == '{"detail":"Request failed"}'
                assert error.headers == {"X-Request-ID": "request-id"}
                context = "GET /api/v1/my%20org/my%2Fproject/versions/component/latest"
                assert error.request_context == context
                assert "HTTP request: {}\n".format(context) in str(error)
                assert "secret" not in str(error)
                assert "private.example" not in str(error)

    async def test_async_api_error_preserves_exception_and_adds_request_context(self):
        for status in (403, 404, 500, 599):
            with self.subTest(status=status):
                client = AsyncApiClient(ClientConfig(host="localhost").async_sdk_config)
                error = ApiException(status=status, reason="Request failed")
                error.body = b'{"detail":"Request failed"}'
                error.headers = {"X-Request-ID": "request-id"}

                with patch.object(client, "request", new=AsyncMock(side_effect=error)):
                    with self.assertRaises(ApiException) as raised:
                        await client.call_api(
                            resource_path="/api/v1/{owner}/{project}/runs",
                            method="POST",
                            path_params={"owner": "my org", "project": "my/project"},
                            query_params={"token": "query-secret"},
                            header_params={"Authorization": "Bearer header-secret"},
                            body={"password": "body-secret"},
                            _host="https://user:host-secret@private.example",
                        )

                assert raised.exception is error
                assert error.status == status
                assert error.reason == "Request failed"
                assert error.body == '{"detail":"Request failed"}'
                assert error.headers == {"X-Request-ID": "request-id"}
                assert (
                    error.request_context == "POST /api/v1/my%20org/my%2Fproject/runs"
                )
                assert "HTTP request: POST /api/v1/my%20org/my%2Fproject/runs\n" in str(
                    error
                )
                assert "secret" not in str(error)
                assert "private.example" not in str(error)

    def test_api_exception_without_request_context_keeps_existing_format(self):
        error = ApiException(403, "Forbidden")
        error.headers = {"X-Request-ID": "request-id"}
        error.body = "Request failed"

        assert error.request_context is None
        assert str(error) == (
            "(403)\nReason: Forbidden\n"
            "HTTP response headers: {'X-Request-ID': 'request-id'}\n"
            "HTTP response body: Request failed\n"
        )

    @patch("sys.stdout", new_callable=StringIO)
    def test_cli_api_error_displays_request_context_once(self, stdout):
        for status in (403, 404, 500, 599):
            with self.subTest(status=status):
                stdout.seek(0)
                stdout.truncate(0)
                error = ApiException(status=status, reason="Request failed")
                error.body = "Response detail"
                error.set_request_context("GET", "/api/v1/test")

                handle_cli_error(error)

                output = stdout.getvalue()
                assert output.count("HTTP request: GET /api/v1/test") == 1
                assert "Reason: Request failed" in output
                if status == 404:
                    assert "Response detail" not in output
                else:
                    assert "Response detail" in output

    @patch("sys.stdout", new_callable=StringIO)
    def test_cli_api_error_without_request_context_keeps_existing_output(self, stdout):
        for status in (403, 404, 500, 599):
            with self.subTest(status=status):
                stdout.seek(0)
                stdout.truncate(0)
                error = ApiException(status=status, reason="Request failed")
                error.body = "Response detail"

                handle_cli_error(error)

                output = stdout.getvalue()
                assert "HTTP request:" not in output
                assert "Reason: Request failed" in output
                if status == 404:
                    assert "Response detail" not in output
                else:
                    assert "Response detail" in output


class ApiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.requests.append((self.command, self.path, body))
        responses = self.server.responses
        status, headers = responses.pop(0) if len(responses) > 1 else responses[0]
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(b"{}")

    do_POST = do_DELETE = do_GET

    def log_message(self, *args):
        pass


class Api(ThreadingTCPServer):
    """A local API: answers with `responses` in order, then with the last one."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), ApiHandler)
        self.host = "http://127.0.0.1:{}".format(self.server_address[1])
        Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self):
        self.shutdown()
        self.server_close()


def get_project(client):
    return client.projects_v1.get_project("owner", "project")


def create_status(client):
    return client.runs_v1.create_run_status(
        "owner", "project", "uuid", body={"condition": {"type": "running"}}
    )


def create_run(client):
    return client.runs_v1.create_run("owner", "project", body={"content": "{}"})


def restart_run(client):
    return client.runs_v1.restart_run("owner", "project", "uuid", body={})


def delete_project(client):
    return client.projects_v1.delete_project("owner", "project")


@pytest.mark.client_mark
class TestRetries(BaseTestCase, IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.api = Api()
        self.addCleanup(self.api.stop)

    async def send(self, call, *responses, **config):
        """The requests, the sleeps between them, at their longest, and the final error.
        The sync and async clients must agree on them."""
        sent = []
        for is_async in (False, True):
            self.api.responses, self.api.requests = list(responses), []
            sleeps, error = [], None

            async def async_sleep(delay):
                sleeps.append(delay)

            client = PolyaxonClient(
                ClientConfig(host=self.api.host, **config), is_async=is_async
            )
            with (
                patch("polyaxon._sdk.retry.time.sleep", sleeps.append),
                patch("polyaxon._sdk.async_client.rest.asyncio.sleep", async_sleep),
                patch(
                    "polyaxon._sdk.retry.random.SystemRandom.uniform",
                    lambda _, low, high: high,
                ),
            ):
                try:
                    response = call(client)
                    if is_async:
                        await response
                except ApiException as e:
                    error = SimpleNamespace(
                        status=e.status,
                        request_id=e.headers.get("X-Request-ID"),
                        body=e.body,
                        context=e.request_context,
                    )
            if is_async:
                await client.aclose()
            else:
                client.close()
            sent.append((self.api.requests, sleeps, error))
        assert sent[0] == sent[1]
        return sent[0]

    def get_async_rest_client(self, response):
        rest_client = AsyncRESTClientObject(Configuration())
        rest_client.pool_manager = MagicMock(
            closed=False, request=AsyncMock(return_value=response)
        )
        return rest_client

    async def test_retries_what_is_safe_to_send_again(self):
        for call, retried in (
            (get_project, {429, 500, 502, 503, 504}),
            # After a server error, a write may be done
            (create_status, {429}),
            (create_run, {429}),
            (restart_run, {429}),
            (delete_project, {429}),
        ):
            for status in (400, 401, 403, 404, 429, 500, 502, 503, 504):
                for headers in ({}, {"Retry-After": "0"}):
                    with self.subTest(call=call, status=status, headers=headers):
                        requests, _, error = await self.send(
                            call, (status, headers), (200, {})
                        )
                        if status in retried:
                            assert (len(requests), error) == (2, None)
                            assert requests[0] == requests[1]
                        else:
                            assert (len(requests), error.status) == (1, status)

    async def test_number_of_retries(self):
        for config, attempts in (({}, 4), ({"retries": 1}, 2), ({"retries": 0}, 1)):
            with self.subTest(config=config):
                requests, _, error = await self.send(get_project, (429, {}), **config)
                assert (len(requests), error.status) == (attempts, 429)

    async def test_sleeps_between_retries(self):
        for retry_after, expected in (
            (None, [1, 2, 4, 8, 8]),
            # Malformed
            ("soon", [1, 2, 4, 8, 8]),
            ("Fri, 31 Dec 99999 23:59:59 GMT", [1, 2, 4, 8, 8]),
            # On top of what the API asks for
            ("5", [6, 7, 9, 13, 13]),
            ("Thu, 01 Jan 1970 00:00:05 GMT", [6, 7, 9, 13, 13]),
        ):
            headers = {"Retry-After": retry_after} if retry_after else {}
            with (
                self.subTest(retry_after=retry_after),
                patch("urllib3.util.retry.time.time", return_value=0),
            ):
                _, sleeps, _ = await self.send(get_project, (429, headers), retries=5)
                assert sleeps == expected

    def test_throttled_clients_come_back_apart(self):
        response = HTTPResponse(status=429, headers={"Retry-After": "5"})
        delays = {
            RequestRetry.create(None).increment("GET", "/", response).delay
            for _ in range(10)
        }
        assert len(delays) == 10
        assert all(5.5 <= delay <= 6 for delay in delays)

    def test_retries_keep_a_seeded_scripts_random_numbers(self):
        state = random.getstate()
        RequestRetry.create(None).increment("GET", "/", HTTPResponse(status=429))
        assert random.getstate() == state

    async def test_out_of_retries_raises_the_last_response(self):
        requests, _, error = await self.send(
            create_run,
            (429, {"X-Request-ID": "first"}),
            (429, {"X-Request-ID": "last"}),
            retries=1,
        )
        assert error == SimpleNamespace(
            status=429,
            request_id="last",
            body="{}",
            context="POST /api/v1/owner/project/runs",
        )
        # The whole request, both times
        assert (
            requests
            == [("POST", "/api/v1/owner/project/runs", b'{"content":"{}"}')] * 2
        )

    async def test_never_sleeps_past_the_callers_deadline(self):
        responses = [(429, {"Retry-After": "30"}), (200, {})]
        for seconds, attempts in ((0, 1), (10, 1), (60, 2)):
            with (
                self.subTest(deadline=seconds),
                retry_deadline(time.monotonic() + seconds),
            ):
                requests, _, _ = await self.send(get_project, *responses)
                assert len(requests) == attempts

    async def test_async_sleep_holds_no_connection_and_can_be_cancelled(self):
        response = MagicMock(status=429, headers={"Retry-After": "60"})
        rest_client = self.get_async_rest_client(response)
        request = asyncio.ensure_future(rest_client.request("GET", "http://localhost"))
        await asyncio.sleep(0)
        assert not request.done()
        response.release.assert_called_once_with()

        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert rest_client.pool_manager.request.call_count == 1

    async def test_async_form_is_sent_once(self):
        # Sending it consumes it
        response = MagicMock(status=429, headers={})
        rest_client = self.get_async_rest_client(response)
        result = await rest_client.request(
            "POST",
            "http://localhost",
            headers={"Content-Type": "multipart/form-data"},
            post_params=[("file", "content")],
            _preload_content=False,
        )
        assert result is response
        assert rest_client.pool_manager.request.call_count == 1

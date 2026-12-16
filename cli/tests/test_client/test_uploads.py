from mock import MagicMock
import os
import tempfile

from polyaxon._client.run import UPLOAD_SKIPPED
from polyaxon._client.uploads import upload_path
from polyaxon._utils.test_utils import BaseTestCase


class TestUploadPath(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.client = MagicMock()
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "train.py")
        with open(self.file, "w") as f:
            f.write("print(1)")

    def test_file(self):
        self.client.upload_artifact.return_value.status_code = 200
        assert upload_path(self.client, path_from=self.file, path_to="code") is None
        self.client.upload_artifact.assert_called_once_with(
            filepath=self.file,
            path="code",
            overwrite=True,
            agent=None,
            ignore_agent_host=False,
        )
        self.client.upload_artifacts_dir.assert_not_called()

    def test_folder(self):
        self.client.upload_artifacts_dir.return_value.status_code = 200
        assert upload_path(self.client, path_from=self.dir, path_to="code") is None
        self.client.upload_artifacts_dir.assert_called_once_with(
            dirpath=self.dir,
            path="code",
            overwrite=True,
            relative_to=self.dir,
            agent=None,
            ignore_agent_host=False,
            symlink_mode="skip",
            symlink_report_limit=20,
        )
        self.client.upload_artifact.assert_not_called()

    def test_empty_folder(self):
        self.client.upload_artifacts_dir.return_value = UPLOAD_SKIPPED
        reason, message = upload_path(self.client, path_from=self.dir, path_to="code")
        assert reason == "UploadEmpty"
        assert "no files selected from `{}`".format(self.dir) in message
        assert "`symlink_mode` in `@op`" in message

    def test_failed_response(self):
        self.client.upload_artifacts_dir.return_value.status_code = 500
        self.client.upload_artifacts_dir.return_value.content = b"boom"
        reason, message = upload_path(self.client, path_from=self.dir, path_to="code")
        assert reason == "OperationCli"
        assert message == "Error uploading artifacts. Status: 500. Error: b'boom'."

    def test_no_response(self):
        self.client.upload_artifacts_dir.return_value = None
        reason, message = upload_path(self.client, path_from=self.dir, path_to="code")
        assert reason == "OperationCli"
        assert message.endswith("No upload response was received.")

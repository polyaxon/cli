import pytest

from clipped.compact.pydantic import ValidationError
from polyaxon._flow.operations.operation import V1Operation
from polyaxon._flow.run.enums import V1RunKind
from polyaxon._polyaxonfile import (
    CompiledOperationSpecification,
    OperationSpecification,
    patch_polyaxonfile,
)
from polyaxon._schemas.types.mounts import V1Mount
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.polyaxonfile_mark
class TestMounts(BaseTestCase):
    def test_mount_short_syntax(self):
        config_dict = {
            "version": 1.1,
            "kind": "operation",
            "mount": ["./src:/dst", "./src2"],
            "component": {
                "run": {"kind": V1RunKind.JOB, "container": {"image": "test"}}
            },
        }
        op_config = V1Operation.read(values=config_dict)
        assert op_config.mount == ["./src:/dst", "./src2"]
        assert op_config.get_resolved_mount() == [
            V1Mount(path_from="./src", path_to="/dst"),
            V1Mount(path_from="./src2", path_to=None),
        ]

    def test_mount_long_syntax(self):
        config_dict = {
            "version": 1.1,
            "kind": "operation",
            "mount": [
                {"from": "./src", "to": "/dst"},
                {"from": "./src2"},
                {"to": "/dst2"},
            ],
            "component": {
                "run": {"kind": V1RunKind.JOB, "container": {"image": "test"}}
            },
        }
        op_config = V1Operation.read(values=config_dict)
        assert len(op_config.mount) == 3
        assert isinstance(op_config.mount[0], V1Mount)
        assert op_config.mount[0].path_from == "./src"
        assert op_config.mount[0].path_to == "/dst"
        assert op_config.mount[1].path_from == "./src2"
        assert op_config.mount[1].path_to is None
        assert op_config.mount[2].path_from is None
        assert op_config.mount[2].path_to == "/dst2"
        assert op_config.get_resolved_mount() == [
            V1Mount(path_from="./src", path_to="/dst"),
            V1Mount(path_from="./src2", path_to=None),
            V1Mount(path_from=None, path_to="/dst2"),
        ]

    def test_mount_upload_path(self):
        for mount, path, expected in [
            # Its own path; `to` is relative to the run's folder
            (V1Mount(path_from="./src", path_to="/dst"), "./src", "dst"),
            (V1Mount(path_from="./src"), "./src", "."),
            (V1Mount(path_to="dst"), "src", "dst/src"),
            (V1Mount(path_from="./src", path_to="code/../dst/"), "./src", "dst"),
            # A path under the mount's source, compared as written
            (V1Mount(path_from=".", path_to="code"), "./src", "code/src"),
            (V1Mount(path_from=".", path_to="code"), ".", "code"),
            (V1Mount(path_from="./src"), "src/a.py", "a.py"),
            (V1Mount(path_from="../lib", path_to="lib"), "../lib/a", "lib/a"),
            (V1Mount(path_from="/home/p", path_to="code"), "/home/p/src", "code/src"),
            # Not under it
            (V1Mount(path_from="./src", path_to="code"), "./srcx", None),
            (V1Mount(path_from=".", path_to="code"), "../src", None),
            (V1Mount(path_from=".", path_to="code"), "/home/p", None),
            # `to` leaves the run's folder: uploads reject it
            (V1Mount(path_from="./src", path_to="../dst"), "./src", None),
            (V1Mount(path_from="./src", path_to="code/../../dst"), "./src", None),
        ]:
            upload_path = mount.get_upload_path(path)
            assert (str(upload_path) if upload_path else None) == expected, (
                mount,
                path,
            )

    def test_symlink_mode(self):
        def get_operation(**fields):
            return OperationSpecification.read(
                {
                    "version": 1.1,
                    "kind": "operation",
                    "component": {
                        "symlinkMode": "skip",
                        "run": {"kind": V1RunKind.JOB, "container": {"image": "test"}},
                    },
                    **fields,
                }
            )

        op_config = get_operation(symlinkMode="resolve-safe")
        assert op_config.symlink_mode == "resolve-safe"
        assert op_config.component.symlink_mode == "skip"
        assert op_config.to_dict()["symlinkMode"] == "resolve-safe"
        # The operation's wins, as `queue` does
        compiled = OperationSpecification.compile_operation(op_config)
        assert compiled.symlink_mode == "resolve-safe"
        compiled = OperationSpecification.compile_operation(get_operation())
        assert compiled.symlink_mode == "skip"
        # A saved preset can't set it; a preset file passed with `-f` can
        compiled = CompiledOperationSpecification.apply_preset(
            compiled, {"symlinkMode": "resolve-all"}
        )
        assert compiled.symlink_mode == "skip"
        merged = patch_polyaxonfile(get_operation(), [{"symlinkMode": "resolve-safe"}])
        assert merged.symlink_mode == "resolve-safe"

        with pytest.raises(ValidationError, match="takes one of"):
            get_operation(symlinkMode="preserve")

import json
import pytest

from clipped.compact.pydantic import ValidationError
from clipped.config.patch_strategy import PatchStrategy
from polyaxon._flow.cache import V1Cache
from polyaxon._flow.operations.operation import V1Operation
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.components_mark
class TestCacheConfigs(BaseTestCase):
    def test_cache_config(self):
        expected_config_dict = {"disable": True}
        assert expected_config_dict == V1Cache.from_dict(expected_config_dict).to_dict()
        config_dict = {"disable": 1}
        assert expected_config_dict == V1Cache.from_dict(config_dict).to_dict()
        config_dict = {"disable": "t"}
        assert expected_config_dict == V1Cache.from_dict(config_dict).to_dict()

        expected_config_dict = {"disable": False}
        assert expected_config_dict == V1Cache.from_dict(expected_config_dict).to_dict()
        config_dict = {"disable": 0}
        assert expected_config_dict == V1Cache.from_dict(config_dict).to_dict()
        config_dict = {"disable": "f"}
        assert expected_config_dict == V1Cache.from_dict(config_dict).to_dict()

        expected_config_dict = {
            "io": ["in1", "in2"],
            "sections": ["init", "containers"],
        }
        assert expected_config_dict == V1Cache.from_dict(expected_config_dict).to_dict()

        expected_config_dict = {"disable": True, "ttl": 12, "io": ["in1", "in2"]}
        assert expected_config_dict == V1Cache.from_dict(expected_config_dict).to_dict()
        config_dict = {"disable": 1, "ttl": 12.2, "io": ["in1", "in2"]}
        with self.assertRaises(ValidationError):
            V1Cache.from_dict(config_dict).to_dict()
        config_dict = {"disable": 1, "ttl": "12", "io": ["in1", "in2"]}
        with self.assertRaises(ValidationError):
            V1Cache.from_dict(config_dict)

        expected_config_dict = {"disable": False, "sections": ["containers"]}
        assert expected_config_dict == V1Cache.from_dict(expected_config_dict).to_dict()
        config_dict = {"disable": False, "sections": ("containers",)}
        assert expected_config_dict == V1Cache.from_dict(config_dict).to_dict()
        config_dict = {"disable": 0, "sections": ["containers"]}
        assert expected_config_dict == V1Cache.from_dict(config_dict).to_dict()

        with self.assertRaises(ValidationError):
            config_dict = {"disable": "foo"}
            V1Cache.from_dict(config_dict).to_dict()

        with self.assertRaises(ValidationError):
            config_dict = {"ttl": "foo"}
            V1Cache.from_dict(config_dict).to_dict()

        with self.assertRaises(ValidationError):
            config_dict = {"ttl": "12.3"}
            V1Cache.from_dict(config_dict).to_dict()

        with self.assertRaises(ValidationError):
            config_dict = {"sections": ["foo"]}
            V1Cache.from_dict(config_dict).to_dict()

        with self.assertRaises(ValidationError):
            config_dict = {"sections": ["container"]}  # missing s
            V1Cache.from_dict(config_dict).to_dict()

    def test_is_enabled(self):
        for config_dict, expected in (
            ({}, False),
            ({"ttl": 12}, False),
            ({"enable": True}, True),
            ({"enable": False}, False),
            ({"disable": False}, True),
            ({"disable": True}, False),
        ):
            with self.subTest(config=config_dict):
                config = V1Cache.from_dict(config_dict)
                assert config.is_enabled is expected
                assert config.to_dict() == config_dict

        for config_dict in (
            {"enable": True, "disable": False},
            {"enable": True, "disable": True},
        ):
            with self.assertRaises(ValidationError):
                V1Cache.from_dict(config_dict)

    def test_patch_replaces_or_keeps_enable_and_disable_together(self):
        patch_wins = {PatchStrategy.POST_MERGE, PatchStrategy.REPLACE}
        for base, patch in (
            ({"disable": True}, {"enable": True}),
            ({"enable": True}, {"disable": True}),
            ({"disable": "{{ no_cache }}"}, {"enable": True}),
            ({"enable": True}, {"enable": False}),
        ):
            for strategy in PatchStrategy:
                with self.subTest(base=base, patch=patch, strategy=strategy):
                    config = V1Cache.from_dict({**base, "ttl": 5})
                    config.patch(V1Cache.from_dict(patch), strategy=strategy)
                    expected = patch if strategy in patch_wins else base
                    assert config.to_dict(exclude_none=False) == {**expected, "ttl": 5}

        for strategy in PatchStrategy:
            with self.subTest(strategy=strategy):
                # Fills a base that sets neither
                config = V1Cache.from_dict({"ttl": 5})
                config.patch(V1Cache.from_dict({"enable": True}), strategy=strategy)
                assert config.to_dict() == {"enable": True, "ttl": 5}
                # A patch that sets neither keeps the base
                config = V1Cache.from_dict({"disable": False})
                config.patch(V1Cache.from_dict({"ttl": 9}), strategy=strategy)
                assert config.to_dict() == {"disable": False, "ttl": 9}
                # `cache: null`
                config.patch(None, strategy=strategy)
                assert config.to_dict() == {"disable": False, "ttl": 9}

    def test_patch_does_not_submit_an_implicit_null_switch(self):
        # Older servers reject `enable`, even null
        for base, patch, expected in (
            ({"disable": True}, {"disable": False}, {"disable": False}),
            ({"ttl": 5}, {"disable": True}, {"disable": True, "ttl": 5}),
            ({"enable": True}, {"disable": True}, {"disable": True}),
            ({"disable": True}, {"enable": True}, {"enable": True}),
            ({"disable": True}, {"disable": None}, {"disable": None}),
        ):
            with self.subTest(base=base, patch=patch):
                operation = V1Operation.from_dict({"kind": "operation", "cache": base})
                operation.patch(
                    V1Operation.from_dict({"kind": "operation", "cache": patch})
                )
                assert json.loads(operation.to_source_json())["cache"] == expected

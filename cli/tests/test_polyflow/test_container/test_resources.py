import pytest

from polyaxon._flow.operations import V1CompiledOperation
from polyaxon._flow.run.resources import V1RunResources
from polyaxon._k8s import k8s_schemas
from polyaxon._utils.test_utils import BaseTestCase


@pytest.mark.container_mark
class TestRunResources(BaseTestCase):
    def test_get_resource_from_empty_container(self):
        expected = V1RunResources(memory=0, cpu=0, gpu=0, custom=0, cost=0)
        assert V1RunResources.from_container(None) == expected
        assert V1RunResources.from_container(k8s_schemas.V1Container()) == expected
        assert (
            V1RunResources.from_container(
                k8s_schemas.V1Container(resources={"requests": {"cpu": 0, "tpu": 0}})
            )
            == expected
        )

    def test_from_container_dict(self):
        expected = V1RunResources(memory=0, cpu=0, gpu=0, custom=0, cost=0)

        container = k8s_schemas.V1Container(
            resources={"requests": {"cpu": 0, "tpu": 0}}
        )
        assert V1RunResources.from_container(container) == expected

        container = k8s_schemas.V1Container(
            resources={
                "requests": {"cpu": 0.1, "tpu": 1},
                "limits": {"cpu": 1, "tpu": 1},
            }
        )
        expected.cpu = 0.1
        expected.custom = 1
        assert V1RunResources.from_container(container) == expected

        container = k8s_schemas.V1Container(
            resources={
                "requests": {"memory": "64Mi", "cpu": "250m"},
                "limits": {
                    "memory": "128Mi",
                    "cpu": "500m",
                    "cloud-tpus.google.com/v2": 8,
                    "nvidia.com/gpu": 2,
                },
            }
        )
        expected.memory = 64 * (1024**2)
        expected.cpu = 0.25
        expected.gpu = 2
        expected.custom = 8
        assert V1RunResources.from_container(container) == expected

    def test_from_container_obj(self):
        expected = V1RunResources(memory=0, cpu=0, gpu=0, custom=0, cost=0)

        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(requests={"cpu": 0, "tpu": 0})
        )
        assert V1RunResources.from_container(container) == expected

        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(
                requests={"cpu": 0.1, "tpu": 1}, limits={"cpu": 1, "tpu": 1}
            )
        )
        expected.cpu = 0.1
        expected.custom = 1
        assert V1RunResources.from_container(container) == expected

        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(
                requests={"memory": "64Mi", "cpu": "250m"},
                limits={
                    "memory": "128Mi",
                    "cpu": "500m",
                    "cloud-tpus.google.com/v2": 8,
                    "nvidia.com/gpu": 2,
                },
            ),
        )
        expected.memory = 64 * (1024**2)
        expected.cpu = 0.25
        expected.gpu = 2
        expected.custom = 8
        assert V1RunResources.from_container(container) == expected

    def test_from_container_obj_multi_representation(self):
        expected = V1RunResources(
            memory=64 * (1024**2), cpu=0.25, gpu=2, custom=8, cost=0
        )
        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(
                requests={"memory": "64Mi", "cpu": "0.25"},
                limits={
                    "memory": "128Mi",
                    "cpu": "500m",
                    "cloud-tpus.google.com/v2": 8,
                    "nvidia.com/gpu": 2,
                },
            ),
        )
        assert V1RunResources.from_container(container) == expected

        expected = V1RunResources(memory=128974848, cpu=0.25, gpu=2, custom=8, cost=0)
        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(
                requests={"memory": "128974848", "cpu": "250m"},
                limits={
                    "memory": "128Mi",
                    "cpu": "500m",
                    "cloud-tpus.google.com/preemptible-v2": 8,
                    "amd.com/gpu": 2,
                },
            ),
        )
        assert V1RunResources.from_container(container) == expected

        expected = V1RunResources(memory=129e6, cpu=0.00025, gpu=2, custom=8, cost=0)
        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(
                requests={"memory": "129e6", "cpu": "250u"},
                limits={
                    "memory": "128Mi",
                    "cpu": "500m",
                    "cloud-tpus.google.com/v3": 8,
                    "nvidia.com/gpu": 2,
                },
            ),
        )
        assert V1RunResources.from_container(container) == expected

        expected = V1RunResources(
            memory=129 * 1000**2, cpu=0.00000025, gpu=2, custom=8, cost=0
        )
        container = k8s_schemas.V1Container(
            resources=k8s_schemas.V1ResourceRequirements(
                requests={"memory": "129M", "cpu": "250n"},
                limits={
                    "memory": "128Mi",
                    "cpu": "500m",
                    "cloud-tpus.google.com/preemptible-v3": 8,
                    "amd.com/gpu": 2,
                },
            ),
        )
        assert V1RunResources.from_container(container) == expected

    def test_sizes_are_not_custom_resources(self):
        tpu, disk = ("google.com/tpu", 8), ("ephemeral-storage", "100Gi")
        shm = ("shm", 2 * 1024**3)
        for side in ("requests", "limits"):
            for entries, custom in (
                ((tpu, disk), 8),
                ((disk, tpu), 8),
                ((disk,), 0),
                ((tpu, shm), 8),
                ((shm, tpu), 8),
                ((shm,), 0),
                ((("ephemeral-storage", 100 * 1024**3),), 0),
            ):
                with self.subTest(side=side, entries=entries):
                    container = k8s_schemas.V1Container(resources={side: dict(entries)})
                    assert V1RunResources.from_container(container).custom == custom

    def test_add(self):
        c1 = V1RunResources(memory=0, cpu=0, gpu=0, custom=0, cost=0)
        c2 = V1RunResources(memory=0, cpu=0, gpu=0, custom=0, cost=0)
        assert c1 + c2 == c1

        c1.cpu = 1.1
        c1.gpu = 2

        c2.memory = 0.5
        c2.cost = 100
        c2.custom = 3

        assert c1 + c2 == V1RunResources(cpu=1.1, gpu=2, memory=0.5, cost=100, custom=3)

    def test_add_same_fields(self):
        c1 = V1RunResources(memory=1, cpu=0.5, gpu=1, custom=2, cost=3)
        c2 = V1RunResources(memory=2, cpu=1.5, gpu=4, custom=8, cost=1)
        assert c1 + c2 == V1RunResources(memory=3, cpu=2, gpu=5, custom=10, cost=4)

        # Queues compare the exact sum with their quota
        cpu = V1RunResources(cpu=0.1)
        assert (cpu + cpu + cpu).cpu == 0.3

    def test_run_resources_count_every_replica(self):
        container = {
            "image": "foo",
            "resources": {
                "requests": {"cpu": 2, "memory": "1Gi"},
                "limits": {"nvidia.com/gpu": 1, "google.com/tpu": 4},
            },
        }
        one, four = ({"replicas": n, "container": container} for n in (1, 4))
        for run, replicas in (
            ({"kind": "job", "container": container}, 1),
            ({"kind": "pytorchjob", "worker": four}, 4),
            ({"kind": "pytorchjob", "master": one, "worker": four}, 5),
            (
                {
                    "kind": "tfjob",
                    "chief": one,
                    "ps": one,
                    "worker": four,
                    "evaluator": one,
                },
                7,
            ),
            ({"kind": "mpijob", "launcher": one, "worker": four}, 5),
            ({"kind": "daskcluster", "scheduler": one, "worker": four}, 5),
            (
                {
                    "kind": "raycluster",
                    "head": {"container": container},
                    "workers": {"small": one, "large": four},
                },
                6,
            ),
        ):
            with self.subTest(run=run):
                config = V1CompiledOperation.read(
                    {"version": 1.1, "kind": "compiled_operation", "run": run}
                )
                assert config.run.get_resources() == V1RunResources(
                    cpu=2 * replicas,
                    memory=1024**3 * replicas,
                    gpu=replicas,
                    custom=4 * replicas,
                    cost=0,
                )

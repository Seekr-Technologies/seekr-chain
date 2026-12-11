"""Tests for config validation."""

import datetime

import pytest
from pydantic import ValidationError

from seekr_chain.config import DependsOnCondition, EnvSource, ResourceConfig, SecretRefSource, WorkflowConfig


def _minimal_step(name, depends_on=None):
    step = {"name": name, "image": "ubuntu:24.04", "script": "echo hello"}
    if depends_on is not None:
        step["depends_on"] = depends_on
    return step


class TestSecurityCapabilities:
    def test_capabilities_default_empty(self):
        first = ResourceConfig()
        second = ResourceConfig()
        assert first.security.capabilities == []
        first.security.capabilities.append("IPC_LOCK")
        assert second.security.capabilities == []

    def test_add_capability_without_privileged_mode(self):
        config = ResourceConfig(security={"capabilities": ["IPC_LOCK"]})
        assert config.security.capabilities == ["IPC_LOCK"]
        assert config.security.privileged is False
        assert ResourceConfig.model_validate(config.model_dump()) == config


class TestDevices:
    def test_default_empty(self):
        assert ResourceConfig().devices == {}

    @pytest.mark.parametrize(
        "name",
        ["amd.com/gpu", "nvidia.com/gpu", "habana.ai/gaudi", "nvidia.com/mig-1g.5gb", "example.com/fpga"],
    )
    def test_gpu_and_arbitrary_device_names_do_not_set_gpu_metadata(self, name):
        config = ResourceConfig(devices={name: 4})
        assert config.devices == {name: 4}
        assert config.gpu_type is None
        assert config.gpus_per_node == 0

    @pytest.mark.parametrize("count", [0, 4, 8])
    def test_selected_gpu_collision_warns_without_mutating_devices(self, count):
        devices = {"amd.com/gpu": 8, "rdma/hca_shared_devices_a": 1}
        with pytest.warns(UserWarning, match=f"using gpus_per_node={count}"):
            config = ResourceConfig(gpu_type="amd.com/gpu", gpus_per_node=count, devices=devices)
        assert config.devices == devices
        assert config.gpus_per_node == count

    def test_default_device_maps_are_independent(self):
        first = ResourceConfig()
        second = ResourceConfig()
        first.devices["example.com/fpga"] = 1
        assert second.devices == {}

    def test_valid_device_resources(self):
        resources = {"rdma/hca_shared_devices_a": 1, "example.com/device": 2}
        assert ResourceConfig(devices=resources).devices == resources

    @pytest.mark.parametrize("count", [0, -1, 1.5, True, "1"])
    def test_rejects_invalid_counts(self, count):
        with pytest.raises(ValidationError):
            ResourceConfig(devices={"rdma/hca_shared_devices_a": count})

    @pytest.mark.parametrize(
        "name",
        [
            "cpu",
            "memory",
            "ephemeral-storage",
            "gpu",
            "/device",
            "rdma/",
            "rdma/bad/name",
            "bad_prefix/device",
            "rdma/bad name",
            "kubernetes.io/device",
            "example.k8s.io/device",
            "rdma/" + "a" * 64,
        ],
    )
    def test_rejects_invalid_or_reserved_names(self, name):
        with pytest.raises(ValidationError, match="Invalid device resource"):
            ResourceConfig(devices={name: 1})


class TestDependsOnValidation:
    def test_valid_depends_on(self):
        config = WorkflowConfig(
            name="test",
            steps=[
                _minimal_step("a"),
                _minimal_step("b", depends_on=["a"]),
            ],
        )
        assert config.steps[1].depends_on == [DependsOnCondition(step="a")]

    def test_invalid_depends_on_raises(self):
        with pytest.raises(ValidationError, match="non-existent steps"):
            WorkflowConfig(
                name="test",
                steps=[
                    _minimal_step("a"),
                    _minimal_step("b", depends_on=["missing"]),
                ],
            )

    def test_invalid_depends_on_names_step(self):
        """Error message includes the step that has the bad reference."""
        with pytest.raises(ValidationError, match="Step 'b'"):
            WorkflowConfig(
                name="test",
                steps=[
                    _minimal_step("a"),
                    _minimal_step("b", depends_on=["nope"]),
                ],
            )

    def test_no_depends_on_passes(self):
        config = WorkflowConfig(
            name="test",
            steps=[_minimal_step("a"), _minimal_step("b")],
        )
        assert len(config.steps) == 2
        assert config.steps[0].depends_on == []


class TestDependsOnCondition:
    def test_bare_string_still_validates(self):
        config = WorkflowConfig(
            name="test",
            steps=[_minimal_step("a"), _minimal_step("b", depends_on=["a"])],
        )
        assert config.steps[1].depends_on == [DependsOnCondition(step="a")]

    def test_structured_entry_validates(self):
        config = WorkflowConfig.model_validate(
            {
                "name": "test",
                "steps": [
                    _minimal_step("a"),
                    {**_minimal_step("b"), "depends_on": [{"step": "a", "when": "ON_FAILURE"}]},
                ],
            }
        )
        cond = config.steps[1].depends_on[0]
        assert (cond.step, cond.when) == ("a", "ON_FAILURE")

    def test_structured_entry_invalid_step_reference_raises(self):
        with pytest.raises(ValidationError, match="non-existent steps"):
            WorkflowConfig.model_validate(
                {
                    "name": "test",
                    "steps": [
                        _minimal_step("a"),
                        {**_minimal_step("b"), "depends_on": [{"step": "missing", "when": "ALWAYS"}]},
                    ],
                }
            )

    def test_on_exit_codes_requires_on_failure(self):
        with pytest.raises(ValidationError, match="requires `when == ON_FAILURE`"):
            WorkflowConfig.model_validate(
                {
                    "name": "test",
                    "steps": [
                        _minimal_step("a"),
                        {
                            **_minimal_step("b"),
                            "depends_on": [{"step": "a", "when": "ALWAYS", "on_exit_codes": [1]}],
                        },
                    ],
                }
            )

    def test_operator_without_on_exit_codes_rejected(self):
        with pytest.raises(ValidationError, match="requires `on_exit_codes` to be set"):
            WorkflowConfig.model_validate(
                {
                    "name": "test",
                    "steps": [
                        _minimal_step("a"),
                        {
                            **_minimal_step("b"),
                            "depends_on": [{"step": "a", "when": "ON_FAILURE", "operator": "NOT_IN"}],
                        },
                    ],
                }
            )

    def test_reactive_only_step_cannot_be_depended_on(self):
        with pytest.raises(ValidationError, match="reactive-only"):
            WorkflowConfig.model_validate(
                {
                    "name": "test",
                    "steps": [
                        _minimal_step("a"),
                        {
                            **_minimal_step("cleanup"),
                            "depends_on": [{"step": "a", "when": "ON_FAILURE"}],
                        },
                        {
                            **_minimal_step("c"),
                            "depends_on": ["cleanup"],
                        },
                    ],
                }
            )


class TestOptionalStep:
    def test_defaults_to_false(self):
        config = WorkflowConfig(name="test", steps=[_minimal_step("a")])
        assert config.steps[0].optional is False

    def test_can_be_set_true(self):
        config = WorkflowConfig.model_validate({"name": "test", "steps": [{**_minimal_step("a"), "optional": True}]})
        assert config.steps[0].optional is True


class TestSecretConfig:
    def _minimal_config(self, secrets):
        return WorkflowConfig.model_validate({"name": "test", "steps": [_minimal_step("a")], "secrets": secrets})

    def test_inline_secret(self):
        config = self._minimal_config({"MY_KEY": "my-value"})
        assert config.secrets["MY_KEY"] == "my-value"

    def test_env_secret_explicit_var(self):
        config = self._minimal_config({"MY_KEY": {"env": "SOURCE_VAR"}})
        assert isinstance(config.secrets["MY_KEY"], EnvSource)
        assert config.secrets["MY_KEY"].env == "SOURCE_VAR"

    def test_env_secret_shorthand_true(self):
        config = self._minimal_config({"MY_KEY": {"env": True}})
        assert isinstance(config.secrets["MY_KEY"], EnvSource)
        assert config.secrets["MY_KEY"].env is True

    def test_secret_ref_same_key(self):
        config = self._minimal_config({"MY_KEY": {"secretRef": {"name": "my-k8s-secret"}}})
        assert isinstance(config.secrets["MY_KEY"], SecretRefSource)
        assert config.secrets["MY_KEY"].secretRef.name == "my-k8s-secret"
        assert config.secrets["MY_KEY"].secretRef.key is None

    def test_secret_ref_explicit_key(self):
        config = self._minimal_config({"MY_KEY": {"secretRef": {"name": "my-k8s-secret", "key": "token"}}})
        assert isinstance(config.secrets["MY_KEY"], SecretRefSource)
        assert config.secrets["MY_KEY"].secretRef.key == "token"

    def test_mixed_secret_types(self):
        config = self._minimal_config(
            {
                "INLINE_KEY": "val",
                "ENV_KEY": {"env": "SRC_VAR"},
                "CLUSTER_KEY": {"secretRef": {"name": "my-secret"}},
            }
        )
        assert len(config.secrets) == 3
        assert isinstance(config.secrets["INLINE_KEY"], str)
        assert isinstance(config.secrets["ENV_KEY"], EnvSource)
        assert isinstance(config.secrets["CLUSTER_KEY"], SecretRefSource)

    def test_duplicate_key_not_possible(self):
        """Dict keys are inherently unique — last value wins on parse (YAML/JSON behavior)."""
        config = self._minimal_config({"MY_KEY": "first"})
        assert config.secrets["MY_KEY"] == "first"

    def test_no_secrets_is_none(self):
        config = self._minimal_config(None)
        assert config.secrets is None


class TestFailureRuleOnExitCodes:
    def _config_with_rule(self, rule):
        return WorkflowConfig.model_validate(
            {
                "name": "test",
                "steps": [
                    {
                        **_minimal_step("a"),
                        "failure_policy": {"max_restarts": 3, "rules": [rule]},
                    }
                ],
            }
        )

    def test_fail_job_set_with_on_exit_codes_validates(self):
        config = self._config_with_rule({"action": "FAIL_JOB_SET", "on_exit_codes": [43, 42]})
        assert config.steps[0].failure_policy.rules[0].on_exit_codes == [42, 43]

    def test_non_fail_job_set_action_with_on_exit_codes_rejected(self):
        with pytest.raises(ValidationError, match="requires `action == FAIL_JOB_SET`"):
            self._config_with_rule({"action": "RESTART_JOB_SET", "on_exit_codes": [42]})

    def test_exit_code_outside_1_to_255_rejected(self):
        with pytest.raises(ValidationError, match="must all be in 1..255"):
            self._config_with_rule({"action": "FAIL_JOB_SET", "on_exit_codes": [0]})

    def test_operator_without_on_exit_codes_rejected(self):
        with pytest.raises(ValidationError, match="requires `on_exit_codes` to be set"):
            self._config_with_rule({"action": "FAIL_JOB_SET", "operator": "NOT_IN"})


class TestLabels:
    def test_workflow_and_step_labels_are_accepted(self):
        config = WorkflowConfig.model_validate(
            {
                "name": "test",
                "labels": {"team.example.com/project": "alpha", "seekr-chain/user": "alice"},
                "steps": [{**_minimal_step("a"), "labels": {"team.example.com/project": "beta"}}],
            }
        )

        assert config.labels == {"team.example.com/project": "alpha", "seekr-chain/user": "alice"}
        assert config.steps[0].labels == {"team.example.com/project": "beta"}

    @pytest.mark.parametrize("labels", [{"not valid": "value"}, {"team.example.com/key": "not valid"}])
    def test_invalid_kubernetes_labels_are_rejected(self, labels):
        with pytest.raises(ValidationError, match="label (key|value)"):
            WorkflowConfig(name="test", labels=labels, steps=[_minimal_step("a")])

    def test_managed_label_is_rejected(self):
        with pytest.raises(ValidationError, match="managed by seekr-chain"):
            WorkflowConfig(name="test", labels={"seekr-chain/job-id": "other"}, steps=[_minimal_step("a")])


class TestArtifactTtl:
    def test_default_is_90_days(self):
        config = WorkflowConfig(name="test", steps=[_minimal_step("a")])
        assert config.artifact_ttl == datetime.timedelta(days=90)

    def test_explicit_value_is_parsed(self):
        config = WorkflowConfig(name="test", steps=[_minimal_step("a")], artifact_ttl="30d")
        assert config.artifact_ttl == datetime.timedelta(days=30)


class TestAnnotations:
    @pytest.mark.parametrize("multi_role", [False, True])
    @pytest.mark.parametrize(
        "annotations", [None, {}, {"example.com/key": "line1\nline2", "json": '{"x":true}', "long": "x" * 100}]
    )
    def test_roundtrip(self, multi_role, annotations):
        step = {"name": "train", "roles": [_minimal_step("worker")]} if multi_role else _minimal_step("train")
        step["annotations"] = annotations
        config = WorkflowConfig(name="test", steps=[step], annotations=annotations)
        assert config.annotations == annotations
        assert config.steps[0].annotations == annotations
        assert WorkflowConfig.model_validate_json(config.model_dump_json()) == config

    def test_omission_and_host_network_are_independent(self):
        step = _minimal_step("train")
        config = WorkflowConfig(name="test", steps=[step])
        assert config.annotations is None
        assert config.steps[0].annotations is None
        step.update(annotations={"k8s.v1.cni.cncf.io/networks": "any"}, resources={"host_network": True})
        assert WorkflowConfig(name="test", steps=[step]).steps[0].resources.host_network is True

    @pytest.mark.parametrize(
        "key", ["", "/name", "bad prefix/name", "a/b/c", "-name", "a" * 64, "a" * 254 + "/name", "name\n"]
    )
    @pytest.mark.parametrize("scope", ["workflow", "single", "multi"])
    def test_invalid_keys(self, key, scope):
        step = {"name": "train", "roles": [_minimal_step("worker")]} if scope == "multi" else _minimal_step("train")
        kwargs = {"annotations": {key: "anything"}} if scope == "workflow" else {}
        if scope != "workflow":
            step["annotations"] = {key: "anything"}
        with pytest.raises(ValidationError, match="annotation key"):
            WorkflowConfig(name="test", steps=[step], **kwargs)

    @pytest.mark.parametrize("value", [True, None, 123, ["net"]])
    def test_values_must_be_strings(self, value):
        with pytest.raises(ValidationError):
            WorkflowConfig(name="test", steps=[_minimal_step("train")], annotations={"key": value})

    def test_no_role_or_resource_field_or_networks_alias(self):
        with pytest.raises(ValidationError, match="Extra inputs"):
            ResourceConfig(networks=["net"])
        with pytest.raises(ValidationError, match="Extra inputs"):
            ResourceConfig(annotations={"key": "value"})
        role = {**_minimal_step("worker"), "annotations": {"key": "value"}}
        with pytest.raises(ValidationError, match="Extra inputs"):
            WorkflowConfig(name="test", steps=[{"name": "train", "roles": [role]}])

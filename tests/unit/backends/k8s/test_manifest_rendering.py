"""Tests for Jinja2 template rendering of Argo/JobSet manifests."""

import warnings

import pytest
import yaml

from seekr_chain.backends.k8s import jobset, render
from seekr_chain.backends.k8s.job_info import get_job_info
from seekr_chain.backends.k8s.jobset import _DEFAULT_INIT_IMAGE, build_jobset_context
from seekr_chain.config import GPUType, WorkflowConfig
from seekr_chain.user_config import UserConfig

DATASTORE_ROOT = "s3://test-bucket/seekr-chain/"


def _minimal_config(**kwargs) -> WorkflowConfig:
    defaults = {
        "name": "test-job",
        "steps": [
            {
                "name": "train",
                "image": "pytorch:2.0",
                "script": "echo hello",
                "resources": {
                    "cpus_per_node": "4",
                    "mem_per_node": "8Gi",
                    "ephemeral_storage_per_node": "10Gi",
                },
            }
        ],
    }
    defaults.update(kwargs)
    return WorkflowConfig(**defaults)


def _fake_job_info():
    return get_job_info("ab1234", datastore_root=DATASTORE_ROOT)


class TestJobsetTemplateRendering:
    def test_devices_render_alongside_gpus_without_privilege(self, tmp_path):
        config = _minimal_config()
        config.steps[0].resources.gpus_per_node = 8
        config.steps[0].resources.gpu_type = GPUType.amd
        config.steps[0].resources.devices = {"rdma/hca_shared_devices_a": 1}
        config.steps[0].resources.security.capabilities = ["IPC_LOCK"]
        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=_fake_job_info(),
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )
        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        pod = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main = pod["containers"][0]
        assert main["securityContext"]["privileged"] is False
        assert main["securityContext"]["capabilities"] == {"add": ["IPC_LOCK"]}
        for init in pod["initContainers"]:
            assert "capabilities" not in init.get("securityContext", {})
        for sidecar in pod["containers"][1:]:
            assert "capabilities" not in sidecar.get("securityContext", {})
        assert main["resources"]["requests"] == main["resources"]["limits"]
        assert main["resources"]["limits"] == {
            "cpu": 4,
            "memory": "8Gi",
            "ephemeral-storage": "10Gi",
            "amd.com/gpu": 8,
            "rdma/hca_shared_devices_a": 1,
        }
        assert "rdma/hca_shared_devices_a" not in pod["initContainers"][0].get("resources", {}).get("limits", {})

    def test_uses_configured_step_service_account(self, tmp_path):
        config = _minimal_config()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=_fake_job_info(),
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
            step_service_account="workflow-runner",
        )

        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))

        assert (
            manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["serviceAccountName"]
            == "workflow-runner"
        )

    def test_omits_service_account_by_default(self, tmp_path):
        config = _minimal_config()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=_fake_job_info(),
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))

        assert "serviceAccountName" not in manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]

    def test_workflow_and_step_labels_propagate_to_jobset_and_pods(self, tmp_path):
        config = _minimal_config(
            labels={"team.example.com/project": "workflow", "seekr-chain/user": "alice"},
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "labels": {"team.example.com/project": "step", "cost-center": "ml"},
                }
            ],
        )

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=_fake_job_info(),
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )
        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        pod_labels = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["metadata"]["labels"]

        assert manifest["metadata"]["labels"]["team.example.com/project"] == "step"
        assert pod_labels["team.example.com/project"] == "step"
        assert pod_labels["cost-center"] == "ml"
        assert pod_labels["seekr-chain/user"] == "alice"

    def test_renders_valid_yaml(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        js_name, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        assert manifest is not None
        assert manifest["apiVersion"] == "jobset.x-k8s.io/v1alpha2"
        assert manifest["kind"] == "JobSet"

    def test_jobset_name(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        js_name, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        assert js_name == "ab1234-train-js"
        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)
        assert manifest["metadata"]["name"] == "ab1234-train-js"

    def test_single_replicated_job(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        jobs = manifest["spec"]["replicatedJobs"]
        assert len(jobs) == 1
        assert jobs[0]["replicas"] == 1
        assert jobs[0]["name"] == "main"

    def test_single_role_master_addr_matches_replicated_job_name(self, tmp_path):
        """MASTER_ADDR's DNS segment must be the same string as the replicatedJob's
        name — JobSet derives pod DNS from replicatedJobs[].name
        (<jobset>-<replicatedJob>-<jobIndex>-<podIndex>.<subdomain>), so if the two
        drift apart (as happened when the replicatedJob name was templated
        independently of the role name used to build MASTER_ADDR), single-role
        multi-node pods get a MASTER_ADDR nobody can resolve.
        """
        config = _minimal_config()
        job_info = _fake_job_info()
        js_name = "ab1234-train-js"

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        replicated_job_name = manifest["spec"]["replicatedJobs"][0]["name"]
        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main_container = next(c for c in pod_spec["containers"] if c["name"] == "main")
        master_addr = next(e for e in main_container["env"] if e["name"] == "MASTER_ADDR")["value"]

        assert master_addr == f"{js_name}-{replicated_job_name}-0-0.{js_name}"

    def test_init_containers_present(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        init_containers = pod_spec["initContainers"]
        assert [c["name"] for c in init_containers] == ["chain-init"]
        assert init_containers[0]["image"] == _DEFAULT_INIT_IMAGE

    def test_init_container_relaxes_permissions_for_non_root_main(self, tmp_path):
        """The init container must make /seekr-chain and /seekr-chain/workspace writable
        for the main container, which may run as a non-root UID. Without this, the
        entrypoint can't create logs.txt / .hb / etc. and user scripts can't write to
        their workingDir.
        """
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        init_script = "\n".join(pod_spec["initContainers"][0]["args"])

        assert "chmod a+rwx /seekr-chain" in init_script, (
            "init container must chmod /seekr-chain itself so the entrypoint (running as "
            "the main container's UID) can create logs.txt and heartbeat/shutdown files"
        )
        assert "chmod -R a+rwX /seekr-chain/workspace" in init_script, (
            "init container must chmod /seekr-chain/workspace so user scripts can write to their workingDir"
        )
        assert "mkdir -p /seekr-chain/workspace" in init_script, (
            "init container must ensure /seekr-chain/workspace exists (assets.tar.gz only "
            "contains it when config.code is set)"
        )

    def test_image_mode_init_container_injects_busybox(self, tmp_path):
        """Image-mode pods must keep getting busybox injected at /seekr-chain/bin
        so user images don't need to ship a shell or POSIX tools. Regression
        guard against the nix-mode shell-injection skip.
        """
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )
        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        pod = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]
        script = "\n".join(pod["spec"]["initContainers"][0]["args"])

        assert "cp /bin/busybox /seekr-chain/busybox" in script
        assert "ln -sf /seekr-chain/busybox /seekr-chain/bin/sh" in script
        assert "ln -sf /seekr-chain/busybox /seekr-chain/bin/awk" in script
        # Main runs under the injected shell (image may have nothing usable).
        main = next(c for c in pod["spec"]["containers"] if c["name"] == "main")
        assert main["command"] == ["/seekr-chain/bin/sh", "-c"]

    def test_init_container_has_required_env(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        init_container = pod_spec["initContainers"][0]
        env_names = [e["name"] for e in init_container.get("env", [])]

        assert "AWS_ACCESS_KEY_ID" in env_names
        assert "AWS_SECRET_ACCESS_KEY" in env_names
        assert "AWS_REGION" in env_names
        assert "S3_ENDPOINT_URL" in env_names
        assert "NODE_RANK" in env_names
        assert "SEEKR_CHAIN_POD_INSTANCE_ID" in env_names
        assert "RESTART_ATTEMPT" in env_names

    def test_main_and_sidecar_containers(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        containers = {container["name"]: container for container in pod_spec["containers"]}

        assert containers["main"]["args"] == ["exec /seekr-chain/resources/chain-entrypoint.sh"]
        assert containers["main"]["lifecycle"]["preStop"]["exec"]["command"] == [
            "sh",
            "-c",
            "touch /seekr-chain/.shutdown; kill -TERM 1 || true; while [ ! -f /seekr-chain/.logs_flushed ]; do sleep 1; done",
        ]
        assert containers["log-sidecar"]["lifecycle"]["preStop"]["exec"]["command"] == [
            "sh",
            "-c",
            "while [ ! -f /seekr-chain/.logs_flushed ]; do sleep 1; done",
        ]

    def test_env_vars_present(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[
                {"name": "MY_SECRET", "valueFrom": {"secretKeyRef": {"name": "ab1234", "key": "MY_SECRET"}}}
            ],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main_container = next(c for c in pod_spec["containers"] if c["name"] == "main")
        env_names = [e["name"] for e in main_container["env"]]

        assert "NODE_RANK" in env_names
        assert "NNODES" in env_names
        assert "MASTER_ADDR" in env_names
        assert "MY_SECRET" in env_names

    def test_cluster_secret_ref_points_at_cluster_secret(self, tmp_path):
        """SecretRefSource entries must reference the original secret, not the workflow secret."""
        config = _minimal_config()
        job_info = _fake_job_info()

        # Simulate what _create_workflow_secrets produces for a SecretRefSource entry
        cluster_secret_ref = {
            "name": "API_TOKEN",
            "valueFrom": {"secretKeyRef": {"name": "my-cluster-secret", "key": "token"}},
        }

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[cluster_secret_ref],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main_container = next(c for c in pod_spec["containers"] if c["name"] == "main")

        api_token_env = next(e for e in main_container["env"] if e["name"] == "API_TOKEN")
        secret_ref = api_token_env["valueFrom"]["secretKeyRef"]

        # Must point at the cluster secret, not the per-workflow secret
        assert secret_ref["name"] == "my-cluster-secret"
        assert secret_ref["key"] == "token"

    def test_no_success_policy_by_default(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        assert "successPolicy" not in manifest["spec"]

    def test_network_config(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        network = manifest["spec"]["network"]
        assert network["enableDNSHostnames"] is True
        assert network["subdomain"] == "ab1234-train-js"

    def test_shm_size_present(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        shm_vol = next(v for v in pod_spec["volumes"] if v["name"] == "shm")
        # Default shm_size is not UNLIMITED, so sizeLimit should be present
        assert "sizeLimit" in shm_vol["emptyDir"]

    def test_interactive_uses_sleep_command(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=True,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main_container = next(c for c in pod_spec["containers"] if c["name"] == "main")
        assert "sleep" in main_container["args"][0]

    def test_host_network_defaults_false(self, tmp_path):
        """host_network defaults to false — no port conflicts on shared nodes."""
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        assert pod_spec["hostNetwork"] is False
        assert pod_spec["dnsPolicy"] == "ClusterFirst"

    def test_host_network_true_sets_dns_policy(self, tmp_path):
        """host_network: true must also switch dnsPolicy to ClusterFirstWithHostNet."""
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                        "host_network": True,
                    },
                }
            ]
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        assert pod_spec["hostNetwork"] is True
        assert pod_spec["dnsPolicy"] == "ClusterFirstWithHostNet"

    def test_no_scheduling_labels_by_default(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        labels = manifest["metadata"]["labels"]
        assert "kueue.x-k8s.io/queue-name" not in labels
        assert "kueue.x-k8s.io/priority-class" not in labels

    def test_scheduling_queue_label(self, tmp_path):
        config = _minimal_config(scheduling={"queue": "gpu-queue"})
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        labels = manifest["metadata"]["labels"]
        assert labels["kueue.x-k8s.io/queue-name"] == "gpu-queue"
        assert "kueue.x-k8s.io/priority-class" not in labels

    def test_scheduling_priority_label(self, tmp_path):
        config = _minimal_config(scheduling={"queue": "gpu-queue", "priority": "high"})
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        labels = manifest["metadata"]["labels"]
        assert labels["kueue.x-k8s.io/queue-name"] == "gpu-queue"
        assert labels["kueue.x-k8s.io/priority-class"] == "high"

    def test_privileged_bool_is_yaml_boolean(self, tmp_path):
        """Kubernetes rejects Python True/False — template must emit true/false."""
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main_container = next(c for c in pod_spec["containers"] if c["name"] == "main")
        privileged = main_container["securityContext"]["privileged"]
        # Must be a native Python bool (parsed from YAML true/false), not a string
        assert isinstance(privileged, bool)
        assert "capabilities" not in main_container["securityContext"]


class TestJobsetEnvAndConfig:
    def test_env_var_step_overrides_workflow(self, tmp_path):
        """Step-level env vars must override workflow-level vars with the same key."""
        config = _minimal_config(
            env={"MY_VAR": "workflow", "WORKFLOW_ONLY": "yes"},
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                    },
                    "env": {"MY_VAR": "step"},
                }
            ],
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        main_container = next(c for c in pod_spec["containers"] if c["name"] == "main")
        env = {e["name"]: e for e in main_container["env"]}

        # Step value wins for MY_VAR
        assert env["MY_VAR"]["value"] == "step"
        # Workflow-only var still present
        assert "WORKFLOW_ONLY" in env

    def test_name_truncation_when_step_name_too_long(self, tmp_path):
        """When the generated js_name would exceed 63 chars, it falls back to a short form."""
        long_step = "some-super-super-super-super-long-step-name"
        config = _minimal_config(
            name="some-long-workflow-name",
            steps=[
                {
                    "name": long_step,
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                    },
                }
            ],
        )
        job_info = _fake_job_info()

        js_name, _ = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="some-long-workflow-name",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        # Must be within Kubernetes 63-char limit for the full pod name
        assert len(js_name) <= 63
        # Should not be the naive concatenation (which would be too long)
        assert js_name != f"some-long-workflow-name-{long_step}-js"


class TestAffinityRendering:
    def _render(self, affinity_rules: list, tmp_path):
        config = _minimal_config(affinity=affinity_rules)
        job_info = _fake_job_info()
        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )
        rendered = render.render("jobset.yaml.j2", context)
        return yaml.safe_load(rendered)

    def _pod_template(self, manifest):
        return manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]

    def _affinity(self, manifest):
        return self._pod_template(manifest)["spec"]["affinity"]

    # ── Node affinity ──────────────────────────────────────────────────────────

    def test_node_attract_renders_in_operator(self, tmp_path):
        manifest = self._render([{"type": "NODE", "direction": "ATTRACT", "hostnames": ["gpu-node-01"]}], tmp_path)
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {"key": "kubernetes.io/hostname", "operator": "In", "values": ["gpu-node-01"]}
                            ]
                        }
                    ]
                }
            }
        }

    def test_node_repel_hostnames_renders_not_in(self, tmp_path):
        manifest = self._render(
            [{"type": "NODE", "direction": "REPEL", "hostnames": ["bad-node", "flaky-node"]}], tmp_path
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {"key": "kubernetes.io/hostname", "operator": "NotIn", "values": ["bad-node"]},
                                {"key": "kubernetes.io/hostname", "operator": "NotIn", "values": ["flaky-node"]},
                            ]
                        }
                    ]
                }
            }
        }

    def test_node_attract_labels_renders_in(self, tmp_path):
        manifest = self._render([{"type": "NODE", "direction": "ATTRACT", "labels": {"gpu-type": ["a100"]}}], tmp_path)
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": "gpu-type", "operator": "In", "values": ["a100"]}]}
                    ]
                }
            }
        }

    def test_node_attract_labels_multiple_values(self, tmp_path):
        manifest = self._render(
            [{"type": "NODE", "direction": "ATTRACT", "labels": {"gpu-type": ["a100", "h100"]}}], tmp_path
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": "gpu-type", "operator": "In", "values": ["a100", "h100"]}]}
                    ]
                }
            }
        }

    def test_node_repel_labels_multiple_values(self, tmp_path):
        manifest = self._render(
            [{"type": "NODE", "direction": "REPEL", "labels": {"gpu-type": ["a100", "h100"]}}], tmp_path
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": "gpu-type", "operator": "NotIn", "values": ["a100", "h100"]}]}
                    ]
                }
            }
        }

    def test_node_repel_labels_renders_not_in(self, tmp_path):
        manifest = self._render([{"type": "NODE", "direction": "REPEL", "labels": {"reserved": ["true"]}}], tmp_path)
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": "reserved", "operator": "NotIn", "values": ["true"]}]}
                    ]
                }
            }
        }

    def test_node_required_uses_required_block(self, tmp_path):
        manifest = self._render(
            [{"type": "NODE", "direction": "ATTRACT", "hostnames": ["n1"], "required": True}], tmp_path
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": ["n1"]}]}
                    ]
                }
            }
        }

    def test_node_soft_uses_preferred_block(self, tmp_path):
        manifest = self._render(
            [{"type": "NODE", "direction": "ATTRACT", "hostnames": ["n1"], "required": False}], tmp_path
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 1,
                        "preference": {
                            "matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": ["n1"]}]
                        },
                    }
                ]
            }
        }

    def test_node_hostnames_and_labels_combined(self, tmp_path):
        manifest = self._render(
            [{"type": "NODE", "direction": "ATTRACT", "hostnames": ["n1"], "labels": {"zone": ["us-east-1a"]}}],
            tmp_path,
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {"key": "kubernetes.io/hostname", "operator": "In", "values": ["n1"]},
                                {"key": "zone", "operator": "In", "values": ["us-east-1a"]},
                            ]
                        }
                    ]
                }
            }
        }

    # ── Pod affinity ───────────────────────────────────────────────────────────

    def test_pod_attract_soft_preferred(self, tmp_path):
        manifest = self._render([{"type": "POD", "direction": "ATTRACT", "group": "exp", "required": False}], tmp_path)
        assert self._affinity(manifest) == {
            "podAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "podAffinityTerm": {
                            "labelSelector": {"matchLabels": {"seekr-chain/pg.exp": "true"}},
                            "topologyKey": "kubernetes.io/hostname",
                        },
                    }
                ]
            }
        }

    def test_pod_attract_hard_required(self, tmp_path):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            manifest = self._render(
                [{"type": "POD", "direction": "ATTRACT", "group": "exp", "required": True}], tmp_path
            )
        assert self._affinity(manifest) == {
            "podAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {"matchLabels": {"seekr-chain/pg.exp": "true"}},
                        "topologyKey": "kubernetes.io/hostname",
                    }
                ]
            }
        }

    def test_pod_repel_soft_preferred(self, tmp_path):
        manifest = self._render([{"type": "POD", "direction": "REPEL", "group": "exp", "required": False}], tmp_path)
        assert self._affinity(manifest) == {
            "podAntiAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "podAffinityTerm": {
                            "labelSelector": {"matchLabels": {"seekr-chain/pg.exp": "true"}},
                            "topologyKey": "kubernetes.io/hostname",
                        },
                    }
                ]
            }
        }

    def test_pod_repel_hard_required(self, tmp_path):
        manifest = self._render([{"type": "POD", "direction": "REPEL", "group": "exp", "required": True}], tmp_path)
        assert self._affinity(manifest) == {
            "podAntiAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {"matchLabels": {"seekr-chain/pg.exp": "true"}},
                        "topologyKey": "kubernetes.io/hostname",
                    }
                ]
            }
        }

    def test_pod_attract_emits_pg_label(self, tmp_path):
        manifest = self._render([{"type": "POD", "direction": "ATTRACT", "group": "my-exp"}], tmp_path)
        labels = self._pod_template(manifest)["metadata"]["labels"]
        assert labels["seekr-chain/pg.my-exp"] == "true"

    def test_pod_repel_emits_no_label(self, tmp_path):
        manifest = self._render([{"type": "POD", "direction": "REPEL", "group": "other"}], tmp_path)
        labels = self._pod_template(manifest)["metadata"]["labels"]
        assert not any(k.startswith("seekr-chain/pg.") for k in labels)

    def test_multiple_attract_groups_emit_multiple_labels(self, tmp_path):
        manifest = self._render(
            [
                {"type": "POD", "direction": "ATTRACT", "group": "group-a"},
                {"type": "POD", "direction": "ATTRACT", "group": "group-b"},
            ],
            tmp_path,
        )
        labels = self._pod_template(manifest)["metadata"]["labels"]
        assert labels["seekr-chain/pg.group-a"] == "true"
        assert labels["seekr-chain/pg.group-b"] == "true"

    def test_pod_affinity_selector_uses_pg_label_key(self, tmp_path):
        manifest = self._render([{"type": "POD", "direction": "ATTRACT", "group": "my-exp"}], tmp_path)
        assert self._affinity(manifest) == {
            "podAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "podAffinityTerm": {
                            "labelSelector": {"matchLabels": {"seekr-chain/pg.my-exp": "true"}},
                            "topologyKey": "kubernetes.io/hostname",
                        },
                    }
                ]
            }
        }

    def test_attract_required_warns(self, tmp_path):
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self._render([{"type": "POD", "direction": "ATTRACT", "group": "exp", "required": True}], tmp_path)
        assert any(issubclass(w.category, UserWarning) for w in caught)

    # ── Mixed / structural ─────────────────────────────────────────────────────

    def test_node_and_pod_rules_coexist(self, tmp_path):
        manifest = self._render(
            [
                {"type": "NODE", "direction": "ATTRACT", "hostnames": ["gpu-node-01"]},
                {"type": "POD", "direction": "ATTRACT", "group": "exp"},
            ],
            tmp_path,
        )
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {"key": "kubernetes.io/hostname", "operator": "In", "values": ["gpu-node-01"]}
                            ]
                        }
                    ]
                }
            },
            "podAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "podAffinityTerm": {
                            "labelSelector": {"matchLabels": {"seekr-chain/pg.exp": "true"}},
                            "topologyKey": "kubernetes.io/hostname",
                        },
                    }
                ]
            },
        }

    def test_no_affinity_no_block(self, tmp_path):
        manifest = self._render([], tmp_path)
        pod_spec = self._pod_template(manifest)["spec"]
        assert "affinity" not in pod_spec

    def test_backward_compat_old_dict_coercion(self, tmp_path):
        # Old dict format should produce the same rendered YAML as the new list format
        old_format = self._render(
            {"nodes": {"include_hostnames": ["gpu-node-01"]}},  # type: ignore[arg-type]
            tmp_path,
        )
        new_format = self._render([{"type": "NODE", "direction": "ATTRACT", "hostnames": ["gpu-node-01"]}], tmp_path)
        old_aff = old_format["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["affinity"]
        new_aff = new_format["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["affinity"]
        assert old_aff == new_aff

    def test_all_rules_together_valid_yaml(self, tmp_path):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            manifest = self._render(
                [
                    {"type": "NODE", "direction": "ATTRACT", "labels": {"gpu-type": ["a100"]}, "required": True},
                    {"type": "NODE", "direction": "REPEL", "hostnames": ["flaky-node"], "required": False},
                    {"type": "POD", "direction": "ATTRACT", "group": "exp-42", "required": False},
                    {"type": "POD", "direction": "REPEL", "group": "inference-prod", "required": True},
                ],
                tmp_path,
            )
        assert manifest["apiVersion"] == "jobset.x-k8s.io/v1alpha2"
        assert self._affinity(manifest) == {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {"matchExpressions": [{"key": "gpu-type", "operator": "In", "values": ["a100"]}]}
                    ]
                },
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 1,
                        "preference": {
                            "matchExpressions": [
                                {"key": "kubernetes.io/hostname", "operator": "NotIn", "values": ["flaky-node"]}
                            ]
                        },
                    }
                ],
            },
            "podAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "podAffinityTerm": {
                            "labelSelector": {"matchLabels": {"seekr-chain/pg.exp-42": "true"}},
                            "topologyKey": "kubernetes.io/hostname",
                        },
                    }
                ]
            },
            "podAntiAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {"matchLabels": {"seekr-chain/pg.inference-prod": "true"}},
                        "topologyKey": "kubernetes.io/hostname",
                    }
                ]
            },
        }

    def test_failure_policy_renders_rules(self, tmp_path):
        """failure_policy.rules should render with action and targetReplicatedJobs."""
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                    },
                    "failure_policy": {
                        "max_restarts": 3,
                        "rules": [
                            {"action": "FAIL_JOB_SET"},
                        ],
                    },
                }
            ]
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        fp = manifest["spec"]["failurePolicy"]
        assert fp["maxRestarts"] == 3
        assert len(fp["rules"]) == 1
        assert fp["rules"][0]["action"] == "FailJobSet"

    def test_failure_policy_rules_with_target_roles(self, tmp_path):
        """Multi-role failure_policy rules should render targetReplicatedJobs."""
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "roles": [
                        {
                            "name": "trainer",
                            "image": "pytorch:2.0",
                            "script": "echo hello",
                            "resources": {
                                "cpus_per_node": "4",
                                "mem_per_node": "8Gi",
                                "ephemeral_storage_per_node": "10Gi",
                            },
                        },
                        {
                            "name": "evaluator",
                            "image": "pytorch:2.0",
                            "script": "echo eval",
                            "resources": {
                                "cpus_per_node": "4",
                                "mem_per_node": "8Gi",
                                "ephemeral_storage_per_node": "10Gi",
                            },
                        },
                    ],
                    "failure_policy": {
                        "max_restarts": 2,
                        "rules": [
                            {"action": "FAIL_JOB_SET", "target_roles": ["trainer"]},
                            {"action": "RESTART_JOB_SET", "target_roles": ["evaluator"]},
                        ],
                    },
                }
            ]
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        fp = manifest["spec"]["failurePolicy"]
        assert fp["maxRestarts"] == 2
        assert len(fp["rules"]) == 2
        assert fp["rules"][0]["action"] == "FailJobSet"
        assert fp["rules"][0]["targetReplicatedJobs"] == ["trainer"]
        assert fp["rules"][1]["action"] == "RestartJobSet"
        assert fp["rules"][1]["targetReplicatedJobs"] == ["evaluator"]

    def test_failure_policy_no_rules_by_default(self, tmp_path):
        """Without rules, only maxRestarts should be rendered."""
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                    },
                    "failure_policy": {
                        "max_restarts": 5,
                    },
                }
            ]
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        fp = manifest["spec"]["failurePolicy"]
        assert fp["maxRestarts"] == 5
        assert "rules" not in fp

    def test_on_exit_codes_rule_renders_pod_and_jobset_failure_policy(self, tmp_path):
        """A FAIL_JOB_SET + on_exit_codes rule renders a Job podFailurePolicy and a
        JobSet FailJobSet rule (ordered before any plain rule)."""
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                    },
                    "failure_policy": {
                        "max_restarts": 3,
                        "rules": [
                            {"action": "RESTART_JOB_SET"},
                            {"action": "FAIL_JOB_SET", "on_exit_codes": [43, 42]},
                        ],
                    },
                }
            ]
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        fp = manifest["spec"]["failurePolicy"]
        assert fp["rules"][0] == {"action": "FailJobSet", "onJobFailureReasons": ["PodFailurePolicy"]}
        assert fp["rules"][1]["action"] == "RestartJobSet"

        replicated_job = manifest["spec"]["replicatedJobs"][0]
        # JobSet needs a non-empty replicatedJob name to attach the
        # replicatedjob-name label to child Jobs; without it, FailJobSet
        # rules never match a failed Job (see jobset.py:_build_role_context).
        assert replicated_job["name"] == "main"
        pod_labels = replicated_job["template"]["spec"]["template"]["metadata"]["labels"]
        assert pod_labels["seekr-chain/role"] == "main"

        pod_spec = replicated_job["template"]["spec"]
        assert pod_spec["podFailurePolicy"] == {
            "rules": [
                {
                    "action": "FailJob",
                    "onExitCodes": {"containerName": "main", "operator": "In", "values": [42, 43]},
                }
            ]
        }

    def test_on_exit_codes_rule_with_target_roles_scopes_pod_failure_policy(self, tmp_path):
        """target_roles on an exit-code rule scopes podFailurePolicy to that role's Job only."""
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "roles": [
                        {
                            "name": "trainer",
                            "image": "pytorch:2.0",
                            "script": "echo hello",
                            "resources": {
                                "cpus_per_node": "4",
                                "mem_per_node": "8Gi",
                                "ephemeral_storage_per_node": "10Gi",
                            },
                        },
                        {
                            "name": "evaluator",
                            "image": "pytorch:2.0",
                            "script": "echo eval",
                            "resources": {
                                "cpus_per_node": "4",
                                "mem_per_node": "8Gi",
                                "ephemeral_storage_per_node": "10Gi",
                            },
                        },
                    ],
                    "failure_policy": {
                        "max_restarts": 3,
                        "rules": [
                            {"action": "FAIL_JOB_SET", "on_exit_codes": [42], "target_roles": ["trainer"]},
                        ],
                    },
                }
            ]
        )
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        rendered = render.render("jobset.yaml.j2", context)
        manifest = yaml.safe_load(rendered)

        fp = manifest["spec"]["failurePolicy"]
        assert fp["rules"][0] == {
            "action": "FailJobSet",
            "onJobFailureReasons": ["PodFailurePolicy"],
            "targetReplicatedJobs": ["trainer"],
        }

        jobs_by_name = {job["name"]: job for job in manifest["spec"]["replicatedJobs"]}
        assert "podFailurePolicy" in jobs_by_name["trainer"]["template"]["spec"]
        assert "podFailurePolicy" not in jobs_by_name["evaluator"]["template"]["spec"]


class TestS3SecretNameRendering:
    """`s3_secret_name` controls which Secret S3-credential secretKeyRefs point at."""

    def _cred_ref_names(self, manifest):
        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        init_container = pod_spec["initContainers"][0]
        log_sidecar = next(c for c in pod_spec["containers"] if c["name"] == "log-sidecar")
        init_env = {e["name"]: e for e in init_container["env"]}
        sidecar_env = {e["name"]: e for e in log_sidecar["env"]}
        return init_env, sidecar_env

    def test_defaults_cred_refs_to_workflow_name_when_s3_secret_name_omitted(self, tmp_path):
        """Regression: omitting s3_secret_name must keep pointing creds at the per-workflow Secret."""
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )

        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        init_env, sidecar_env = self._cred_ref_names(manifest)

        assert init_env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "ab1234"
        assert sidecar_env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "ab1234"
        assert sidecar_env["AWS_SECRET_ACCESS_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "ab1234"

    def test_points_cred_refs_at_external_secret_when_configured(self, tmp_path):
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
            s3_secret_name="external-creds",
        )

        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        init_env, sidecar_env = self._cred_ref_names(manifest)

        assert init_env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "external-creds"
        assert sidecar_env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"]["name"] == "external-creds"
        assert sidecar_env["AWS_SECRET_ACCESS_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "external-creds"

    def test_workflow_id_env_var_stays_workflow_name_even_with_external_secret(self, tmp_path):
        """SEEKR_CHAIN_WORKFLOW_ID is an identifier, not a credential ref — must not be redirected."""
        config = _minimal_config()
        job_info = _fake_job_info()

        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
            s3_secret_name="external-creds",
        )

        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        _, sidecar_env = self._cred_ref_names(manifest)

        assert sidecar_env["SEEKR_CHAIN_WORKFLOW_ID"]["value"] == "ab1234"


class TestDatastoreEndpointAndRegionRendering:
    """`datastore_endpoint_url`/`datastore_region` inject plain S3 connection
    values into pods, overriding the optional secretKeyRef when set."""

    def _envs(self, config, tmp_path):
        job_info = _fake_job_info()
        _, context = build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=job_info,
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )
        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        pod_spec = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]
        init_container = pod_spec["initContainers"][0]
        main = next(c for c in pod_spec["containers"] if c["name"] == "main")
        log_sidecar = next(c for c in pod_spec["containers"] if c["name"] == "log-sidecar")
        return (
            {e["name"]: e for e in init_container["env"]},
            {e["name"]: e for e in main["env"]},
            {e["name"]: e for e in log_sidecar["env"]},
            main["env"],
        )

    def test_injects_plain_values_when_endpoint_and_region_set(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            jobset,
            "_user_config",
            UserConfig(datastore_endpoint_url="https://s3.example.com", datastore_region="us-chicago-1"),
        )
        init_env, main_env, sidecar_env, _ = self._envs(_minimal_config(), tmp_path)

        assert init_env["S3_ENDPOINT_URL"] == {"name": "S3_ENDPOINT_URL", "value": "https://s3.example.com"}
        assert init_env["AWS_REGION"] == {"name": "AWS_REGION", "value": "us-chicago-1"}
        assert sidecar_env["FB_S3_ENDPOINT"] == {"name": "FB_S3_ENDPOINT", "value": "https://s3.example.com"}
        assert main_env["S3_ENDPOINT_URL"] == {"name": "S3_ENDPOINT_URL", "value": "https://s3.example.com"}
        assert main_env["AWS_REGION"] == {"name": "AWS_REGION", "value": "us-chicago-1"}

    def test_log_sidecar_has_no_aws_region(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            jobset,
            "_user_config",
            UserConfig(datastore_endpoint_url="https://s3.example.com", datastore_region="us-chicago-1"),
        )
        _, _, sidecar_env, _ = self._envs(_minimal_config(), tmp_path)

        assert "AWS_REGION" not in sidecar_env

    def test_falls_back_to_optional_secret_refs_when_unset(self, monkeypatch, tmp_path):
        monkeypatch.setattr(jobset, "_user_config", UserConfig())
        init_env, main_env, sidecar_env, _ = self._envs(_minimal_config(), tmp_path)

        assert init_env["S3_ENDPOINT_URL"] == {
            "name": "S3_ENDPOINT_URL",
            "valueFrom": {"secretKeyRef": {"name": "ab1234", "key": "S3_ENDPOINT_URL", "optional": True}},
        }
        assert init_env["AWS_REGION"] == {
            "name": "AWS_REGION",
            "valueFrom": {"secretKeyRef": {"name": "ab1234", "key": "AWS_REGION", "optional": True}},
        }
        assert sidecar_env["FB_S3_ENDPOINT"] == {
            "name": "FB_S3_ENDPOINT",
            "valueFrom": {"secretKeyRef": {"name": "ab1234", "key": "FB_S3_ENDPOINT", "optional": True}},
        }
        assert "S3_ENDPOINT_URL" not in main_env
        assert "AWS_REGION" not in main_env

    def test_user_step_env_suppresses_config_injection_in_main(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            jobset,
            "_user_config",
            UserConfig(datastore_endpoint_url="https://s3.example.com", datastore_region="us-chicago-1"),
        )
        config = _minimal_config(
            steps=[
                {
                    "name": "train",
                    "image": "pytorch:2.0",
                    "script": "echo hello",
                    "resources": {
                        "cpus_per_node": "4",
                        "mem_per_node": "8Gi",
                        "ephemeral_storage_per_node": "10Gi",
                    },
                    "env": {"S3_ENDPOINT_URL": "user-endpoint"},
                }
            ]
        )
        _, _, _, main_env_list = self._envs(config, tmp_path)

        s3_entries = [e for e in main_env_list if e["name"] == "S3_ENDPOINT_URL"]
        assert s3_entries == [{"name": "S3_ENDPOINT_URL", "value": "user-endpoint"}]


@pytest.mark.parametrize("multi_role", [False, True])
@pytest.mark.parametrize("annotations", [None, {}, {"example.com/inherited": "workflow", "override": "old"}])
def test_annotations_merge_and_worker_only(tmp_path, multi_role, annotations):
    step_annotations = {
        "override": "step",
        "k8s.v1.cni.cncf.io/networks": ",".join(f"infra/rdma-rail-{i}" for i in range(8)),
        "json": '{"key": [true, null, 12]}',
        "multiline": "first\nsecond: line\n",
        "boolean": "true",
        "null": "null",
        "number": "123",
        "long": "x" * 100,
        "empty": "",
    }
    roles = [{"name": name, "image": "ubuntu", "script": "true"} for name in ("trainer", "evaluator")]
    step = {"name": "train", "roles": roles} if multi_role else {**roles[0], "name": "train"}
    step["annotations"] = step_annotations
    config = _minimal_config(annotations=annotations, steps=[step])
    _, context = build_jobset_context(
        workflow_config=config,
        step_index=0,
        job_info=_fake_job_info(),
        workflow_name="ab1234",
        workflow_secrets=[],
        interactive=False,
        assets_path=tmp_path / "assets",
    )
    manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
    assert "annotations" not in manifest["metadata"]
    for job in manifest["spec"]["replicatedJobs"]:
        assert "annotations" not in job.get("metadata", {})
        assert "annotations" not in job["template"].get("metadata", {})
        pod = job["template"]["spec"]["template"]
        assert pod["metadata"]["annotations"] == {**(annotations or {}), **step_annotations}
        # Exact equivalent of the old list | join(",") rendering.
        assert pod["metadata"]["annotations"]["k8s.v1.cni.cncf.io/networks"] == ",".join(
            [f"infra/rdma-rail-{i}" for i in range(8)]
        )
        assert pod["spec"]["hostNetwork"] is False


@pytest.mark.parametrize("annotations", [None, {}, {"key": "workflow"}])
@pytest.mark.parametrize("step_annotations", [None, {}])
def test_annotations_inheritance_and_empty_rendering(tmp_path, annotations, step_annotations):
    config = _minimal_config(annotations=annotations)
    config.steps[0].annotations = step_annotations
    _, context = build_jobset_context(
        workflow_config=config,
        step_index=0,
        job_info=_fake_job_info(),
        workflow_name="ab1234",
        workflow_secrets=[],
        interactive=False,
        assets_path=tmp_path / "assets",
    )
    manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
    pod = manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]
    assert pod["metadata"].get("annotations", {}) == (annotations or {})
    if not annotations:
        assert "annotations" not in pod["metadata"]


class TestGPUResourceRendering:
    @staticmethod
    def _workflow(resources):
        return _minimal_config(
            steps=[{"name": "run", "image": "ubuntu:24.04", "script": "echo hello", "resources": resources}],
        )

    @staticmethod
    def _render(config, tmp_path):
        _, context = jobset.build_jobset_context(
            workflow_config=config,
            step_index=0,
            job_info=_fake_job_info(),
            workflow_name="ab1234",
            workflow_secrets=[],
            interactive=False,
            assets_path=tmp_path / "assets",
        )
        manifest = yaml.safe_load(render.render("jobset.yaml.j2", context))
        return manifest["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]

    @pytest.mark.parametrize("legacy_count", [0, 4, 8])
    def test_legacy_gpu_count_wins_in_requests_limits_env_and_hostfile(self, tmp_path, legacy_count):
        with pytest.warns(UserWarning, match="matches gpu_type"):
            config = self._workflow(
                {
                    "gpu_type": "amd.com/gpu",
                    "gpus_per_node": legacy_count,
                    "devices": {"amd.com/gpu": 8, "rdma/hca_shared_devices_a": 1},
                }
            )

        # The retained device mapping must be ignored at render time without a second warning.
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            pod = self._render(config, tmp_path)
        main = next(c for c in pod["containers"] if c["name"] == "main")
        for kind in ("requests", "limits"):
            if legacy_count:
                assert main["resources"][kind]["amd.com/gpu"] == legacy_count
            else:
                assert "amd.com/gpu" not in main["resources"][kind]
            assert main["resources"][kind]["rdma/hca_shared_devices_a"] == 1
        assert next(e["value"] for e in main["env"] if e["name"] == "GPUS_PER_NODE") == str(legacy_count)
        hostfile = (tmp_path / "assets/step=run/role=main/hostfile").read_text()
        assert f"slots={legacy_count}\n" in hostfile

    def test_device_only_gpu_is_requested_without_changing_gpu_metadata(self, tmp_path):
        config = self._workflow({"devices": {"amd.com/gpu": 4, "rdma/hca_shared_devices_a": 1}})
        pod = self._render(config, tmp_path)
        main = next(c for c in pod["containers"] if c["name"] == "main")
        assert main["resources"]["requests"] == main["resources"]["limits"]
        assert main["resources"]["requests"]["amd.com/gpu"] == 4
        assert next(e["value"] for e in main["env"] if e["name"] == "GPUS_PER_NODE") == "0"
        assert "slots=0\n" in (tmp_path / "assets/step=run/role=main/hostfile").read_text()

    def test_other_gpu_device_is_not_a_collision(
        self,
    ):
        config = self._workflow({"gpu_type": "amd.com/gpu", "gpus_per_node": 2, "devices": {"nvidia.com/gpu": 4}})
        resources = jobset._get_step_resources(config.steps[0])
        assert resources["amd.com/gpu"] == 2
        assert resources["nvidia.com/gpu"] == 4

    @pytest.mark.parametrize("field", ["cpus_per_node", "mem_per_node", "ephemeral_storage_per_node"])
    @pytest.mark.parametrize(
        "legacy",
        [{}, {"gpu_type": "amd.com/gpu"}, {"gpus_per_node": 4}, {"gpu_type": "amd.com/gpu", "gpus_per_node": -1}],
    )
    def test_devices_do_not_enable_auto_sizing(self, monkeypatch, field, legacy):
        def unexpected_discovery():
            pytest.fail("AUTO must reject missing dedicated GPU configuration before querying the cluster")

        monkeypatch.setattr(jobset.k8s_utils, "get_node_resources_by_gpu", unexpected_discovery)
        config = self._workflow({field: "AUTO", "devices": {"nvidia.com/gpu": 4}, **legacy})
        with pytest.raises(ValueError, match="require gpu_type and a positive gpus_per_node"):
            jobset._get_step_resources(config.steps[0])

    @pytest.mark.parametrize("field", ["cpus_per_node", "mem_per_node"])
    def test_null_auto_alias_also_requires_dedicated_gpus(self, field):
        config = self._workflow({field: None, "devices": {"amd.com/gpu": 4}})
        with pytest.raises(ValueError, match="do not enable AUTO sizing"):
            jobset._get_step_resources(config.steps[0])

    def test_auto_uses_only_the_dedicated_gpu_count(self, monkeypatch):
        monkeypatch.setattr(
            jobset.k8s_utils,
            "get_node_resources_by_gpu",
            lambda: {GPUType.amd: {"cpu": 80, "memory": 8000, "ephemeral-storage": 16000, "gpu": 8}},
        )
        with pytest.warns(UserWarning, match="using gpus_per_node=2"):
            config = self._workflow(
                {
                    "gpu_type": "amd.com/gpu",
                    "gpus_per_node": 2,
                    "devices": {"amd.com/gpu": 8, "rdma/hca_shared_devices_a": 1},
                    "cpus_per_node": "AUTO",
                    "mem_per_node": "AUTO",
                    "ephemeral_storage_per_node": "AUTO",
                }
            )
        resources = jobset._get_step_resources(config.steps[0])
        assert resources == {
            "amd.com/gpu": 2,
            "rdma/hca_shared_devices_a": 1,
            "cpu": "19000m",
            "memory": 1900,
            "ephemeral-storage": 3200,
        }

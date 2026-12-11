"""Regression test for the --interactive flag not reaching the real submit path.

launch_k8s_workflow._package_assets used to hardcode interactive=False in its
create_jobset_manifest call, so `chain ... --interactive` always submitted a
normal (non-sleeping) job and attach() had nothing to attach to.
"""

from __future__ import annotations

import importlib
import json
import shutil
import tarfile
from pathlib import Path
from unittest.mock import MagicMock

from seekr_chain.config import WorkflowConfig
from seekr_chain.user_config import UserConfig

# seekr_chain.backends.k8s.__init__ does `from .launch_k8s_workflow import
# launch_k8s_workflow`, which overwrites the `launch_k8s_workflow` attribute
# on that package with the function -- so `import ...k8s.launch_k8s_workflow`
# (attribute-based under the hood) resolves to the function, not the module.
# import_module() reads straight from sys.modules and sidesteps that.
lkw_module = importlib.import_module("seekr_chain.backends.k8s.launch_k8s_workflow")
_package_assets = lkw_module._package_assets
_add_submitter_label = lkw_module._add_submitter_label
_build_controller_jobset = lkw_module._build_controller_jobset


def _make_config() -> WorkflowConfig:
    return WorkflowConfig(
        name="t",
        steps=[{"name": "a", "image": "ubuntu", "script": "echo hi"}],
    )


def test_submitter_label_uses_user_and_allows_workflow_override(monkeypatch):
    config = _make_config()
    monkeypatch.setenv("USER", "submitter")
    _add_submitter_label(config)
    assert config.labels["seekr-chain/user"] == "submitter"

    overridden = WorkflowConfig(
        name="t",
        labels={"seekr-chain/user": "service-account"},
        steps=[{"name": "a", "image": "ubuntu", "script": "echo hi"}],
    )
    _add_submitter_label(overridden)
    assert overridden.labels["seekr-chain/user"] == "service-account"


def test_package_assets_passes_interactive_through(monkeypatch, tmp_path):
    captured = {}

    def fake_create_jobset_manifest(**kwargs):
        captured.update(kwargs)
        return "js-name", "yaml: {}"

    monkeypatch.setattr(lkw_module, "create_jobset_manifest", fake_create_jobset_manifest)
    monkeypatch.setattr(lkw_module.remote_fs, "upload", lambda *a, **k: None)

    staging_dir = tmp_path / "staging"
    (staging_dir / "assets").mkdir(parents=True)

    _package_assets(
        config=_make_config(),
        args=None,
        job_info={"remote_assets_path": "s3://bucket/assets.tar.gz"},
        staging_dir=staging_dir,
        workflow_name="wf-1",
        workflow_secrets=[],
        interactive=True,
        s3_secret_name="external-creds",
    )

    assert captured["interactive"] is True
    assert captured["s3_secret_name"] == "external-creds"


def test_package_assets_writes_normalized_depends_on_to_dag_json(monkeypatch, tmp_path):
    monkeypatch.setattr(lkw_module, "create_jobset_manifest", lambda **kwargs: ("js-name", "yaml: {}"))
    monkeypatch.setattr(lkw_module.remote_fs, "upload", lambda *a, **k: None)

    staging_dir = tmp_path / "staging"
    (staging_dir / "assets").mkdir(parents=True)

    config = WorkflowConfig.model_validate(
        {
            "name": "t",
            "steps": [
                {"name": "a", "image": "ubuntu", "script": "echo a"},
                {
                    "name": "b",
                    "image": "ubuntu",
                    "script": "echo b",
                    "depends_on": [{"step": "a", "when": "ON_FAILURE"}],
                },
            ],
        }
    )

    lkw_module._package_assets(
        config=config,
        args=None,
        job_info={"remote_assets_path": "s3://bucket/assets.tar.gz"},
        staging_dir=staging_dir,
        workflow_name="wf-1",
        workflow_secrets=[],
        interactive=False,
    )

    dag = json.loads((staging_dir / "assets" / "dag.json").read_text())
    entries = {e["name"]: e for e in dag}
    assert entries["a"] == {"name": "a", "depends_on": [], "optional": False}
    assert entries["b"] == {
        "name": "b",
        "depends_on": [{"step": "a", "when": "ON_FAILURE", "on_exit_codes": None, "operator": "IN"}],
        "optional": False,
    }


def test_package_assets_includes_materialized_nix_workspace_for_builds(monkeypatch, tmp_path):
    captured = {}

    def fake_create_jobset_manifest(**kwargs):
        step_name = kwargs["workflow_config"].steps[kwargs["step_index"]].name
        return f"js-{step_name}", "yaml: {}"

    def fake_upload(src, dst):
        captured["dst"] = dst
        captured["src"] = tmp_path / "captured-assets.tar.gz"
        shutil.copyfile(src, captured["src"])

    monkeypatch.setattr(lkw_module, "create_jobset_manifest", fake_create_jobset_manifest)
    monkeypatch.setattr(lkw_module.remote_fs, "upload", fake_upload)

    staging_dir = tmp_path / "staging"
    (staging_dir / "assets").mkdir(parents=True)
    (staging_dir / "workspace").mkdir()
    (staging_dir / "workspace" / "main.py").write_text("print('hi')\n")

    materialized = staging_dir / "nix-workspaces" / "abc123" / "workspace"
    materialized.mkdir(parents=True)
    (materialized / "flake.nix").write_text("{}")

    cfg = WorkflowConfig.model_validate(
        {
            "name": "t",
            "code": {"path": str(tmp_path / "repo")},
            "steps": [
                {
                    "name": "nix-build-abc",
                    "image": "runner",
                    "script": "build",
                },
                {
                    "name": "train",
                    "nix": {"expression": "./"},
                    "script": "echo hi",
                    "depends_on": ["nix-build-abc"],
                },
            ],
        }
    )
    cfg.steps[1].nix._source_digest = "abc123"
    cfg.steps[1].nix._staged_source_dir = str(materialized)
    cfg.steps[1].nix._source_subdir = "nix-workspaces/abc123/workspace"

    _package_assets(
        config=cfg,
        args=None,
        job_info={"remote_assets_path": "s3://bucket/assets.tar.gz"},
        staging_dir=staging_dir,
        workflow_name="wf-1",
        workflow_secrets=[],
        interactive=False,
    )

    assert captured["dst"] == "s3://bucket/assets.tar.gz"
    with tarfile.open(captured["src"], "r:gz") as tar:
        names = set(tar.getnames())
    assert "workspace/main.py" in names
    assert "nix-workspaces/abc123/workspace/flake.nix" in names
    assert "assets/step=nix-build-abc/jobset.yaml" in names
    assert "assets/step=train/jobset.yaml" in names


class TestCodeStaging:
    """launch_k8s_workflow stages code once, before process_nix, so
    the general user workspace stays cheap (symlink tree) while nix-mode roles
    get a separate copied nix source tree.
    """

    def _mock_pipeline(self, monkeypatch, captured):
        monkeypatch.setattr(lkw_module, "_get_s3_creds", lambda: {})
        monkeypatch.setattr(lkw_module, "_resolve_datastore_root", lambda: None)
        monkeypatch.setattr(
            lkw_module,
            "_generate_job_info",
            lambda *a, **k: {"id": "job-1", "remote_assets_path": "s3://b/a", "s3_path": "s3://b"},
        )
        monkeypatch.setattr(lkw_module, "_create_workflow_secrets", lambda *a, **k: [])
        monkeypatch.setattr(lkw_module, "detect_service_account", lambda ns: "sa")
        monkeypatch.setattr(lkw_module, "_user_config", UserConfig())
        monkeypatch.setattr(lkw_module, "_package_assets", lambda **k: None)
        monkeypatch.setattr(lkw_module, "_create_secrets", lambda *a, **k: None)
        monkeypatch.setattr(lkw_module.ttl, "write_ttl_marker", lambda *a, **k: None)
        monkeypatch.setattr(lkw_module.ttl, "sweep_expired", lambda *a, **k: 0)
        monkeypatch.setattr(lkw_module, "_build_controller_jobset", lambda **k: {})
        # Direct __dict__ write, not monkeypatch.setattr: setattr's internal
        # getattr(target, name) to snapshot the old value would trigger the
        # real lazy construction (and load_kubeconfig()) before we overwrite it.
        lkw_module.kube.__dict__["custom_objects"] = MagicMock()
        monkeypatch.setattr("seekr_chain.backends.k8s.k8s_workflow.K8sWorkflow", lambda **k: MagicMock())

        def fake_process_nix(config, *, staged_code_dir=None, staging_dir=None):
            # staging_dir is torn down once launch_k8s_workflow returns, so
            # snapshot anything file-system-dependent here, while it's alive.
            captured["staged_code_dir"] = staged_code_dir
            if staged_code_dir is not None:
                entries = list(Path(staged_code_dir).iterdir())
                the_file = entries[0]
                captured["workspace_file_is_symlink"] = the_file.is_symlink()
            role = config.steps[0]
            if getattr(role, "nix", None) is not None:
                materialized = Path(staged_code_dir).parent / "materialized-nix-source"
                materialized.mkdir()
                (materialized / "flake.nix").write_text("{}")
                role.nix._source_digest = "abc123"
                role.nix._staged_source_dir = str(materialized)
                role.nix._source_subdir = "nix-workspaces/abc123/workspace"
                captured["nix_staged_source_dir"] = role.nix._staged_source_dir
                captured["nix_source_subdir"] = role.nix._source_subdir
            return config

        monkeypatch.setattr(lkw_module, "process_nix", fake_process_nix)

    def test_nix_roles_get_symlink_workspace_and_copied_nix_source(self, monkeypatch, tmp_path):
        code_dir = tmp_path / "code"
        code_dir.mkdir()
        (code_dir / "flake.nix").write_text("{}")
        (code_dir / "pyproject.toml").write_text("[project]\nname='t'\n")

        captured = {}
        self._mock_pipeline(monkeypatch, captured)

        config = WorkflowConfig(
            name="t",
            code={"path": str(code_dir)},
            steps=[
                {
                    "name": "a",
                    "nix": {"expression": "./", "include": ["flake.nix", "pyproject.toml"]},
                    "script": "echo",
                }
            ],
        )
        lkw_module.launch_k8s_workflow(config)

        assert captured["staged_code_dir"] is not None
        assert captured["workspace_file_is_symlink"] is True
        assert captured["nix_staged_source_dir"] is not None
        assert captured["nix_staged_source_dir"].endswith("materialized-nix-source")
        assert captured["nix_source_subdir"].startswith("nix-workspaces/")

    def test_image_only_config_gets_the_cheap_symlink_tree(self, monkeypatch, tmp_path):
        """process_nix ignores staged_code_dir when there are no nix
        roles, so it's harmless that it still receives a path — but that path
        must be the existing cheap symlink tree, not a new real-file copy."""
        code_dir = tmp_path / "code"
        code_dir.mkdir()
        (code_dir / "main.py").write_text("print()")

        captured = {}
        self._mock_pipeline(monkeypatch, captured)

        config = WorkflowConfig(
            name="t",
            code={"path": str(code_dir)},
            steps=[{"name": "a", "image": "ubuntu", "script": "echo"}],
        )
        lkw_module.launch_k8s_workflow(config)

        assert captured["staged_code_dir"] is not None
        assert captured["workspace_file_is_symlink"] is True

    def test_step_service_account_does_not_inherit_controller_account(self, monkeypatch):
        captured = {}
        self._mock_pipeline(monkeypatch, captured)
        monkeypatch.setattr(lkw_module, "_user_config", UserConfig(service_account="controller"))
        monkeypatch.setattr(lkw_module, "_package_assets", lambda **kwargs: captured.update(kwargs))

        lkw_module.launch_k8s_workflow(_make_config())

        assert captured["step_service_account"] is None

    def test_step_service_account_is_passed_to_step_manifests(self, monkeypatch):
        captured = {}
        self._mock_pipeline(monkeypatch, captured)
        monkeypatch.setattr(
            lkw_module,
            "_user_config",
            UserConfig(service_account="controller", step_service_account="workflow-runner"),
        )
        monkeypatch.setattr(lkw_module, "_package_assets", lambda **kwargs: captured.update(kwargs))

        lkw_module.launch_k8s_workflow(_make_config())

        assert captured["step_service_account"] == "workflow-runner"


class TestControllerJobsetStatusSyncSidecar:
    """The controller ships status.json to S3 itself via s5cmd — no sidecar
    is involved, and the controller container needs S3 credentials plus the
    destination path wired into its env."""

    def _build(self, workflow_secrets=None, s3_secret_name="wf-abc"):
        config = WorkflowConfig(
            name="t",
            steps=[{"name": "a", "image": "ubuntu", "script": "echo hi"}],
        )
        job_info = {
            "id": "wf-abc",
            "s3_path": "s3://bucket/jobs/wf/abc",
            "remote_assets_path": "s3://bucket/jobs/wf/abc/assets.tar.gz",
            "remote_status_path": "s3://bucket/jobs/wf/abc/status.json",
        }
        return lkw_module._build_controller_jobset(
            workflow_id="wf-abc",
            config=config,
            job_info=job_info,
            workflow_secrets=workflow_secrets or [],
            datastore_root="s3://bucket/",
            interactive=False,
            service_account="sa",
            s3_secret_name=s3_secret_name,
        )

    def test_controller_labels_propagate_but_annotations_do_not(self):
        config = WorkflowConfig(
            name="t",
            labels={"team.example.com/project": "alpha", "seekr-chain/user": "alice"},
            annotations={"example.com/worker-only": "workflow"},
            steps=[{"name": "a", "image": "ubuntu", "script": "echo hi"}],
        )
        jobset = _build_controller_jobset(
            workflow_id="wf-abc",
            config=config,
            job_info={
                "remote_assets_path": "s3://bucket/assets.tar.gz",
                "remote_status_path": "s3://bucket/status.json",
            },
            workflow_secrets=[],
            datastore_root="s3://bucket/",
            interactive=False,
            service_account="sa",
            s3_secret_name="wf-abc",
        )
        pod_labels = jobset["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["metadata"]["labels"]

        assert jobset["metadata"]["labels"]["team.example.com/project"] == "alpha"
        assert pod_labels["team.example.com/project"] == "alpha"
        assert pod_labels["seekr-chain/user"] == "alice"
        assert "example.com/worker-only" not in jobset["metadata"].get("annotations", {})
        job = jobset["spec"]["replicatedJobs"][0]
        assert "example.com/worker-only" not in job.get("metadata", {}).get("annotations", {})
        assert "example.com/worker-only" not in job["template"].get("metadata", {}).get("annotations", {})
        assert "example.com/worker-only" not in job["template"]["spec"]["template"]["metadata"].get("annotations", {})

    def test_controller_container_env_carries_s3_creds_and_remote_status_path(self):
        jobset = self._build()
        controller = jobset["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["containers"][0]
        env_by_name = {e["name"]: e for e in controller["env"]}

        assert env_by_name["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"] == {
            "name": "wf-abc",
            "key": "AWS_ACCESS_KEY_ID",
        }
        assert env_by_name["SEEKR_CHAIN_REMOTE_STATUS_PATH"]["value"] == "s3://bucket/jobs/wf/abc/status.json"

    def test_controller_container_env_has_no_duplicate_names_when_secrets_carry_s3_creds(self):
        # _create_workflow_secrets always injects AWS_ACCESS_KEY_ID/SECRET, so the
        # controller container's own S3 creds must not be appended a second time —
        # the JobSet API rejects duplicate env entries (422 Unprocessable Entity).
        workflow_secrets = [
            {"name": k, "valueFrom": {"secretKeyRef": {"name": "wf-abc", "key": k}}}
            for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
        ]
        jobset = self._build(workflow_secrets=workflow_secrets)
        controller = jobset["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["containers"][0]
        names = [e["name"] for e in controller["env"]]

        assert sorted(names) == sorted(set(names))

    def test_init_container_cred_refs_point_at_workflow_id_by_default(self):
        """Regression: default (local) mode keeps init-container S3 cred refs on the workflow's own Secret."""
        jobset = self._build(s3_secret_name="wf-abc")
        init_container = jobset["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["initContainers"][
            0
        ]
        secret_names = {e["valueFrom"]["secretKeyRef"]["name"] for e in init_container["env"]}

        assert secret_names == {"wf-abc"}

    def test_init_container_cred_refs_point_at_external_secret_when_configured(self):
        jobset = self._build(s3_secret_name="external-creds")
        init_container = jobset["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["initContainers"][
            0
        ]
        secret_names = {e["valueFrom"]["secretKeyRef"]["name"] for e in init_container["env"]}

        assert secret_names == {"external-creds"}


class TestControllerInitEnvDatastoreEndpointAndRegion:
    """`datastore_endpoint_url`/`datastore_region` inject plain values into the
    controller init container, overriding the optional secretKeyRef when set;
    the S3 credential refs stay secretKeyRef either way."""

    def _init_env(self, s3_secret_name="wf-abc"):
        config = WorkflowConfig(
            name="t",
            steps=[{"name": "a", "image": "ubuntu", "script": "echo hi"}],
        )
        job_info = {
            "id": "wf-abc",
            "s3_path": "s3://bucket/jobs/wf/abc",
            "remote_assets_path": "s3://bucket/jobs/wf/abc/assets.tar.gz",
            "remote_status_path": "s3://bucket/jobs/wf/abc/status.json",
        }
        jobset = lkw_module._build_controller_jobset(
            workflow_id="wf-abc",
            config=config,
            job_info=job_info,
            workflow_secrets=[],
            datastore_root="s3://bucket/",
            interactive=False,
            service_account="sa",
            s3_secret_name=s3_secret_name,
        )
        init_container = jobset["spec"]["replicatedJobs"][0]["template"]["spec"]["template"]["spec"]["initContainers"][
            0
        ]
        return {e["name"]: e for e in init_container["env"]}

    def test_injects_plain_endpoint_and_region_when_set(self, monkeypatch):
        monkeypatch.setattr(
            lkw_module,
            "_user_config",
            UserConfig(datastore_endpoint_url="https://s3.example.com", datastore_region="us-chicago-1"),
        )
        env = self._init_env()

        assert env["S3_ENDPOINT_URL"] == {"name": "S3_ENDPOINT_URL", "value": "https://s3.example.com"}
        assert env["AWS_REGION"] == {"name": "AWS_REGION", "value": "us-chicago-1"}
        assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"] == {"name": "wf-abc", "key": "AWS_ACCESS_KEY_ID"}
        assert env["AWS_SECRET_ACCESS_KEY"]["valueFrom"]["secretKeyRef"] == {
            "name": "wf-abc",
            "key": "AWS_SECRET_ACCESS_KEY",
        }

    def test_falls_back_to_optional_secret_refs_when_unset(self, monkeypatch):
        monkeypatch.setattr(lkw_module, "_user_config", UserConfig())
        env = self._init_env()

        assert env["S3_ENDPOINT_URL"] == {
            "name": "S3_ENDPOINT_URL",
            "valueFrom": {"secretKeyRef": {"name": "wf-abc", "key": "S3_ENDPOINT_URL", "optional": True}},
        }
        assert env["AWS_REGION"] == {
            "name": "AWS_REGION",
            "valueFrom": {"secretKeyRef": {"name": "wf-abc", "key": "AWS_REGION", "optional": True}},
        }
        assert env["AWS_ACCESS_KEY_ID"]["valueFrom"]["secretKeyRef"] == {"name": "wf-abc", "key": "AWS_ACCESS_KEY_ID"}
        assert env["AWS_SECRET_ACCESS_KEY"]["valueFrom"]["secretKeyRef"] == {
            "name": "wf-abc",
            "key": "AWS_SECRET_ACCESS_KEY",
        }

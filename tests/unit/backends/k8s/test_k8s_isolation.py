"""Kubernetes clients use synthetic kubeconfigs and never contact a cluster."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Event
from types import ModuleType

import dotenv
import kubernetes
import pytest
from kubernetes.config.kube_config import KubeConfigLoader

from seekr_chain import k8s_api


def write_config(path, host, namespace="training", token="synthetic-token", verify_tls=False):
    path.write_text(
        f"""apiVersion: v1
kind: Config
clusters:
- name: cluster
  cluster:
    server: {host}
    insecure-skip-tls-verify: {str(not verify_tls).lower()}
contexts:
- name: context
  context:
    cluster: cluster
    user: user
    namespace: {namespace}
current-context: context
users:
- name: user
  user:
    token: {token}
"""
    )


@pytest.fixture
def configs(tmp_path, monkeypatch):
    previous_default = kubernetes.client.Configuration._default
    api = tmp_path / "api.yaml"
    training = tmp_path / "training.yaml"
    write_config(api, "https://api.invalid", "api", token="api-token", verify_tls=True)
    write_config(training, "https://training.invalid")
    kubernetes.config.load_kube_config(config_file=str(api))
    monkeypatch.setenv("KUBECONFIG", str(training))
    yield training
    k8s_api.kube.reset()
    kubernetes.client.Configuration.set_default(previous_default)


@pytest.fixture
def startup_modules(tmp_path, monkeypatch):
    """Load the actual two source modules with synthetic configuration discovery.

    This is a module-startup boundary, not a whole-process isolation guarantee.
    Other imports have already occurred during pytest collection.
    """
    source = Path(k8s_api.__file__).parent
    api = tmp_path / "api.yaml"
    training = tmp_path / "training.yaml"
    write_config(api, "https://api.invalid", "api")
    write_config(training, "https://training.invalid")
    previous_default = kubernetes.client.Configuration._default
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dotenv, "find_dotenv", lambda **kwargs: "")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    real_is_file = Path.is_file
    # Prevent the upward project-config search from reading outside the test root.
    monkeypatch.setattr(Path, "is_file", lambda path: False if path.name == ".seekrchain.toml" else real_is_file(path))
    package = ModuleType("startup_test_chain")
    package.__path__ = [str(source)]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    modules = []

    def start(settings):
        monkeypatch.setattr(
            os,
            "environ",
            {
                "HOME": str(tmp_path),
                "TMPDIR": str(tmp_path),
                "XDG_CONFIG_HOME": str(tmp_path),
                "XDG_CACHE_HOME": str(tmp_path),
                "KUBECONFIG": str(training),
                **settings,
            },
        )
        for name in ("user_config", "k8s_api"):
            fullname = f"{package.__name__}.{name}"
            spec = spec_from_file_location(fullname, source / f"{name}.py")
            module = module_from_spec(spec)
            monkeypatch.setitem(sys.modules, fullname, module)
            spec.loader.exec_module(module)
            modules.append(module)
        kubernetes.config.load_kube_config(config_file=str(api))
        return modules[-1]

    yield start
    for module in modules:
        if hasattr(module, "kube"):
            module.kube.reset()
    kubernetes.client.Configuration.set_default(previous_default)


class RecordingTransport:
    """Replace only the HTTP boundary, leaving request construction intact."""

    def __init__(self):
        self.requests = []

    def GET(self, url, **kwargs):
        self.requests.append((url, kwargs["headers"]["authorization"]))
        return None


class TestKubernetesStartupMode:
    def test_unset_startup_remains_legacy_after_environment_change_and_reset(self, startup_modules, tmp_path):
        startup = startup_modules({})
        os.environ["SEEKRCHAIN_ISOLATE_K8S_CLIENTS"] = "true"
        first = startup.kube.core_v1.api_client.configuration.host
        host_first = kubernetes.client.CoreV1Api().api_client.configuration.host
        kubernetes.config.load_kube_config(config_file=str(tmp_path / "api.yaml"))
        startup.kube.reset()
        second = startup.kube.batch_v1.api_client.configuration.host
        host_second = kubernetes.client.CoreV1Api().api_client.configuration.host
        assert [first, host_first, second, host_second] == [
            "https://training.invalid",
            "https://training.invalid",
            "https://training.invalid",
            "https://training.invalid",
        ]

    def test_isolated_startup_remains_isolated_after_environment_change_and_reset(self, startup_modules):
        startup = startup_modules({"SEEKRCHAIN_ISOLATE_K8S_CLIENTS": "true"})
        os.environ["SEEKRCHAIN_ISOLATE_K8S_CLIENTS"] = "false"
        first = startup.kube.core_v1.api_client.configuration.host
        host_first = kubernetes.client.CoreV1Api().api_client.configuration.host
        startup.kube.reset()
        second = startup.kube.batch_v1.api_client.configuration.host
        host_second = kubernetes.client.CoreV1Api().api_client.configuration.host
        assert [first, host_first, second, host_second] == [
            "https://training.invalid",
            "https://api.invalid",
            "https://training.invalid",
            "https://api.invalid",
        ]


class TestKubernetesClientIsolation:
    @pytest.mark.parametrize(
        "enabled,expected_host", [(False, "https://training.invalid"), (True, "https://api.invalid")]
    )
    def test_mode_controls_default_and_training_clients(self, configs, monkeypatch, enabled, expected_host):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=enabled))
        before = kubernetes.client.CoreV1Api()
        core = k8s_api.kube.core_v1
        batch = k8s_api.kube.batch_v1
        custom = k8s_api.kube.custom_objects
        after = kubernetes.client.CoreV1Api()
        assert before.api_client.configuration.host == "https://api.invalid"
        assert [
            core.api_client.configuration.host,
            batch.api_client.configuration.host,
            custom.api_client.configuration.host,
        ] == ["https://training.invalid", "https://training.invalid", "https://training.invalid"]
        assert after.api_client.configuration.host == expected_host

    def test_authentication_and_tls_remain_separate(self, configs, monkeypatch):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=True))
        host = kubernetes.client.CoreV1Api()
        chain = k8s_api.kube.core_v1
        assert [host.api_client.configuration.verify_ssl, chain.api_client.configuration.verify_ssl] == [True, False]
        assert [
            host.api_client.configuration.auth_settings()["BearerToken"]["value"],
            chain.api_client.configuration.auth_settings()["BearerToken"]["value"],
        ] == ["Bearer api-token", "Bearer synthetic-token"]

    def test_later_wrapper_ignores_changed_default(self, configs, monkeypatch):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=True))
        core = k8s_api.kube.core_v1
        external = kubernetes.client.Configuration()
        external.host = "https://other.invalid"
        kubernetes.client.Configuration.set_default(external)
        assert k8s_api.kube.batch_v1.api_client is core.api_client
        assert k8s_api.kube.batch_v1.api_client.configuration.host == "https://training.invalid"
        assert kubernetes.client.CoreV1Api().api_client.configuration.host == "https://other.invalid"

    def test_reset_keeps_old_client_usable_and_reloads(self, configs, monkeypatch):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=True))
        old = k8s_api.kube.core_v1
        write_config(configs, "https://new.invalid", "new")
        k8s_api.kube.reset()
        new = k8s_api.kube.core_v1
        assert [old.api_client.configuration.host, new.api_client.configuration.host, k8s_api.kube.namespace] == [
            "https://training.invalid",
            "https://new.invalid",
            "new",
        ]
        transport = RecordingTransport()
        old.api_client.rest_client = transport
        new.api_client.rest_client = transport
        old.list_namespace(_preload_content=False)
        new.list_namespace(_preload_content=False)
        assert transport.requests == [
            ("https://training.invalid/api/v1/namespaces", "Bearer synthetic-token"),
            ("https://new.invalid/api/v1/namespaces", "Bearer synthetic-token"),
        ]
        assert k8s_api.kube.new_watch() is not k8s_api.kube.new_watch()

    def test_failure_can_be_retried(self, configs, monkeypatch):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=True))
        configs.write_text("invalid: true\n")
        with pytest.raises(RuntimeError):
            k8s_api.kube.core_v1
        write_config(configs, "https://training.invalid")
        assert k8s_api.kube.core_v1.api_client.configuration.host == "https://training.invalid"

    def test_simultaneous_first_use_shares_connection(self, configs, monkeypatch):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=True))
        loading, competing, release = Event(), Event(), Event()
        real_load = kubernetes.config.load_kube_config
        real_get = k8s_api._lazy.__get__

        # Signal at the descriptor before the competing access waits for initialization;
        # the first access is held at the loader boundary until that signal arrives.
        def held_load(*args, **kwargs):
            loading.set()
            assert release.wait(5)
            return real_load(*args, **kwargs)

        def observed_get(descriptor, obj, objtype=None):
            if descriptor._name == "batch_v1":
                competing.set()
            return real_get(descriptor, obj, objtype)

        monkeypatch.setattr(kubernetes.config, "load_kube_config", held_load)
        monkeypatch.setattr(k8s_api._lazy, "__get__", observed_get)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(lambda: k8s_api.kube.core_v1)
            try:
                assert loading.wait(5)
                second = pool.submit(lambda: k8s_api.kube.batch_v1)
                assert competing.wait(5)
            finally:
                release.set()
            core, batch = first.result(timeout=5), second.result(timeout=5)
        assert core.api_client is batch.api_client
        assert [
            core.api_client.configuration.host,
            batch.api_client.configuration.auth_settings()["BearerToken"]["value"],
        ] == ["https://training.invalid", "Bearer synthetic-token"]

    def test_file_backed_token_refresh_keeps_host_client_separate(self, configs, monkeypatch, tmp_path):
        monkeypatch.setattr(k8s_api, "config", replace(k8s_api.config, isolate_k8s_clients=True))
        token_file = tmp_path / "token.txt"
        token_file.write_text("first-token")
        text = configs.read_text().replace("token: synthetic-token", f"tokenFile: {token_file}")
        configs.write_text(text)
        real_load_token = KubeConfigLoader._load_user_token

        # Token-file auth has no expiry itself; force expiry after the real loader reads it
        # so the request exercises its refresh hook and rereads the token file.
        def expiring_token(loader):
            loaded = real_load_token(loader)
            loader.expiry = datetime(2000, 1, 1, tzinfo=timezone.utc)
            return loaded

        monkeypatch.setattr(KubeConfigLoader, "_load_user_token", expiring_token)
        host = kubernetes.client.CoreV1Api()
        chain = k8s_api.kube.core_v1
        token_file.write_text("refreshed-token")
        transport = RecordingTransport()
        chain.api_client.rest_client = transport
        host.api_client.rest_client = transport
        chain.list_namespace(_preload_content=False)
        host.list_namespace(_preload_content=False)
        assert transport.requests == [
            ("https://training.invalid/api/v1/namespaces", "Bearer refreshed-token"),
            ("https://api.invalid/api/v1/namespaces", "Bearer api-token"),
        ]

"""Tests for the layered user configuration system."""

import os
from unittest.mock import patch

import pytest

from seekr_chain.user_config import _ENV_VAR_MAP, _load_config
from tests.unit.conftest import no_dotenv, no_toml_files


@pytest.fixture
def config_project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    (home / ".seekrchain.toml").write_text("")
    (project / ".seekrchain.toml").write_text("")
    (project / ".env").write_text("")
    monkeypatch.chdir(project)
    monkeypatch.setattr(os, "environ", {"HOME": str(home)})
    return project, home


class TestLoadConfig:
    def test_env_var(self, monkeypatch):
        monkeypatch.setenv("SEEKRCHAIN_DATASTORE_ROOT", "s3://bucket/prefix/")
        with no_dotenv(), no_toml_files():
            cfg = _load_config()
        assert cfg.datastore_root == "s3://bucket/prefix/"

    def test_dotenv_file(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SEEKRCHAIN_DATASTORE_ROOT", raising=False)
        dotenv_file = tmp_path / ".env"
        dotenv_file.write_text("SEEKRCHAIN_DATASTORE_ROOT=s3://from-dotenv/\n")
        with patch("seekr_chain.user_config.dotenv.find_dotenv", return_value=str(dotenv_file)), no_toml_files():
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-dotenv/"

    def test_local_seekrchain_toml(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SEEKRCHAIN_DATASTORE_ROOT", raising=False)
        toml_file = tmp_path / ".seekrchain.toml"
        toml_file.write_text('datastore_root = "s3://from-toml/"\n')
        with no_dotenv(), patch("seekr_chain.user_config._find_file_walking_up", return_value=toml_file):
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-toml/"

    def test_global_seekrchain_toml(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SEEKRCHAIN_DATASTORE_ROOT", raising=False)
        global_toml = tmp_path / ".seekrchain.toml"
        global_toml.write_text('datastore_root = "s3://from-global/"\n')
        with (
            no_dotenv(),
            no_toml_files(),
            patch("seekr_chain.user_config.Path.home", return_value=tmp_path),
        ):
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-global/"

    def test_env_var_beats_dotenv(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SEEKRCHAIN_DATASTORE_ROOT", "s3://from-env/")
        dotenv_file = tmp_path / ".env"
        dotenv_file.write_text("SEEKRCHAIN_DATASTORE_ROOT=s3://from-dotenv/\n")
        with patch("seekr_chain.user_config.dotenv.find_dotenv", return_value=str(dotenv_file)), no_toml_files():
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-env/"

    def test_env_var_beats_toml(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SEEKRCHAIN_DATASTORE_ROOT", "s3://from-env/")
        toml_file = tmp_path / ".seekrchain.toml"
        toml_file.write_text('datastore_root = "s3://from-toml/"\n')
        with no_dotenv(), patch("seekr_chain.user_config._find_file_walking_up", return_value=toml_file):
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-env/"

    def test_dotenv_beats_toml(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SEEKRCHAIN_DATASTORE_ROOT", raising=False)
        dotenv_file = tmp_path / ".env"
        dotenv_file.write_text("SEEKRCHAIN_DATASTORE_ROOT=s3://from-dotenv/\n")
        toml_file = tmp_path / ".seekrchain.toml"
        toml_file.write_text('datastore_root = "s3://from-toml/"\n')
        with (
            patch("seekr_chain.user_config.dotenv.find_dotenv", return_value=str(dotenv_file)),
            patch("seekr_chain.user_config._find_file_walking_up", return_value=toml_file),
        ):
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-dotenv/"

    def test_local_toml_beats_global_toml(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SEEKRCHAIN_DATASTORE_ROOT", raising=False)
        local_toml = tmp_path / "local.seekrchain.toml"
        local_toml.write_text('datastore_root = "s3://from-local/"\n')
        global_dir = tmp_path / "home"
        global_dir.mkdir()
        global_toml = global_dir / ".seekrchain.toml"
        global_toml.write_text('datastore_root = "s3://from-global/"\n')
        with (
            no_dotenv(),
            patch("seekr_chain.user_config._find_file_walking_up", return_value=local_toml),
            patch("seekr_chain.user_config.Path.home", return_value=global_dir),
        ):
            cfg = _load_config()
        assert cfg.datastore_root == "s3://from-local/"

    def test_returns_none_when_nothing_set(self, monkeypatch):
        monkeypatch.delenv("SEEKRCHAIN_DATASTORE_ROOT", raising=False)
        with no_dotenv(), no_toml_files():
            cfg = _load_config()
        assert cfg.datastore_root is None


class TestAllConfigFields:
    """Every SEEKRCHAIN_* env var maps to its dataclass field, defaulting to None.

    Loading layers (dotenv/toml) and precedence are covered once in
    TestLoadConfig; this suite only checks the env-var-to-field wiring and the
    unset default for every field, so a new config field needs no new test.
    """

    @pytest.mark.parametrize("env_var,field", [(k, v) for k, v in _ENV_VAR_MAP.items() if v != "isolate_k8s_clients"])
    def test_env_var_sets_its_field(self, monkeypatch, env_var, field):
        monkeypatch.setenv(env_var, "test-value")
        with no_dotenv(), no_toml_files():
            cfg = _load_config()
        assert getattr(cfg, field) == "test-value"

    @pytest.mark.parametrize("env_var,field", [(k, v) for k, v in _ENV_VAR_MAP.items() if v != "isolate_k8s_clients"])
    def test_field_defaults_to_none_when_unset(self, monkeypatch, env_var, field):
        monkeypatch.delenv(env_var, raising=False)
        with no_dotenv(), no_toml_files():
            cfg = _load_config()
        assert getattr(cfg, field) is None


class TestEmptySourceValues:
    @pytest.mark.parametrize("source", ["env", "dotenv"])
    def test_empty_boolean_overrides_toml(self, config_project, monkeypatch, source):
        project, _ = config_project
        (project / ".seekrchain.toml").write_text("isolate_k8s_clients = true\n")
        if source == "env":
            monkeypatch.setenv("SEEKRCHAIN_ISOLATE_K8S_CLIENTS", "")
        else:
            (project / ".env").write_text("SEEKRCHAIN_ISOLATE_K8S_CLIENTS=\n")
        with pytest.raises(ValueError) as error:
            _load_config()
        assert str(error.value) == "isolate_k8s_clients must be true or false"

    @pytest.mark.parametrize("source", ["env", "dotenv"])
    def test_empty_string_falls_back_to_toml(self, config_project, monkeypatch, source):
        project, _ = config_project
        (project / ".seekrchain.toml").write_text('datastore_root = "from-toml"\n')
        if source == "env":
            monkeypatch.setenv("SEEKRCHAIN_DATASTORE_ROOT", "")
        else:
            (project / ".env").write_text("SEEKRCHAIN_DATASTORE_ROOT=\n")
        assert _load_config().datastore_root == "from-toml"


class TestKubernetesIsolationSetting:
    def test_defaults_to_legacy_mode(self, config_project):
        assert _load_config().isolate_k8s_clients is False

    @pytest.mark.parametrize("value,expected", [("true", True), ("TrUe", True), ("false", False), ("FaLsE", False)])
    def test_environment_boolean(self, config_project, monkeypatch, value, expected):
        monkeypatch.setenv("SEEKRCHAIN_ISOLATE_K8S_CLIENTS", value)
        assert _load_config().isolate_k8s_clients is expected

    @pytest.mark.parametrize("value", ["", " true", "false ", "1", "secret-invalid-value"])
    def test_invalid_environment_is_rejected_without_echoing_value(self, config_project, monkeypatch, value):
        monkeypatch.setenv("SEEKRCHAIN_ISOLATE_K8S_CLIENTS", value)
        with pytest.raises(ValueError) as error:
            _load_config()
        assert str(error.value) == "isolate_k8s_clients must be true or false"

    @pytest.mark.parametrize("value,expected", [("true", True), ("false", False), ('"TrUe"', True), ('"FaLsE"', False)])
    def test_toml_boolean(self, config_project, value, expected):
        project, _ = config_project
        (project / ".seekrchain.toml").write_text(f"isolate_k8s_clients = {value}\n")
        assert _load_config().isolate_k8s_clients is expected

    @pytest.mark.parametrize("value", ['""', '" true"', '"false "', '"1"', "0", "1", "[]", '"secret-invalid-value"'])
    def test_invalid_toml_boolean_is_rejected(self, config_project, value):
        project, _ = config_project
        (project / ".seekrchain.toml").write_text(f"isolate_k8s_clients = {value}\n")
        with pytest.raises(ValueError) as error:
            _load_config()
        assert str(error.value) == "isolate_k8s_clients must be true or false"

    def test_boolean_sources_follow_precedence(self, config_project, monkeypatch):
        project, home = config_project
        (home / ".seekrchain.toml").write_text("isolate_k8s_clients = true\n")
        (project / ".seekrchain.toml").write_text("isolate_k8s_clients = false\n")
        dotenv_file = project / ".env"
        dotenv_file.write_text("SEEKRCHAIN_ISOLATE_K8S_CLIENTS=true\n")
        assert _load_config().isolate_k8s_clients is True
        monkeypatch.setenv("SEEKRCHAIN_ISOLATE_K8S_CLIENTS", "false")
        assert _load_config().isolate_k8s_clients is False
        monkeypatch.delenv("SEEKRCHAIN_ISOLATE_K8S_CLIENTS")
        dotenv_file.write_text("")
        assert _load_config().isolate_k8s_clients is False
        (project / ".seekrchain.toml").write_text("")
        assert _load_config().isolate_k8s_clients is True

"""User/project configuration for seekr-chain.

The module-level ``config`` object is loaded once at import time by merging
all configuration sources in priority order:

1. Environment variables (highest priority)
2. ``.env`` file — walk up from CWD (local overrides, should be gitignored)
3. ``.seekrchain.toml`` — walk up from CWD (committed project default)
4. ``~/.seekrchain.toml`` — user home directory (personal global default)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import dotenv

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[no-reuse-imports]


NixCompression = Literal["NONE", "ZSTD", "XZ", "BZIP2", "GZIP"]
_CONFIG_FILENAME = ".seekrchain.toml"

# Maps environment variable name -> UserConfig field name.
# Add new config values here; both .env and env var resolution use this map.
_ENV_VAR_MAP: dict[str, str] = {
    "SEEKRCHAIN_DATASTORE_ROOT": "datastore_root",
    "SEEKRCHAIN_INIT_IMAGE": "init_image",
    "SEEKRCHAIN_CONTROLLER_IMAGE": "controller_image",
    "SEEKRCHAIN_SERVICE_ACCOUNT": "service_account",
    "SEEKRCHAIN_STEP_SERVICE_ACCOUNT": "step_service_account",
    "SEEKRCHAIN_DATASTORE_KUBERNETES_SECRET": "datastore_kubernetes_secret",
    "SEEKRCHAIN_DATASTORE_ENDPOINT_URL": "datastore_endpoint_url",
    "SEEKRCHAIN_DATASTORE_REGION": "datastore_region",
    "SEEKRCHAIN_NIX_STORE": "nix_store",
    "SEEKRCHAIN_NIX_RUNNER_IMAGE": "nix_runner_image",
    "SEEKRCHAIN_NIX_STORE_VOLUME_KIND": "nix_store_volume_kind",
    "SEEKRCHAIN_NIX_STORE_HOSTPATH": "nix_store_hostpath",
    "SEEKRCHAIN_NIX_STORE_MAX_SIZE": "nix_store_max_size",
    "SEEKRCHAIN_NIX_COMPRESSION": "nix_compression",
    "SEEKRCHAIN_ISOLATE_K8S_CLIENTS": "isolate_k8s_clients",
}

# Retain empty values for fields that require typed validation.
_PRESERVE_EMPTY_FIELDS = {"isolate_k8s_clients"}


@dataclass(frozen=True)
class UserConfig:
    """Process-wide configuration loaded from env vars + ``.seekrchain.toml``.

    Parameters
    ----------
    datastore_root :
        Base seekr-fs URI for workflow artifacts (assets, logs, metadata).
    init_image :
        OCI image for the chain-init container. Defaults to the pinned
        ``ghcr.io/seekr-technologies/seekr-chain-init`` build.
    service_account :
        ServiceAccount name for the controller pod. When set, skips
        auto-detection entirely — useful when the submitting user's RBAC
        role can't list or get ServiceAccounts to probe for one.
    step_service_account :
        ServiceAccount name for step pods. When unset, omits
        ``serviceAccountName`` so Kubernetes uses the namespace default.
    datastore_kubernetes_secret :
        Name of a pre-existing Kubernetes Secret (in the workflow namespace)
        holding the datastore's S3 credentials. When set, seekr-chain does not
        read or upload local AWS credentials per workflow; instead every
        S3-credential env var on the pods references this Secret, which must
        contain ``AWS_ACCESS_KEY_ID`` and ``AWS_SECRET_ACCESS_KEY`` (and
        optionally ``S3_ENDPOINT_URL``/``AWS_REGION``/``FB_S3_ENDPOINT``).
    datastore_endpoint_url :
        Custom S3 endpoint URL for the datastore, e.g. OCI Object Storage
        (``https://....oraclecloud.com``). Configures the local boto3 client
        and, on the k8s backend, is injected as a plain
        ``S3_ENDPOINT_URL``/``FB_S3_ENDPOINT`` env into pods — overriding those
        keys from ``datastore_kubernetes_secret`` when both are set.
    datastore_region :
        S3 region; configures the local boto3 client and is injected as plain
        ``AWS_REGION`` into pods.
    nix_store :
        Default URI for the nix binary cache (e.g. ``s3://bucket``); any
        nix store type works. Used when a step's ``nix.store`` is not
        explicitly set; per-step overrides win.
    nix_runner_image :
        OCI image for nix-mode roles. Must contain ``nix`` + ``s5cmd`` and
        honor runtime settings supplied through ``NIX_CONFIG`` (see
        ``docker/Dockerfile.nix-runner`` for the reference build).
    nix_store_volume_kind :
        Volume kind for the in-pod ``/nix`` store. ``"hostPath"`` (default)
        shares the closure across pods on the same node (free per-node
        warm cache); requires the cluster's PodSecurity to admit hostPath
        volumes. ``"emptyDir"`` is per-pod — use when hostPath isn't
        allowed.
    nix_store_hostpath :
        Host filesystem path when ``nix_store_volume_kind == "hostPath"``.
        Defaults to ``/var/lib/seekr-chain/nix``; created on demand
        (DirectoryOrCreate), so no pre-provisioning DaemonSet is required.
    nix_store_max_size :
        Size budget for the hostPath store, parsed via ``utils.human_to_int``
        (``"50GiB"`` = 1024-based, ``"100G"`` = 1000-based, bare ``"1024"`` =
        bytes). When chain-nix-init finishes a pull, it checks store size; if above this limit, it
        deletes oldest closures (by atime) until under. Skips the closure
        we just fetched. Default: ``"50GiB"``. Set to a huge value (e.g.
        ``"1TiB"``) to effectively disable GC.
    nix_compression :
        Compression scheme for NARs the build step uploads. Affects only
        new uploads — existing paths keep whichever scheme they were written
        with (each narinfo records its own; consumers decode accordingly).
        Default ``"ZSTD"`` (fast, multi-threaded, good ratio). ``"NONE"``
        is faster end-to-end when storage is cheap and bandwidth is high
        (e.g. OCI Object Storage with ~10 GB/s links). ``"XZ"`` is small
        but ~5x slower and single-threaded; matches cache.nixos.org's
        historical format. ``"BZIP2"`` and ``"GZIP"`` are supported by nix
        but rarely chosen.
    isolate_k8s_clients :
        Use a private Kubernetes client without changing Kubernetes'
        process-wide default configuration. Defaults to ``False``.
        Read at startup; changing modes requires a process restart.
    """

    datastore_root: str | None = None
    init_image: str | None = None
    controller_image: str | None = None
    service_account: str | None = None
    step_service_account: str | None = None
    datastore_kubernetes_secret: str | None = None
    datastore_endpoint_url: str | None = None
    datastore_region: str | None = None
    nix_store: str | None = None
    nix_runner_image: str | None = None
    nix_store_volume_kind: str | None = None
    nix_store_hostpath: str | None = None
    nix_store_max_size: str | None = None
    nix_compression: NixCompression | None = None
    isolate_k8s_clients: bool = False


def _find_file_walking_up(filename: str) -> Path | None:
    current = Path.cwd()
    for directory in [current, *current.parents]:
        candidate = directory / filename
        if candidate.is_file():
            return candidate
    return None


def _read_toml(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def _parse_bool(value: Any, *, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise ValueError(f"{field} must be true or false")


def _load_config() -> UserConfig:
    """Load and merge all configuration sources, returning a UserConfig."""
    values: dict[str, Any] = {}

    # 4. Global user config (~/.seekrchain.toml) — lowest priority, load first
    global_config = Path.home() / _CONFIG_FILENAME
    if global_config.is_file():
        values.update({k: v for k, v in _read_toml(global_config).items() if v is not None})

    # 3. Local project config (.seekrchain.toml, walk up from CWD)
    local_config = _find_file_walking_up(_CONFIG_FILENAME)
    if local_config:
        values.update({k: v for k, v in _read_toml(local_config).items() if v is not None})

    # 2. .env file (walk up from CWD)
    dotenv_path = dotenv.find_dotenv(usecwd=True)
    if dotenv_path:
        env_values = dotenv.dotenv_values(dotenv_path)
        for env_var, field in _ENV_VAR_MAP.items():
            value = env_values.get(env_var)
            if value is not None and (value != "" or field in _PRESERVE_EMPTY_FIELDS):
                values[field] = value

    # 1. Environment variables (highest priority)
    for env_var, field in _ENV_VAR_MAP.items():
        value = os.environ.get(env_var)
        if value is not None and (value != "" or field in _PRESERVE_EMPTY_FIELDS):
            values[field] = value

    return UserConfig(
        datastore_root=values.get("datastore_root"),
        init_image=values.get("init_image"),
        controller_image=values.get("controller_image"),
        service_account=values.get("service_account"),
        step_service_account=values.get("step_service_account"),
        datastore_kubernetes_secret=values.get("datastore_kubernetes_secret"),
        datastore_endpoint_url=values.get("datastore_endpoint_url"),
        datastore_region=values.get("datastore_region"),
        nix_store=values.get("nix_store"),
        nix_runner_image=values.get("nix_runner_image"),
        nix_store_volume_kind=values.get("nix_store_volume_kind"),
        nix_store_hostpath=values.get("nix_store_hostpath"),
        nix_store_max_size=values.get("nix_store_max_size"),
        nix_compression=values.get("nix_compression"),
        isolate_k8s_clients=_parse_bool(values.get("isolate_k8s_clients", False), field="isolate_k8s_clients"),
    )


config: UserConfig = _load_config()

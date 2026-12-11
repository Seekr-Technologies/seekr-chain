# ADR: Nonprivileged RDMA workloads with Chain

**Status**: complete
**Branch**: rdma
**Created**: 2026-11-30

## Objective

Support arbitrary Kubernetes device requests and worker annotations, and validate
multinode RDMA bandwidth without privileged containers or host networking.

## Summary

### Decisions

- `resources.devices` maps qualified device-plugin names to positive integer
  counts per node, rendered equally in requests and limits. GPU resource names
  are allowed, but existing `gpu_type`/`gpus_per_node` remain authoritative.
  Collisions warn and ignore the device-map entry, including a zero legacy count.
  Devices never infer GPU environment metadata or hostfile slots; AUTO requires
  an explicit legacy GPU type and positive count. Existing sizing math remains.
- Additional Linux capabilities are opt-in through
  `resources.security.capabilities` and apply only to the main container.
  IPC_LOCK enables RDMA memory registration under restrictive memory-lock limits,
  without granting privileged mode.
- `annotations: dict[str, str]` lives at workflow and step level, outside
  resources. Step keys override inherited workflow keys for every worker role.
  Annotations render only on worker pods, not controllers, JobSet metadata, or Job
  metadata. Keys are validated; values remain arbitrary strings. Existing labels
  behavior is unchanged: workflow labels also reach the controller, while merged
  workflow/step labels reach worker JobSets and pods. The annotation name is kept
  concise without changing its deliberately narrower rendering target.
- Device access alone does not provide RDMA-connected interfaces inside a pod
  namespace. Suitable Multus network attachments supplied through the annotation
  map enable pod-network RDMA without host networking. Network definitions and
  device plugins are external prerequisites, not created or managed by Chain.
- The bandwidth test uses a modern RCCL image with automatic GID selection.
  Older RCCL aborted on EINVAL reads from unmapped container GID entries; upgrading
  avoids a manually configured GID index. The RDMA-specific image fixture keeps
  its environment override and does not change unrelated GPU-test defaults.
- The reference workload uses explicit CPU/memory requests to leave room for
  system workloads rather than inferring near-whole-node memory.

### Validation and limitations

- Cross-node collectives and the full multinode bandwidth workload succeeded with
  nonprivileged containers, IPC_LOCK, automatic GID selection, and pod-local RDMA
  network attachments. Performance exceeded the unchanged benchmark threshold
  and matched the host-network baseline.
- No node, CNI, or network-definition configuration was modified. Diagnostic
  workloads and their temporary secrets were cleaned up.
- The exact integration workload succeeded, but this sandbox's log-retrieval
  proxy returned decompressed data for gzip objects, causing a post-workload
  decoding failure. Direct workload logs independently verified the result; no
  unrelated parser workaround is included.
- Pods without suitable network attachments may still need host networking.
  Host-network jobs can collide on the existing fixed rendezvous port; pod
  networking isolates that port.

### Patterns

Tests cover device request rendering, legacy GPU precedence, AUTO restrictions,
GPU metadata, capability isolation, and annotation inheritance/serialization.
Device/GPU rendering cases live under `TestGPUResourceRendering` in the existing
`test_manifest_rendering.py`; all six moved functions and their 20 parameterized
cases were retained. The rejected integration-config-inspection unit-test file
was deleted as requested, rather than relocating that coupling elsewhere. The
RDMA image fixture is local to the bandwidth test module, its sole consumer.

Review validation: targeted tests **203 passed, 1 skipped**; full unit suite
**1105 passed, 1 skipped**. Ruff, formatting, and whitespace checks passed. No
additional GPU workload was needed for these naming/organization-only changes;
the rendered Multus annotation expression is unchanged.

Deployment-specific identifiers, addresses, run history, and storage locations
are intentionally excluded from this permanent record and the new public-guide
text. The final delivery remains one feature commit; operator configuration and
the supplied review document are not included.

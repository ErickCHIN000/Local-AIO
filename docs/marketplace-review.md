# Local AIO marketplace review notes

Draft preparation, not a published listing. The canonical admission rules are [Nous Research's plugin catalog policy](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/README.md).

## Candidate requirements

- Community category: models; platforms: windows. Maintainer submits a separate catalog PR pointing to a public repository and exact full commit SHA. No plugin self-updater.
- Source-only export; no installed runtimes/models, local credentials, private presets, compiled payloads or caches.
- Installer destinations contain only AIO-owned runtime data; official release URL and upstream SHA-256 must match before extraction or execution. The reviewed repository should include the installer and its release-source constraints. **Dynamic selection from upstream release metadata is not equivalent to a SHA known to the catalog reviewer in advance.** Request explicit maintainer approval for this third-party update mechanism under rules 3/17; an allowlist or a reviewed finite release manifest may be required. Do not bypass that decision.
- Declare the pre_api_request hook and optional Hermes-managed HF token; disclose the separate owner-restricted local IPC control key and derived inference bearer credential; no access to existing HF login cache, private config, OAuth files, or other credential stores.
- Document user-controlled downloads, runtime and subprocess privileges, disk access, fixed loopback endpoints, credential behavior and no telemetry. Do not claim all model packages or platforms are supported.
- Validate under the exact target Hermes runtime, including CI on Windows and the no-op unsupported-platform registration check. The running gateway identifies core 1.0.8 and the candidate conservatively sets that floor; the managed CLI workspace has older 1.0.6 metadata, so test the exact published artifact in CI.
- Hermes is introducing the public Python SDK for new catalog entries. The installed build used for this candidate uses its existing legacy hook registration. The current upstream catalog workflow warns on new legacy plugins during its grace period; migrate to a public SDK Plugin() export, three companion ModelProvider profiles with dynamic model discovery, and ModelServices scoped secrets once available in a supported release, then revalidate. Do not submit until that compatibility and the reviewer's requirements are resolved. The hardened 0.9.1 candidate uses the version-checked ConfigStore transaction to avoid destructive concurrent config writes. The installed validator passes its checks but flags these nonpublic ConfigStore imports for maintainer review; retain the correctness fix and migrate to the public SDK rather than reverting to whole-file writes.

## Verification gates before publishing

1. Verify all source files are text and no personal runtime directories are in the commit.
2. Review official runtime hashes, ensure checksum mismatch and missing pins abort without replacing the current engine.
3. Run Hermes plugin validation and inspect warnings, plus GUI/config/profile isolation regression tests.
4. Perform cold start, chat, streaming, model switch, idle and manual unload for each advertised engine. Verify memory guards and process-tree cleanup.
5. Exercise optional Hugging Face credential with a user-provided test token only, an anonymous public repo and a gated repo with permission. Ensure secrets never enter AIO settings, logs, or redirect headers.
6. Decide repository license, finalize release notes/screenshots, and get maintainer review of the updater. Do not publish personal files or real credentials.
7. Prefer a persistent Hermes plugin-data runtime store for future installations; confirm upgrade/uninstall behavior before advertising seamless runtime persistence. See the [SDK migration guide](https://hermesagent.com/docs/developer-guide/plugins/sdk-guide).

The included catalog entry is a placeholder template, not an approved listing.

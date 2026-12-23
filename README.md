# Local AIO for Hermes

Manage local inference without having to operate multiple terminal tools. Local AIO is an independent, Windows-first Hermes Desktop plugin. It complements Hermes' built-in Local Models feature with per-engine release selection, model storage management, and multiple editable configurations per model.

**v0.10.3 release candidate (public development source, not a Hermes marketplace listing).** Windows only; requires Hermes core 1.0.8 or later and Hermes Desktop. Fresh engine installs may download several gigabytes before model weights. A supported GPU/driver and sufficient RAM, VRAM and disk space are required by the selected engine/model.

## Current support

- **llama.cpp:** Windows release selection (including prereleases and matching CUDA runtime), GGUF models and split files.
- **Basalt:** official Windows releases, Basalt model packs.
- **Strata:** official Windows control and shape-specific engine builds, Strata packs; the current inference adapter supports NemoChonk Nano. Other shapes require adapter work.
- Compatible-format discovery and download from Hugging Face, existing model scanning, optional sidecar selection, shared or per-engine model paths.
- Read-only preset validation against model files, option types/ranges and installed engine receipts; invalid presets are excluded from provider registration and display an actionable error.
- Multiple JSON configs for each model, separate AIO entries in Hermes' chat model selector, load on demand, idle unload (15 minutes by default; 0 disables it), and manual unload.

Installation of a package does not guarantee that every model with its extension is supported by the installed engine. Configuration options, compatible architectures, GPU requirements, and available memory still apply. The GUI edits configurations as JSON. Authenticated local relay smoke tests generated a correct short response and unloaded cleanly for Qwen4-35B-A3B (8K configured context) using Basalt 0.10.0 and llama.cpp b13638 CUDA 13.5. The Strata Nano 256K-configured smoke previously passed under a 70 GB Windows Job cap. These tests confirm specific model/runtime combinations, not every model, actual full-context performance, or a fresh marketplace install.

## Setup

For a first install from this repository, use the reviewed release commit, not an arbitrary moving branch. See [fresh installation and updates](docs/install.md) for exact pinned CLI installation and recovery instructions. AIO will not appear in the marketplace until Nous approves a catalog entry.

1. Install Local AIO as described there, then enable it in Hermes Desktop's Plugins hub.
2. Open the Local AIO sidebar page. Choose an engine, select its release and Windows build, and install it explicitly.
3. Under AIO Settings, set your model locations. Use Model Hub to download a supported format or Scan Models to find existing packs.
4. Create a config on a model card. New configurations include a 65,536-token starter preset with explicit engine-specific settings and optional vision/drafting disabled. Edit its JSON to fit your hardware and model; Hermes 1.0.8 rejects contexts below 64,000 tokens; select a model/hardware combination that supports at least that much. Existing configurations stay unchanged. Use **Edit Display Name** to set a concise, unique chat selector name (prefer hyphens; Hermes 1.0.8 has an upstream picker bug with spaces, [#145363](https://github.com/NousResearch/hermes-agent/issues/145363)); blank restores the original identifier. The preset name, config ID, model path and runtime options stay unchanged. Saving refreshes the chat selector. Old names remain recognized by the local relay for existing sessions; reselect the current name if Hermes requires it.
5. In chat, choose the corresponding AIO provider and configuration. The engine starts on demand. Model-shaped options must match the chosen runtime.

### Optional Hugging Face access

Public models work anonymously. For private or gated models, accept any required license at Hugging Face and configure a read-only token in **Plugins → Local AIO → Settings**. Hermes manages the optional `LOCAL_AIO_HF_TOKEN` secret. AIO Settings displays only a status, never the token. The plugin does not read HF CLI token files or other applications' credentials.

## Runtime downloads and upgrades

Install/update buttons manage third-party inference tools, not plugin code. The plugin itself only updates through Hermes' normal plugin mechanism. The release installer accepts official upstream artifacts with verified SHA-256, refuses missing/invalid hashes, validates permitted origins, and extracts only safe members. Installer work and download receipts are local; source releases do not include downloaded executables, DLLs, Python environments, models, or bytecode.

Source-only distribution excludes local runtime installations. Model/config/settings data lives in Hermes plugin-data or the user's selected model directory. New runtime installs live in `plugin-data/local-aio/runtimes`, separate from the replaceable plugin source. Legacy installations can migrate from the runtime card after a source-only developer update; see the [upgrade checklist](docs/install.md) before replacing an older plugin tree. Model and configuration files are not removed by runtime uninstall. Strata packs outside the verified Nano family can be downloaded, but are not registered as runnable presets.

## Privacy, permissions and limitations

- Network requests to official GitHub repositories and GitHub's official release-asset hosts obtain engine releases. Basalt setup also needs the official pinned interpreter/toolchain and pinned Python dependencies. Hugging Face requests go to official HF endpoints and permitted HF CDN hosts to browse/download selected models. Requests do not send chat text to those services.
- Downloaded models are revision-pinned, with required size and content hashes verified (LFS SHA-256 or Git blob ID). Missing hashes are refused. Only engine-format data, tokenizer/config files and selected sidecars are downloaded. Models from third-party publishers are not endorsed by AIO; format detection does not establish quality or safety.
- AIO reads only model directories explicitly selected by the user and its own config/receipt directories. The source exporter never reads or copies the user's model data, runtime binaries, credentials, settings, or chat history.
- It updates only its own `local-aio-*` custom provider entries using Hermes' version-checked ConfigStore API, without overwriting concurrent changes to other providers. It does not patch Hermes code or replace the built-in llama.cpp provider.
- Local inference uses subprocesses launched from verified AIO installations under Windows Job Objects. The loopback OpenAI-compatible relay requires an AIO-generated per-provider bearer credential supplied through the registered Hermes custom provider. Foreign browser origins and invalid Host/Content-Type are rejected. The relay reserves and authenticates listeners on ports 18281–18283 before registering providers; the backend connection must belong to an owned Windows Job. Runtime operations and inference share a local operation lease. These protections do not make the app a sandbox against malicious software running as the same user. The supervisor removes its own child trees on unload, failure or gateway exit. It does not kill unrelated processes. The separate v2 runtime-control key is randomly generated with owner-restricted permissions. Local administrative proof uses challenge/HMAC; the raw key is not transmitted or stored in provider config. The purpose-derived local inference credential is stored in the AIO provider entry; it is not a cloud vendor credential. Never share user configuration files.
- Runtime children receive an allowlisted OS/runtime environment rather than the parent's complete credential environment. No telemetry is sent by AIO. Download and launch are explicit user actions; idle unloading is configurable.
- Single active Hermes profile and Windows only; Linux/macOS are unsupported. The legacy Hermes pre-request hook is fail-open; provider registration authenticates the listener first, but protection against hostile same-user local processes and stale session endpoints requires a provider-owned transport (future Hermes SDK). Independent Windows instances must not share the same AIO ports. Do not expose the local server to the network.
- Third-party engine licenses and model licenses apply to their respective downloads. AIO source is licensed under the [MIT License](LICENSE); this does not change the licenses of downloaded third-party software or models. AIO is not affiliated with the upstream engine projects or Nous Research.

## Development

Use the included source exporter to copy only reviewable plugin files into a separate empty directory:

    python scripts/export_source.py <new-empty-folder>

Run isolated regression tests in the source checkout (Windows-only tests skip on other OS):

    python -m unittest discover -s tests

Validate that source-only directory with the installed Hermes CLI:

    hermes plugins validate <source-only-folder> --json
    hermes plugins validate <source-only-folder> --install-deps

Read [marketplace-review.md](docs/marketplace-review.md) before making a catalog PR. Additional engine integrations should have their own installer/format/launch adapter and tests; possible future targets include Project Maya and TabbyAPI/ExLlamaV3. WSL-dependent backends are out of scope for now.

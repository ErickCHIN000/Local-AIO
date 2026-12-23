# Changelog

## 0.10.3 - Hermes-compatible starter context

- Default new presets to 65,536 tokens on all engines to satisfy Hermes 1.0.8's 64,000-token minimum. Existing saved presets are not rewritten.
- Document and surface the space-free model selector naming workaround for upstream Hermes issue #145363.

## 0.10.2 - 32K starter context

- Newly created presets default to 32,768 tokens on all three engines, allowing additional space for Hermes tools and memory. Existing saved configurations remain unchanged; adjust context to the model and hardware.

## 0.10.1 - editable starter presets

- New presets include a small explicit engine-specific 8K context configuration rather than an empty options object. Optional vision and speculative drafting are off; editable memory/placement settings are supplied. Existing presets are not rewritten.

## 0.10.0 - release candidate

- MIT-licensed source, pinned first-install and upgrade instructions, and catalog entry template.
- Persistent per-engine runtime storage inside Hermes plugin data. Asynchronous migration verifies legacy receipt-owned copies, rebuilds private Basalt Python when needed, and leaves a legacy backup before a plugin source replacement. Genuine disposable Basalt migration passed, including pinned bootstrap downloads and a relocated interpreter check; known generated junctions are discarded rather than traversed.
- Read-only preset validation shares launch parsing for all three adapters; show actionable errors and do not advertise invalid configurations.
- Authenticated Qwen4 short-generation and unload smoke tests passed for Basalt and llama.cpp. Source-only replacement preserved two presets per engine and runtime receipts without redownload; an authenticated llama.cpp request from the saved registry passed after replacement. Strata's previous authenticated Nano smoke remains supported evidence.
- 43 Windows regression tests, desktop fixture tests, official source-payload and catalog-structure checks, and all 16 installed Hermes validation checks passed. The installed host still warns about private ConfigStore APIs; marketplace approval and the released SDK migration remain pending.

## 0.9.2 - model selector display names

- Set or clear a concise per-config display name directly on the model card. Existing identifiers and prior edited names continue to resolve locally, with duplicate names rejected. Display-name changes leave runtime options unchanged.

## 0.9.1 — initial public source candidate

Independent security and reliability review before the first public push.

- Require authenticated loopback inference, reject invalid browser origins/hosts and ambiguous or oversized request bodies, and use bounded connection handling.
- Replace reusable admin-token transmission with challenge-response authentication. Protect locally generated credentials and verify backend TCP peers belong to AIO's owned Windows Job.
- Bind/authenticate the relay before publishing providers, and use version-checked, provider-specific config updates instead of rewriting the entire Hermes configuration.
- Serialize inference and runtime installation/update/uninstall across processes with a Windows operation lease. Release it on failure or process exit.
- Verify HF files by content hash; validate staging paths and opened-file identity, refuse linked targets and reserved Windows paths, and use exclusive temporary files.
- Isolate launch work/logs per configuration fingerprint and avoid overwriting runtime log files.
- Clarify optional HF authentication, explicit provider refresh, and the current Nano-only Strata launch adapter.

This release is a public development candidate, not an approved marketplace listing. Known follow-ups include the forthcoming Hermes SDK migration, maintainer review of dynamic upstream release selection, persistent runtime storage, stable model/config identity and richer config validation, additional engine/shape compatibility, and real end-to-end Basalt and llama.cpp generation.

## 0.9.0 — local marketplace preparation

Official SHA-256-pinned runtime download restrictions, pinned isolated Basalt Python/uv setup, Hermes-managed optional Hugging Face credential, source-only export, platform metadata and marketplace disclosures. Local pre-release passed the installed Hermes validator and its Strata Nano 256K predecessor passed a real HTTP generation/unload smoke test. The subsequent 0.9.1 relay changes passed 29 offline regression tests and a real authenticated Strata Nano 256K request with the configured 70 GB job cap, followed by successful unload.

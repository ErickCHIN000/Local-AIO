# Changelog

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

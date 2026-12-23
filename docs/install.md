# Fresh installation, upgrades and recovery

Local AIO v0.10.3 is a Windows-only development candidate for Hermes Desktop (Hermes core >= 1.0.8). It is not an approved marketplace listing. Linux and macOS do not install or run engines. Model support depends on hardware, memory, GPU driver, installed engine and format. Strata chat currently supports the NemoChonk Nano adapter only.

## First install from a reviewed source commit

1. Confirm Hermes Desktop is working and the selected Hermes profile is the one you want to use. Use the Hermes CLI from that installation. A separate system Python is not required for the plugin itself.
2. Obtain the full 40-character commit SHA from the Local AIO repository's intended release commit. Review the source and license. Verify the downloaded commit matches the intended revision; release branches and tags are not immutable pins.
3. With Hermes idle, use the command below from a command prompt. Replace the placeholder with the actual release SHA before running. The command deliberately installs disabled, so you can inspect the Hermes scanner and review the plugin before enabling it.

    ```cmd
    hermes plugins install https://github.com/ErickCHIN000/Local-AIO --ref "FULL_40_CHARACTER_RELEASE_COMMIT_SHA" --no-enable
    ```

    If validation or installation fails, do not bypass the removed-plugin blocklist or security checks. Review the warning; this candidate's known nonpublic Hermes ConfigStore access is required for transactional provider updates. A marketplace listing remains pending.
4. Open Plugins in Hermes Desktop, inspect Local AIO and enable it. Reopen Desktop if necessary to see its sidebar. Alternatively, `hermes plugins enable local-aio` enables the installed plugin via the CLI.
5. Open Local AIO. In AIO Settings, choose a shared absolute model folder (default is the profile's `plugin-data/local-aio/models`) or separate model folders by engine. Use Model Hub or Scan Models. Model downloads are explicit; install a supported engine build first. Create a per-model JSON config (new configs include editable 65,536-token starter settings), adjust its memory budgets for your hardware (Hermes 1.0.8 requires at least 64,000 context tokens; avoid spaces in selector names until its picker is fixed), then choose the corresponding AIO provider and config in a chat. AIO will start the engine on demand.
6. Optional: for gated/private models, accept the publisher's conditions at Hugging Face, then place a read-only token in Local AIO's Hermes-managed plugin settings. Do not put it in a model config JSON. Public models do not need a token.

## Runtime setup and use

Expand the chosen runtime card. Select an official Windows release and build; llama.cpp optionally includes prereleases and its matching CUDA runtime. Click Install to fetch and verify the release files. Basalt may bootstrap isolated, pinned Python/uv dependencies when needed. This is a separate tool install, not a plugin update.

A model file extension is not evidence the architecture or hardware is supported. Use a known compatible model with a modest context/memory budget first, then test chat, unload, and longer context. Model files and configs are generally much larger than plugin code; neither is bundled in the source repository.

Model unload time defaults to 15 minutes of inactivity; 0 disables automatic unload. Use Unload now before updating or uninstalling its runtime. The local AIO supervisor starts only the selected engine and tracks its owned Windows process tree; it is not a sandbox. Never bind its inference endpoints to a public network.

## Plugin update is separate from engine updates

- **Engine release:** use the engine's Update button. It selects an upstream runtime release from the constrained official source list and checks its published SHA-256 before extraction. No file of the plugin itself is updated this way. If a release has no usable digest, choose another release; do not disable verification.
- **Source plugin release:** unload all AIO models and make sure no runtime install/download or migration is in progress. Preserve a backup of AIO's plugin-data folder and any user-managed model/config paths. The backup may contain local credentials and must remain private. Keep the previously installed commit SHA. Inspect the newer release, then follow Hermes's normal plugin update mechanism; for a source installation using an immutable pin, reinstall the same repository at the newer full SHA:

    ```cmd
    hermes plugins install https://github.com/ErickCHIN000/Local-AIO --ref "FULL_40_CHARACTER_NEW_COMMIT_SHA" --force
    ```

    `--force` on **install** requests a reinstall of the same source, not a bypass of a dangerous scan. Do not use `--allow-removed`. Review the new install's scanner results and enable only if accepted. A future catalog installation uses `hermes plugins update local-aio` after the catalog's reviewed pin changes, not the direct source command.

## Upgrade from a legacy developer build

Older AIO versions kept engines inside their plugin source directories; model/config/settings data was separate. A v0.10.0 candidate introduces durable runtime storage under profile plugin-data. Because a plugin reinstall can replace its source tree, it cannot migrate legacy runtime files that have already been deleted by that replacement. Before replacing an existing legacy installation, unload all AIO engines and preserve a private local backup of the old receipt-owned engine folders and AIO plugin-data. Never distribute that backup or add it to a source repository.

For a legacy **developer** installation that still has its engine folders, apply the reviewed v0.10.0 source files without replacing those engine folders, then open each runtime card and click **Move Runtime to Persistent Storage**. The operation copies and validates the receipt-owned runtime, rebuilds Basalt's private Python environment if necessary, and keeps the original in a local backup. Wait for success before replacing plugin source. Do not interrupt a migration. If the earlier tree was already replaced, reinstall the official engine using AIO instead.

After migration, verify the new plugin reports each installed version and can use the durable receipt-owned runtime, then confirm the original data/paths and configs are still available. If a runtime cannot be safely migrated, do not manually move arbitrary folders or fabricate receipts: use the verified official engine installer in AIO to reinstall the missing runtime, then Scan Models and refresh providers. Keep the original backup until a successful cold load/chat/unload test has completed.

## Recover from a problem

- Runtime absent: install a verified official release from the runtime card. AIO deliberately rejects missing or invalid hashes.
- Model/config absent: confirm the effective model directory, rescan and inspect configs. AIO lists only supported configurations; non-Nano Strata configurations will not register.
- Provider absent: verify its runtime is installed and use the provider refresh. Relay bind/authentication failures may indicate another local process holds the fixed port; do not kill unrelated processes or expose another port to the network.
- Upgrade regression: unload all models and stop ongoing operations. Reinstall the preceding reviewed source pin or restore the private AIO backup after checking version/data compatibility. An engine installation may need repair through AIO. Do not remove shared model directories in an attempt to repair a runtime.
- Security concern: refer to [SECURITY.md](../SECURITY.md) and report details privately, without credentials, chat history or personalized paths.

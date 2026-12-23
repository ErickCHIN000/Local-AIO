# Security policy

Local AIO is an experimental plugin which installs third-party inference runtimes at the user's explicit request and serves them through local, authenticated loopback endpoints. It is not a security sandbox for untrusted model weights, runtime executables, or processes running as the same Windows account.

Please report a suspected security issue using GitHub's private vulnerability reporting when available. Do not include API tokens, model files, private prompts, user configuration, or other credentials in an issue. General defects and feature requests are welcome through public issues.

Do not expose an AIO or engine endpoint to a LAN or the internet. Install runtimes only from official upstream release sources and do not bypass checksum, origin, or archive validation. Use read-only Hugging Face tokens stored through Hermes' own plugin settings.

Marketplace approval is not implied by publishing this repository. Review of the external runtime installer and compatibility with the forthcoming Hermes plugin SDK remain separate requirements.

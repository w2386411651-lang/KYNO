# Public source scope

This first public export starts at KYNO 0.5.16. It includes the full recursive
Python import closure of the desktop entry point, CLI, and Windows update bridge,
including the structure backends and IPC2 source dependency: 64 Python modules.

The source export preserves application behavior. Its only source-text privacy
change is removal of an unused upstream IPC2 demonstration sequence constant.
The original vendor attribution and license remain. The new source launcher only
initializes the ordinary per-user runtime and delegates to the existing GUI entry point.

Included tests are a separately audited subset using synthetic or mocked inputs.
Historical scientific validation suites, private sequence fixtures, operational
scripts, server deployments, machine configuration, and internal reports are excluded.
The source manifest identifies the published files and their hashes.

The Windows installer template, receipt validator, and release publisher are
included. They package an already built and validated Windows executable together
with the required license notices. The environment-specific one-file executable
build pipeline is outside this first source export.

## Model resources and optional tools

Model resources are not included in this repository. In particular:

- AlphaFold, ESMFold2, and Boltz runtimes, databases, and prediction weights are external.
- ANARCII numbering/classification resources are supplied by the separately installed dependency.
- The sequence-properties SVR19 calculation requires `assets/ipc2/ipc2_protein_svr19.npz`.
  This is a numerical conversion of the official IPC2 standalone 2.0.1 protein model.
  Source attribution and model provenance are in `assets/ipc2/NOTICE.txt`.
  The expected resource SHA-256 is recorded in `docs/OPTIONAL_ASSETS.json`.
  Without the resource, that calculation reports a missing-model error; no substitute result is invented.

The public source is not a claim that a clean checkout alone reproduces the official
one-file Windows binary. That binary additionally binds approved numbering resources,
its build environment, and the release asset receipt. The stale internal `uv.lock`
was not exported: it did not describe version 0.5.16 and could not be regenerated
from the available offline cache. Install declared requirements when developing
from this repository; exact reproducibility remains a separate task.

## Contributing

Keep changes limited to application code and synthetic tests. Never commit real
server profiles, passwords, SSH keys, private biological sequences, structures,
prediction output, logs, or local environment directories. Run the regression tests
and static checks before proposing a change. Describe separately what was verified
locally and what still requires a configured prediction service or installation test.

# Validation for the first public source export

Validated on 2026-09-10 for KYNO 0.5.16.

## Public checkout

- Windows / Python 3.11 regression suite: **514 passed, 2 skipped**.
- Ruff checks passed for `src`, `tests`, and `scripts/run_desktop.py`.
- Mypy passed for all **64 source modules**.
- Source and launcher byte-compilation passed; launcher `--help` passed.
- Static internal imports were checked against the exported module closure.
- The final export was reviewed for local account paths, credentials, internal
  service addresses, and long biological sequence literals. Published fixtures
  use synthetic inputs, mock credentials, and documentation addresses.

These results were obtained from the exported source using an existing development
environment. GitHub Actions independently installs the declared development
dependencies and runs the public suite on Windows. Check the current commit's
Actions result for that independent run; the local results above do not assert a
future CI outcome or exact dependency reproducibility.

Windows test runs use `PYTHONUTF8=1` so subprocess JSON containing Chinese labels
can be printed and decoded consistently on English and Chinese Windows. The first
GitHub run exposed a cp1252 stdout encoding failure after the summary JSON had
already been written successfully. A local cp1252 reproduction confirmed the
cause; the same unmodified scoring test passed with UTF-8 mode. Application and
scoring code were unchanged by this CI environment correction.

The subsequent Windows CI test step passed all **516 tests** and Ruff passed.
The optional, untyped ANARCII dependency is covered by a module-specific mypy
missing-import override so the base development environment can be checked without
installing the production model stack. Strict checking remains enabled for the
application modules; actual numbering still requires the separately installed tool.

## Windows release

The corresponding installer is published in the separate
[v0.5.16 release](https://github.com/w2386411651-lang/windows-release-channel/releases/tag/v0.5.16).
The release contains exactly the installer, `release_receipt.json`, and
`SHA256SUMS.txt`. Anonymous HTTPS downloads were verified against their complete
local SHA-256 digests and byte lengths after publication.

`KYNO-Setup-0.5.16-x64.exe`:

```text
SHA-256: f51133de8a69c58327634213c7840e81f537794b43475afed3e3ec7233ed017a
Bytes:   260247958
```

The installer contains the application license, third-party notices, and the
explicitly listed upstream license texts. These notices are not a complete binary
software bill of materials. Third-party components retain their own license terms.

## Limits

No production prediction service, real scientific input, or remote job was used by
the public regression suite. These checks do not validate model accuracy, binding,
affinity, or clinical outcomes. A clean virtual-machine installation and upgrade
acceptance test has not been completed for this release. Optional model resources
and the distributed executable's full build environment are outside this source
export; see [source scope](SOURCE_SCOPE.md).

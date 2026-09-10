# KYNO third-party notices

This notice inventory accompanies KYNO 0.5.16. It records license texts from the
main packages in the build environment inspected on 2026-09-10. It is not a complete
software bill of materials or a claim that every installed optional package is
included in a particular executable.

The KYNO application source is licensed under the root [MIT license](../../LICENSE).
Third-party software retains its own copyright and license terms; KYNO's MIT
license does not replace those terms. The existing KYNO copyright line contains
the year 2026 but does not name a copyright holder. This inventory does not invent
an ownership attribution.

The public source release declares dependencies and includes these license texts.
It does not vendor a Python environment, model weights, external prediction
engines, private sequences, prediction results or server credentials.

## Windows distribution facts

The Windows build explicitly collects ANARCII 2.0.8, including six packaged
classification/numbering model files, and imports PyTorch. These support sequence
numbering and do not constitute a bundled Boltz prediction service. The external
Boltz prediction runtime and its prediction weights remain separately installed.
The build also explicitly collects tkinterdnd2, certifi and the Sun Valley theme.
Other entries below are present in the inspected build environment; the final
executable's archive must be checked to establish their actual inclusion.

ANARCII's installed `LICENCE` states BSD 3-Clause, copyright 2025 University of
Oxford. Its metadata does not supply a short license expression, but it does name
that license file. The former statement that its license was unknown is obsolete.
The former blanket statement that PyTorch and all model weights were never bundled
was also inaccurate for the ANARCII numbering dependency.

## License inventory

The exact notices, including upstream copyright lines, conditions and disclaimers,
are in [assets/third_party_licenses](../../assets/third_party_licenses/manifest.json).
Each row below identifies a version actually inspected. Short license labels are
navigation aids; the retained texts are the authoritative notices for this inventory.

| Component | Inspected version | License evidence / retained material |
| --- | --- | --- |
| PyYAML | 6.0.3 | MIT |
| Gemmi | 0.7.5 | MPL-2.0 |
| NumPy | 2.4.6 | BSD-3-Clause, 0BSD, MIT, Zlib and CC0-1.0; main and nested component notices retained |
| Biopython | 1.88 | Biopython License Agreement |
| Pandas | 3.0.5 | BSD 3-Clause |
| openpyxl | 3.1.5 | MIT; original `LICENCE.rst` retained |
| XlsxWriter | 3.2.9 | BSD 2-Clause |
| Pillow | 12.3.0 | MIT-CMU; distribution license also includes bundled component notices |
| tkinterdnd2 | 0.6.2 | MIT |
| TkDND | Included with tkinterdnd2 0.6.2 | Original copyright and distribution notice from the bundled Windows Tcl script |
| Sun Valley ttk theme | 2.6.1 | MIT |
| Paramiko | 4.0.0 | LGPL-2.1 |
| certifi | 2026.7.22 | MPL-2.0 certificate-bundle notice |
| ANARCII | 2.0.8 | BSD 3-Clause; copyright 2025 University of Oxford |
| ANARCI | 2026.2.13.2 | BSD-style three-clause license and separate MUSCLE public-domain notice |
| ImmuneBuilder | 1.2 | BSD 3-Clause |
| OpenMM | 8.5.2 | Exact upstream version's `Licenses.txt`, `LGPL.txt` and `GPL.txt`; the wrapper metadata alone is not a complete description of the native libraries |
| PyTorch | 2.13.0 | Apache-2.0, Apache-2.0 with LLVM exception, BSD-2-Clause, BSD-3-Clause, BSL-1.0 and MIT; main and nested component notices retained |
| FreeSASA | 2.2.1 | MIT |
| PyInstaller | 6.22.0 | GPL-2.0-or-later with its stated bootloader exception; original `COPYING.txt` retained |
| cryptography | 50.0.0 | Apache-2.0 or BSD-3-Clause; both original license texts retained |
| bcrypt | 5.0.0 | Apache-2.0 |
| PyNaCl | 1.6.2 | Apache-2.0 plus the bundled libsodium notice |
| Jinja2 | 3.1.6 | BSD 3-Clause |
| Python | 3.11.15 | Installed runtime's complete `LICENSE.txt` |
| Tcl | 8.6.12 | Runtime patch level verified; exact upstream `core-8-6-12` license notice retained |
| Tk | 8.6 runtime family | Installed runtime's `license.terms` |
| IPC 2.0 | Standalone release 2.0.1 | Existing public-domain notice and publication citations for the converted numerical parameter asset |

For OpenMM, the retained texts come from the official
[8.5.2 license directory](https://github.com/openmm/openmm/tree/8.5.2/docs-source/licenses).
The upstream project describes multiple licenses for different components. This
inventory preserves all three files and does not label the entire native package
as the license of its Python wrapper.

## Closed file manifest

[manifest.json](../../assets/third_party_licenses/manifest.json) identifies every
license file by a path relative to `assets/third_party_licenses`, distribution,
version, source package-relative path, exact byte size and SHA-256. Entries fetched
from the fixed OpenMM tag also record their public source URL. The TkDND notice is
an exact excerpt of the upstream file header and records its source line range.
The manifest intentionally contains no machine-specific absolute paths.

The Tcl notice comes from the official
[core-8-6-12 source tag](https://github.com/tcltk/tcl/blob/core-8-6-12/license.terms),
matching the patch level reported by the inspected Tcl runtime.

The collection contains 156 license/notice text files totalling 748,979 bytes.
The manifest itself is additional to that file count. This collection contains no
library binaries, scientific inputs or model weights. The exact text files were
copied byte for byte, except that the standalone TkDND notice is the recorded exact
header excerpt rather than the rest of its Tcl program.

## Minimal installer payload

An installer can carry the notices without adding public Release assets:

1. Freeze the root `LICENSE`, `THIRD_PARTY_TOOLS.md` and this document with the
   versioned installer inputs.
2. Read the manifest and validate each listed path, byte size and SHA-256 before
   copying that exact closed set to the installer staging area.
3. Include the three documents and `licenses/manifest.json`, then install each
   manifest entry at `licenses/<path>` relative to the application directory.
4. Generate explicit installer file entries; do not recursively include the
   environment, the complete assets directory or unlisted build files.

This describes the notice layout. An implementation must still validate the actual
installer payload and preserve the existing three-asset Release contract.

## Remaining binary verification

- Match the final PyInstaller archive against this inventory and add notices for
  additional bundled libraries or native components. Optional packages being
  installed is not proof that they shipped.
- Preserve the original requirements for LGPL/MPL components, including any
  applicable source-availability and modification notices. This inventory is
  evidence about texts and versions; it does not certify an executable's complete
  license compliance or replace those requirements with MIT.
- External scientific tools with separate terms, including FoldX and Rosetta, are
  not granted redistribution rights by the KYNO source license or this inventory.

Scientific scores and predicted structures remain computational evidence and do
not establish experimental binding, affinity or clinical performance.

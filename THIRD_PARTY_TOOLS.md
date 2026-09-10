# Third-party scientific tools

Runtime versions are detected from the active environment and written to
the selected comparison output directory as `tool_status.json`. The project does not
claim that an optional tool ran merely because it can be imported.

The KYNO application source is covered by the root `LICENSE`. Third-party components
retain their own terms. The versioned notice inventory and exact license-text manifest
are maintained in [Third-party notices](docs/opensource/THIRD_PARTY_NOTICES.md).
The public source repository declares dependencies; it does not vendor the Python
environment, prediction runtimes, or model weights. This is separate from the Windows
executable, which bundles selected runtime dependencies described below.

| Tool | Role in KYINNO | Requirement | Upstream / license |
|---|---|---|---|
| Gemmi | PDB/mmCIF reading, auth/label identifiers, models, filtered analysis copies, heavy-atom neighbor/contact search, Cα superposition and coordinate transforms | Required | project-gemmi/gemmi, MPL-2.0 |
| Biopython | Mature IL-18 sequence alignment and mapping; independent `Bio.PDB.Superimposer` and `NeighborSearch` validation | Required | biopython/biopython, Biopython License Agreement |
| NumPy | Numeric aggregation and epitope centroid calculations | Required | numpy/numpy, BSD-3-Clause |
| Pandas | Candidate/sample tables, CSVs and report tables | Required | pandas-dev/pandas, BSD-3-Clause |
| IPC 2.0 | Offline protein molecular-weight, isoelectric-point and pH-dependent net-charge analysis. KYNO bundles the official public-domain `IPC2.protein.svr19` protein model, converted without retraining from the official scikit-learn pickle to a portable NumPy parameter file. The official `IPC2_protein` optimized pKa scale is retained as an independent comparison and charge model. | Required by the sequence-properties page; offline | Lukasz P. Kozlowski, IPC 2.0 standalone release 2.0.1, Public Domain |
| XlsxWriter | Writes the two horizontal contact-residue Excel workbooks using PyMOL structure numbering and original full-length numbering | Required | jmcnamara/XlsxWriter, BSD-2-Clause |
| ANARCII 2.0.8 | IMGT numbering and CDR/FR annotation; no heuristic replacement. The Windows build collects the ANARCII package and its packaged numbering/classification models. | Bundled numbering provider; execution is reported separately | BSD-3-Clause, Copyright (c) 2025 University of Oxford, as declared in the installed distribution's `LICENCE` file |
| FreeSASA | Optional SASA and total buried interface area, defined as `SASA_A + SASA_B - SASA_complex` in Å² | Optional, recommended | freesasa.github.io, MIT |
| PDBe Arpeggio | Detailed predicted atomic interactions for selected P1/P2 candidates only | Optional | PDBeurope/arpeggio, GPL-3.0 |
| PDBFixer | Explicit-only structure cleanup in a separate copy | Optional, off by default | openmm/pdbfixer, MIT |
| MDAnalysis | Optional cross-validation of the same mapped atoms and distances | Optional, off by default | MDAnalysis/mdanalysis, LGPL-2.1-or-later |
| Boltz / Boltz-2 | Optional external prediction runtime plus imported prediction format: KYNO can prepare protein-protein YAML, invoke an independently installed native/WSL/Ubuntu-server Boltz, stream its log, and import PDB/mmCIF, confidence JSON and PAE/PDE/PLDDT results. The Boltz prediction runtime and its prediction weights are not bundled into KYNO. | Optional external runtime; result import remains available without it | jwohlwend/boltz, MIT |
| PyTorch | Runtime dependency of the bundled ANARCII numbering provider. The Windows build explicitly imports PyTorch and copies its distribution metadata; this does not bundle or run the external Boltz prediction engine. | Bundled into the Windows executable | The installed PyTorch distribution and its nested components carry multiple licenses; retain the exact `LICENSE` and nested notices in the versioned notice inventory |
| Paramiko 4.0.0 | SSH/SFTP transport for the Boltz-2 Ubuntu-server workspace: persistent login, host-key tracking, YAML/support-file upload, command submission and result download. Passwords and private-key passphrases are never persisted. | Required by the Boltz-2 server page; bundled into KYNO.exe | paramiko/paramiko, LGPL-2.1 |
| PyInstaller | Packages the local Tk batch assistant as a standalone Windows executable; never performs scientific calculations | Build-time only | pyinstaller/pyinstaller, GPL-2.0-or-later with bootloader exception |
| Sun Valley ttk theme (`sv-ttk` 2.6.1) | Applies a Windows 11-inspired Fluent visual theme to the local Tkinter interface; it does not read data or perform scientific calculations | Required by the graphical interface; bundled into the executable | rdbende/Sun-Valley-ttk-theme, MIT |
| tkinterdnd2 / TkDND | Local drag-and-drop integration for the Tk interface | Bundled into the Windows executable | tkinterdnd2 is MIT; the bundled TkDND scripts also retain their upstream copyright and distribution notice |
| certifi | Mozilla CA roots used for verified HTTPS update downloads | Bundled into the Windows executable | MPL-2.0; retain the distribution's certificate-bundle notice |
| FoldX 5 | RepairPDB and AnalyseComplex empirical interface-energy terms; never interpreted as experimental ΔG or Kd | Optional, separately licensed | FoldX academic/commercial license applies |
| PRODIGY | Optional coarse structure-based ΔG/Kd estimate, always labelled as an estimate | Optional | project license applies |
| Rosetta InterfaceAnalyzer | Optional interface geometry and empirical score terms | Optional, separately licensed | Rosetta license applies |
| PDBePISA local | Optional local interface analysis; online submission remains disabled | Optional | installation license applies |

No listed geometric or surface metric is an affinity or Kd measurement. Arpeggio interactions,
when available, describe only the supplied predicted structure.

# KYNO

KYNO (Kyinno Intelligent Research Assistant) is a Windows desktop application for
protein prediction task preparation, remote job review, structure-file processing,
and sequence utilities. The desktop, command-line entry point, and Windows update
bridge are open source under the [MIT license](LICENSE).

## Download

Use the [Windows installer release channel](https://github.com/w2386411651-lang/windows-release-channel/releases/latest).
Each release contains the installer, `SHA256SUMS.txt`, and `release_receipt.json`.
The update channel remains separate from this source repository.

For scoring on a Linux server, download the [KYNO Linux scoring installer](https://github.com/w2386411651-lang/KYNO/releases/tag/linux-score-v0.4.1-1). The base CPU installation downloads 21.16 MB of dependencies. The [Linux installation and command-line guide](linux/README.md) covers optional scorers, connecting the Windows client, and building from source.

## Features

- Prepare and review AlphaFold 3, ESMFold2, and Boltz-2 tasks through separately configured services.
- Browse, filter, rank, and export candidate summaries with paginated results.
- Extract prediction structures and confidence files, and convert tables and sequence formats.
- Preserve valid ESMFold2 selections across synchronization and verify downloaded artifacts.
- Keep scientific inputs and results separate from program updates and portable preferences.

Prediction confidence, contacts, and structural scores are computational evidence.
They do not establish experimental binding, affinity, Kd, safety, or efficacy.

## Run from source

Python 3.11 with Tk is the tested development baseline. On Windows:

```powershell
git -c core.longpaths=true clone https://github.com/w2386411651-lang/KYNO.git
cd KYNO
git config core.longpaths true
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe scripts/run_desktop.py
```

The launcher initializes per-user settings without overwriting existing settings.
Use `--runtime-root` and `--research-root` to choose separate test directories.
The server fields start empty; configure accounts you are authorized to use.
The application does not supply a prediction server, shared account, or model weights.

Optional numbering and scientific tools are declared in the `production` and
`af3-analysis` extras and may have platform-specific installation requirements.
The IPC2 SVR19 calculation additionally requires the upstream numerical parameter
resource; this source export omits model resources. See [source scope](docs/SOURCE_SCOPE.md)
before using that calculation or attempting to reproduce the distributed Windows binary.

## Test

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check src tests scripts/run_desktop.py
.\.venv\Scripts\python.exe -m mypy src
```

The checked-in tests use local synthetic fixtures and mocked remote services.
UTF-8 mode lets parent and child Python processes exchange multilingual JSON
consistently on both English and Chinese Windows installations.
Python-level output capture is intentional: native file-descriptor capture can
interfere with Tcl initialization on Windows. No private research fixtures or
production-server acceptance scripts are part of this repository.

## Licenses and third-party components

The application code retains the existing [MIT license](LICENSE). Third-party
components retain their own terms; see [third-party tools](THIRD_PARTY_TOOLS.md)
and [versioned notices](docs/opensource/THIRD_PARTY_NOTICES.md).
The IPC2 implementation retains its upstream public-domain notice and attribution.
No Python environment or model resource is vendored by this source repository.

## 中文说明

这是 KYNO 的公开桌面源码仓库，包括桌面入口、相关命令行功能、更新桥及合成回归测试。
Windows 安装包继续通过独立的公开更新仓库下载。本仓库不包含本机设置、科研序列、
预测结果、内部交接、历史科研批次、生产部署脚本或模型资源。源码和安装包的验证范围
分别记录，不能把公开源码测试等同于真实服务器预测或安装升级验收。

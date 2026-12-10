# 在 Linux 上安装 KYNO 评分器

装好后，服务器可以用 `kyno-score` 给已完成的 KYNO 预测任务评分，也可以通过 SSH 把评分传给 Windows 客户端。安装在 Linux 服务器上执行一次。Windows 客户端连接时使用已装好的评分器。运行结构预测还需要由管理员配置预测引擎、权重和预测提交服务。

## 第一次安装

在新服务器上以**运行预测任务的普通账户**登录。以下步骤在 Ubuntu 24.04 x86-64、Python 3.12 下验证。首次安装需要能访问 GitHub 和 PyPI。若缺少 Python 虚拟环境或 curl，可由管理员运行 `sudo apt install python3.12-venv curl`。

在 MobaXterm 或 SSH 终端复制以下命令。第一行仅在新服务器建立标准程序目录时需要管理员权限。后续命令都用普通账户运行。

```bash
sudo install -d -m 0755 -o "$(id -un)" -g "$(id -gn)" /opt/ai/kyno
mkdir -p "$HOME/kyno-install"
cd "$HOME/kyno-install"
release="https://github.com/w2386411651-lang/KYNO/releases/download/linux-score-v0.4.1-1"
curl -fL --retry 3 -O "$release/kyno-linux.pyz" &&
curl -fL --retry 3 -O "$release/SHA256SUMS.txt" &&
sha256sum -c SHA256SUMS.txt &&
python3.12 kyno-linux.pyz
```

最后看到 `Core scorer ready` 即可使用。默认安装 pDockQ2、cLIS、ipSAE 和两个版本的 ipSAE2。基础依赖共 **21,156,674 字节（21.16 MB）**。只用这些指标时，服务器只下载 NumPy 和 Biopython。

仅用命令行的用户也可以安装在自己的目录。在最后一行加上 `--prefix "$HOME/opt/kyno"`，跳过第一行的管理员操作，并在以下示例中用自己的前缀。Windows 标准评分入口使用 `/opt/ai/kyno/current/bin/kyno`。已有完整 KYNO 服务的服务器请为试装选择新的目录。

## 给任务评分

把第一行换成实际任务根目录，其中应有本批的任务元数据、模型和置信度文件。

```bash
TASK="/data/projects/example/task_001"
export PATH="/opt/ai/kyno/current/bin:$PATH"
kyno-score "$TASK" pdockq2 clis ipsae
kyno-score "$TASK" pdockq2 clis ipsae --status
```

第三行提交多个指标，第四行查本轮手动提交的进度。首次提交要求能识别一个已经完成的任务组。单独一个 CIF 文件缺少这个入口需要的任务信息。服务器接单后可以断开 SSH。重连后原样重试会返回相同的提交记录。模型或评分方法更新后可用 `--round 2` 发起新一轮，仍有效的评分会复用。

每个任务的正式评分库在 `<任务根>/analysis/interface_metrics/scores.sqlite`，MobaXterm 左侧文件面板可直接定位。Windows 用户也可在任务评分页选择 **导出 → 正式评分表**。评分器自检可运行 `kyno doctor`。

## 按需添加功能

在保存 `kyno-linux.pyz` 的目录里运行。每次用相同的安装前缀。以下是分别从空缓存安装一项时的下载量，含基础评分依赖，按十进制计量，已有的相同文件会复用。

| 需要的功能 | 安装时添加 | 首次下载 | 服务器还需要 |
| --- | --- | ---: | --- |
| 基础评分 | 默认 | 21.16 MB | Python 3.12 与 venv |
| 读取 ESMFold2 的 PyTorch 置信度张量 | `--with esmfold2` | 207.52 MB | CPU 版 PyTorch 由程序下载 |
| VoroIF-GNN v2 | `--with voroif` | 286.58 MB | 系统 R 与 Rscript，Ubuntu 可安装 `r-base-core` |
| ABAG-Rank | `--with abag_rank` | 382.80 MB | CPU 版 PyTorch 和模型权重由程序下载 |
| DeepRank-Ab | `--with deeprank_ab` | 2.63 GB，另加 CPU 容器镜像 | 可用的 Docker Engine，运行账户能执行 `docker info` |

例如，同时安装 VoroIF-GNN 和 ABAG-Rank，再提交这两项评分：

```bash
python3.12 kyno-linux.pyz --with voroif abag_rank
kyno-score "$TASK" voroif abag_rank
```

加 `--plan` 只显示该组合的下载量。每个外部评分器安装时都要实际跑出测试分数才登记为可用。安装依赖、权重和验证文件从固定的上游版本下载，逐文件核对 SHA-256。DeepRank-Ab 的 Docker 镜像固定到官方摘要。实际评分使用服务器本地文件。

ABAG-Rank 作者将代码以 MIT 发布，预训练权重及示例以 **CC BY-NC 4.0** 发布。商业用途请先核对权重授权。各外部工具的来源和条件见 [ABAG-Rank 权重许可](https://github.com/tadteo/ABAG-Rank/blob/259788ae97bd4407cdd7dccc32d330bfb97e60a8/LICENSE.weights-and-examples)、[VoroIF-GNN](https://github.com/kliment-olechnovic/voroif-gnn-v2-app/tree/c9f0be185b7cf86025c18fe8629dac32c902ee72) 和 [DeepRank-Ab](https://github.com/haddocking/deeprank-ab)。

## 配置、缓存和自动评分

- `current/` 指向当前 KYNO 程序，`envs/` 保存 CPU 运行环境，`tools/online/` 保存外部评分器及其验证记录。
- 下载缓存默认在 `~/.cache/kyno/downloads/`，遵循 `XDG_CACHE_HOME`。可用 `--cache /path/to/cache` 指定新位置。下载中断后，原样重跑，支持续传的上游会从已收到的位置继续。已经验证并安装的相同版本会复用。
- 自动 pDockQ2 是可选服务。启用前，在 `/opt/ai/kyno/config/server.json` 的 `scheduler.locations` 填实际任务位置。例如任务是 `/data/projects/group1/task_001` 时，可设为 `[["/data/projects", "*/*"]]`。首次安装的目录列表为空。以运行任务的账户执行以下命令，启用后识别符合条件的新完成任务。

```bash
mkdir -p "$HOME/.config/systemd/user"
ln -s /opt/ai/kyno/current/systemd/kyno-auto-pdockq2.service "$HOME/.config/systemd/user/kyno-auto-pdockq2.service"
systemctl --user daemon-reload
systemctl --user enable --now kyno-auto-pdockq2.service
systemctl --user is-active kyno-auto-pdockq2.service
```

服务模板使用标准前缀。自定义前缀请在用户服务中调整 `ExecStart`。需要在退出登录后持续运行时，请管理员为该账户配置 systemd linger。

## 从 GitHub 源码构建

下载这个发行标签的源码，解压后进入仓库根目录。源码中的 `linux/program/` 包含评分器、任务识别、队列、桌面读取接口和用户服务；`linux/installer/` 包含安装代码、上游地址和校验值。打包只需 Python 标准库。以下命令生成本地安装程序并运行：

```bash
python3.12 linux/build.py --output dist-linux
cd dist-linux
sha256sum -c SHA256SUMS.txt && python3.12 kyno-linux.pyz
```

[公开发行与安装附件](https://github.com/w2386411651-lang/KYNO/releases/tag/linux-score-v0.4.1-1) · [Windows 客户端](https://github.com/w2386411651-lang/windows-release-channel/releases/latest)

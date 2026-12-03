# Windows 本地 App 工坊（开发）

原 Windows Flutter 客户端从 **设备 → App 工坊** 打开 App 工坊。左栏把真实的
NanoUI 预览帧贴到设备仪表盘所用的同一块 3D 手表与 OLED 表面上。右栏内嵌官方
OpenCode Web UI。OpenCode 与 A7 SDK 运行在各自独立的 WSL Docker 容器中，均无
手表访问权限。预览、构建和离线检查都不会打开设备。可选的、显式的 A7 写入使用
现有的 Windows 宿主 CLI，绝不使用容器。

<a id="docker-readiness"></a>
## Docker 就绪引导（Windows 客户端）

Windows 左栏顶部有一张“Docker 打包环境”卡片，只在本地工坊（`LocalSdkWorkshopRuntime`）
出现。它按以下顺序检查，并把结果直接告诉用户：

- `cliMissing`：受控安装路径和自定义 `PATH` 中都没有找到 docker 命令，显示 Docker
  官方 Windows 安装说明链接；不下载、不运行安装器。若刚安装或改过 `PATH`，提示重启
  App，不根据网络结果猜“未安装”。
- `desktopStopped`：找到 Docker Desktop（`Program Files` 或 `%LOCALAPPDATA%` 下的
  固定路径）但引擎没有响应。按钮只用该已知路径启动 `Docker Desktop.exe`，然后按固定
  间隔有界轮询；超时后明确提示，不会无限等待。
- `engineStarting`：`docker info` 超时或返回启动中的文字，提示稍后重新检查。
- `engineUnavailable`：docker 命令存在但引擎报错，显示首行错误，并允许启动已安装的
  Docker Desktop。
- `windowsContainers`：`docker info --format {{.OSType}}` 返回 `windows`。只提示用户
  自己切换到 Linux 容器，不替用户改 Docker context。
- `ready`：引擎为 Linux 容器。这里只表示打包环境可用，**不表示工坊后端已启动、镜像
  已下载或手表已连接**。

路径查找不使用 `where.exe`，也不搜索当前目录：先检查固定的 Docker 安装绝对路径；
自定义 `PATH` 只接受带盘符的本地绝对目录，空项、相对项、UNC 和 device 路径全部跳过。
打开安装页同样使用 `%SystemRoot%\System32\rundll32.exe` 的绝对路径。无法可靠识别时只
提示官方安装路径或重启 App，不会执行裸命令名。

检查完全在本机进行：不访问网络，不安装软件，不改 WSL、防火墙、Docker context 或
手表。测试通过注入 `DockerReadinessProbe` 绕过真实进程：

```dart
WindowsDockerReadinessCard(probe: fakeProbe, isWindows: true)
```

页面只在本机 Windows 运行时接入，测试可用
`LocalSdkWorkshopPage(showDockerReadiness: true, dockerReadinessProbe: fake)`。
实现位于 `apps/mobile/lib/presentation/pages/home/windows_docker_readiness.dart`。
以后接入单端口 CLI 契约时，优先替换 `WindowsDockerReadinessProbe.check()` 的探测命令，
或实现同一 `DockerReadinessProbe` 并注入；卡片状态和用户操作不需要改。

<a id="firmware-releases"></a>
## 固件发布

工坊从 GitHub Releases 读取已发布的固件。每个 release 必须携带一个
`manifest.json`；格式、写入方案以及只读的 `CRABIT:INFO` 设备身份定义见
[firmware-release.md](firmware-release.md)。发布前先校验 manifest：

```powershell
python sdk/workshop/firmware_release.py manifest.json --summary
```

宿主侧代码位于 `sdk/workshop/firmware_update.py`。它读取已安装的身份，规划一个
release 将写入什么，把选定的单元暂存到全新目录，并交给
`tools/crabit_sdk.py flash`。`probe` 和 `plan` 都是只读的；`stage` 只下载并
校验；`flash-a7`、`flash-bw16`、`flash-full` 和 `flash-dfu-full` 是仅有的写入
子命令，且都不会重试。

```powershell
python sdk/workshop/firmware_update.py probe
python sdk/workshop/firmware_update.py plan --tag v0.3.0
python sdk/workshop/firmware_update.py stage --tag v0.3.0 --role app
python sdk/workshop/firmware_update.py flash-a7 --stage <dir> --expect-serial <serial>
```

`flash-a7` 和 `flash-bw16` 的 `--expect-serial` 会在调用现有写入器前连续做两次
只读探测；两次不一致、或与请求绑定的手表不一致时，写入器不会被调用。这只能覆盖
两次探测之间的换表；如果有人在写入已开始后物理换表，现有协议无法完全检测，仍需
由操作者保证接线和现场。序列号比较忽略首尾空白和大小写。

对 `CRABIT:INFO` 和 A7 协议都不响应的手表会被报告为 `legacy`；报告非 `a7` 方案
的手表也按非 A7 处理。对这两种情况，`plan` 返回 `needs_full_flash: true`，而不是
A7 步骤。`full-image` 指明将要写入的整机镜像（优先 release 的 `full` 产物，否则
本地 `build/a7-first-flash/image` 镜像，再否则 stock `build/first-flash` 兜底，
两者都由相邻的 `SHA256SUMS.txt` 固定）；`flash-dfu-full` 只接受已经枚举到的 ROM
DFU，并运行 `tools/flash_stm32_dfu.py --erase-all`：

```powershell
python sdk/workshop/firmware_update.py full-image --local build/releases/0.3.0-local.1
python sdk/workshop/firmware_update.py flash-dfu-full --local build/releases/0.3.0-local.1 `
  --serial 208F398D4834 --sha256 <整机镜像SHA-256>
```

整板模式会整片擦除（不保留 Store/Settings），只适用于平铺整机镜像。上面的写入示例
不是授权：仅在用户明确批准对指定手表使用指定产物做整片恢复后才可执行；不能通过
工坊创作 AI 的 `flash` 触发，也不能作为增量更新失败后的自动回退。优先使用的
`build/a7-first-flash/image/crabit_a7_st.elf` 刷完会回报 `a7`/布局 3，之后可走
A7 增量更新；`build/first-flash` 的 stock 镜像只用于恢复旧表。两者都不写 BW16。

随附 BW16 镜像的 release 还会固定 Realtek RAM loader 的
`bw16.flashloader_sha256`；工坊在任何擦除之前，会测量本地
`imgtool_flashloader_amebad.bin` 是否与该固定值一致。
工坊以 921600 波特传输 BW16 镜像。写入前先对同一 USB 序列号执行仅加载到 RAM 的
高速预检；预检失败则不擦写，也不自动降速重试。

Android 本地验收包在构建前设置环境变量 `CRABIT_BW16_LOADER`，指向现有
Realtek `ameba_d_tools/1.1.3/imgtool_flashloader_amebad.bin`，再执行既有的
`flutter build apk` 命令。Gradle 仅接受 4,688 字节、SHA-256 为
`9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55` 的文件，
打包为 Android asset `bw16/ram_loader.bin`；运行时再次校验后才生成双芯片写入计划。
未设置变量的构建不包含加载器，并移除该生成目录中的旧副本，不能用于 BW16 正常更新。
加载器不是每次构建的 BW16 主程序/扩展区镜像，不应从产物中挑选一个镜像替代。
此二进制来自仓库外厂商工具，未纳入源码；本地验收打包不代表公开分发许可已确认，
对外发布前仍须按 `THIRD_PARTY_NOTICES.md` 完成授权核查。

首次发布之前，`firmware_bundle.py` 会从现有构建输出构建相同的扁平目录；加上
`--local <dir>` 会让版本目录、规划器和写入器读取它而不是 GitHub：

```powershell
python sdk/workshop/firmware_bundle.py --app <a7 build dir> `
  --version 0.3.0-local.1 --channel dev --out build/releases/0.3.0-local.1
python sdk/workshop/firmware_update.py plan --local build/releases/0.3.0-local.1
python sdk/workshop/firmware_update.py stage --local build/releases/0.3.0-local.1 --role app
```

两半都可以来自固定构建镜像，因此不需要 Windows 上的 STM32 或 Realtek 工具链。
`sdk/container/local_app.py build-a7` 导出 A7 对，`build-bw16` 导出 `--bw16`
接受的 BW16 对文件夹；页面上的 **② 打包两块芯片的固件** 按钮会为当前冻结草稿运行
两者，并让 **③ 选择版本，烧录到手表** 指向结果。固件工程草稿用 SDK 预览，但两颗
芯片正式打包时都不注入 SDK App：STM32 用正常表盘入口，BW16 保留游戏目录，不带
示例秒表。冻结的固件源码仍决定两颗芯片各自包含哪些作品。独立 SDK App 草稿仍走
原来的 SDK App 构建路径。参见[容器指南](../container/README.md)。

<a id="run"></a>
## 运行

### Windows 安装候选

安装器是单个 x64 `.exe`，内含 Python 和串口依赖。普通候选的工坊首次启动需要可用的
Docker Desktop Linux 引擎和互联网连接：App 从随包构建上下文准备并缓存 SDK 镜像，
不要求用户安装 Python、克隆仓库或导入镜像。安装器检查 WebView2；缺少时引导到
Microsoft 下载页。Visual C++ x64 Runtime 缺失或过旧时，安装器经用户同意从
Microsoft 下载固定版本、校验 SHA-256 并请求管理员批准安装；需要联网。
下载失败、取消或需要重启时不会启动 App，按提示重试；静默安装不自动安装运行库。

从 `apps/mobile` 运行
`flutter build windows --release --dart-define=CRABIT_WORKSHOP_SINGLE_OWNER=true`。
不要为安装候选指定开发机的 `CRABIT_WORKSHOP_ROOT`、`CRABIT_WORKSHOP_LAN_STAGE`
或 `CRABIT_WORKSHOP_SDK_IMAGE`，让 App 从安装目录查找运行时，并在用户目录初始化工程。

制作候选时，用 `tools/stage_workshop_python.py` 将官方 CPython 3.13.10 Windows
embeddable ZIP、pySerial 3.5 wheel 和同版源码压缩包装入 `workshop-runtime/python`；
脚本校验三个输入的 SHA-256，并随 wheel 保留源码压缩包中的许可文本。其余输入就绪后，
用 `tools/build-workshop-installer.ps1` 和 Inno Setup 编译。普通候选不含预建 SDK 镜像
或 Realtek RAM loader；App 从本机准备的镜像提取并校验 loader。安装器可生成不代表
可以对外分发；须另行审查对应源码、构建上下文和二进制内容。
公开候选须能从对应的公开提交重建，不能拿开发机混合打包的候选代替。当前 Windows
程序仍包含 `flutter_blue_plus`；在其分发条款与项目许可的兼容性确认、随包 3D
模型及生成字体的来源核对完成前，只用于本地验证。

在安装包根目录保留 Flutter 的 `data/flutter_assets/NOTICES.Z` 和项目许可文件。
将所用 Inno Setup 编译器同目录的 `license.txt` 原样放到 `licenses/Inno-Setup.txt`。
核对 `WebView2Loader.dll` 与构建使用的 Microsoft.Web.WebView2 NuGet 包中
`runtimes/win-x64/native/WebView2Loader.dll` 一致，再把该 NuGet 包的
`LICENSE.txt` 原样放到 `licenses/WebView2Loader.txt`。这两份声明不涵盖用户另行安装的
WebView2 和 Visual C++ 运行库；普通候选不内置这两个运行库。

发行包的宿主、SDK 上下文及 starter 必须用同一次 staging 生成，不能直接使用工作区：

```powershell
python tools/stage_workshop_release.py <仓库路径> <完整40位已审查提交号> <仓库外的新目录>
```

运行经过审查的 staging 工具；它通过 `git archive` 读取该提交，拒绝不安全的
Windows 路径、链接和名称冲突，不读取工作区的已修改、未跟踪或忽略文件。
输出 `workshop-runtime`、`sdk-build-context`、`workshop-starter` 和 `manifest.json`，
后者记录提交号及三部分每个文件的 SHA-256。starter 只选固件、库、SDK 起步材料和
项目元数据，并要求该提交带有项目许可文件。STM32 Drivers 和 Middlewares 由 SDK
镜像提供，不重复放进可编辑工程。可以在填入其他产物前执行
`python tools/stage_workshop_release.py <输出目录> <相同提交号> --verify`，
核对文件集合和哈希并保留清单；清单不是签名，后续修改或添加文件必须另外核验。
将 `workshop-runtime` 复制到待打包目录，把 `sdk-build-context`、`workshop-starter`
复制到该运行目录，再填入 `python`。调用安装器脚本时，用 `-SourceStage` 指定原始
staging 输出、`-Revision` 指定同一提交；脚本用构建机 Python 核对实际打包内容。
用 `-VCRuntimeMinimum` 指定实际 Windows App 构建所用 MSVC 工具版本或更高的运行库
下限（四段数字，例如 `14.43.34808.0`）；从对应 Windows 构建的 CMake 编译器路径核对。
固定的 Microsoft x64 安装程序为 14.52.37029.0，SHA-256
`9c02c9ed120f671b900e6b9471d890e3b2414117a7e53f4ae2e855466fa2b7c9`。
2026-12-01 从 [Microsoft 官方 x64 链接](https://aka.ms/vc14/vc_redist.x64.exe)
跳转到脚本中的固定下载地址，Windows Authenticode 验证发布者为 Microsoft Corporation。
普通候选不包含该文件；更新固定版本时须重新核实来源、签名、哈希及版本，并同步
`build-workshop-installer.ps1` 的上限。若构建工具版本高于固定版本，打包会失败。
单独的 `stage_workshop_host.py` 和
`stage_workshop_sdk_context.py` 仍可用于开发，但不提供发行输入的提交来源保证。

#### 离线验收候选

目标是已经安装 Docker Desktop 的 Windows x64 电脑断网后也能启动本机工坊、
预览并生成 STM32/BW16 双芯候选。Docker Desktop 本身不随包分发；
在线模型、网页搜索等远程服务仍需网络。

从已核验的 Linux/amd64 SDK、OpenCode 基础及工坊创作镜像，分别按完整镜像 ID
执行 `docker image save`（不使用标签），将 gzip 压缩后的归档放到包根目录的
`workshop-images/`，文件名分别为 `workshop-sdk.tar.gz`、
`workshop-author-base.tar.gz`、`workshop-author.tar.gz`。SDK 镜像的
`crabit.sdk.context` 标签必须与本次随包 SDK 上下文指纹一致。
Windows 构建使用 `--dart-define-from-file=<pins.json>`，安装器构建使用
`-OfflineImagePins <pins.json>`。同一个 JSON 的键为
`CRABIT_WORKSHOP_OFFLINE_{SDK,AUTHOR_BASE,AUTHOR}_{SHA256,IMAGE}` 展开的六项；
`SHA256` 值为归档的 64 位十六进制哈希，`IMAGE` 值为完整 `sha256:` 镜像 ID。
App 将缺少的固定镜像从本地包导入 Docker，不回退到拉取或构建。

离线包内置台架验证版本的 STM32CubeProgrammer v2.22.0 CLI 和运行文件，安装到
`workshop-programmer/`，不另装 CubeProgrammer，不自动安装 USB 驱动。
Windows 工坊在确认 A7 增量更新前校验包内 CLI 的哈希并执行 `--help` 检查；
写入时继续核对 CLI 哈希、手表序列号、物理 USB 位置和读回结果。多个串口共用
STM32 的 USB ID 时，必须按 USB 产品描述唯一识别手表；识别不唯一就停止。
CLI 能启动不代表 Windows 上的 DFU 驱动已就绪，也不代表实机写入通过。

受测镜像 ID 使用 Docker Desktop 的 containerd 镜像存储；不能把已有镜像时的
重复导入当作全新引擎的验收。离线包包含完整的 Realtek 工具，不属于普通发布候选；
还须核验镜像和所有随包运行库的分发权、源码与 notice 后才可对外发布。

SDK 上下文以 Dockerfile 的本地 COPY 路径为上界，不模拟 `.dockerignore`：
在选中目录内排除隐藏项、`build`、`CMakeFiles`、`CMakeCache.txt`、Python 缓存、
`.local`、`.env`、`.bak`、`.backup` 和 `~` 结尾的文件；另排除两套固件的原始字体
目录，保留库字体及生成字体和生成源码。相比 `.dockerignore`，这可能保留更多已跟踪
的 SDK 源码；变更 Dockerfile 或这些规则时须复核实际文件清单及双芯片构建。
宿主运行目录只包含后端、更新器和指定的创作参考资料，
不复制整个 `tools` 或 `docs/nanoui`。打包前会用随包解释器运行后端和固件工具的
`--help`，不会访问设备。

### 从源码运行

前提条件：Windows Flutter 工具链、PATH 上的 `nuget.exe`、WebView2 Runtime，以及
WSL 中带可用 Docker 引擎的 Ubuntu-22.04。在同一 WSL 引擎中用本 checkout 构建 SDK
镜像；旧镜像可能不含当前的 A7 布局检查。下面的示例在 PowerShell 中从仓库根目录
运行。另见 [SDK 容器指南](../container/README.md)。

```powershell
$repo = (Get-Location).Path -replace '\\','/'
$dart = (Get-Command dart.bat).Source -replace 'dart\.bat$','cache\dart-sdk\bin\dart.exe'
wsl.exe -d Ubuntu-22.04 -- docker build -t crabit-sdk-a7:workshop -f sdk/container/Dockerfile .
if ($LASTEXITCODE -ne 0) { throw 'Workshop SDK image build failed' }
$sdkImage = wsl.exe -d Ubuntu-22.04 -- docker image inspect --format '{{.Id}}' crabit-sdk-a7:workshop
if ($LASTEXITCODE -ne 0) { throw 'Workshop SDK image not found' }
$flags = @(
  '--dart-define=CRABIT_LOCAL_SDK_WORKSHOP=true'
  "--dart-define=CRABIT_WORKSHOP_ROOT=$repo"
  "--dart-define=CRABIT_WORKSHOP_DART=$dart"
  "--dart-define=CRABIT_WORKSHOP_SDK_IMAGE=$sdkImage"
)
Push-Location apps/mobile
flutter run -d windows @flags
Pop-Location
```

要在已有 Crabit 客户端运行时并行进行桌面验收，可在 `apps/mobile` 下使用
`flutter run -d windows -t lib/main_sdk_workshop.dart @flags`。这会直接打开同一个
工坊页面，而不会获取常规客户端的设置数据库锁，也不会打开设备仪表盘。

在全新的 Docker 缓存上，先在栏内开始编写之前预拉取
[固定 OpenCode 镜像](opencode_local.md#fixed-distribution)，以免首次下载耗尽就绪
超时。

<a id="lan-development-backend"></a>
## LAN 开发后端

同一 LAN 上的手机可以通过一个长期运行的后端使用同一工坊，而不依赖桌面运行时的
WSL 子进程。在 WSL 中带项目会话运行它（`version_store.py session --project`）：

```bash
# Trusted private LAN only:
python3 -B sdk/workshop/backend.py serve --draft /abs/session-... \
  --host 0.0.0.0 --port 8770 --image sha256:<64 hex> --pair-code 123456

# Anything reachable from the internet: keep it on loopback and tunnel.
python3 -B sdk/workshop/backend.py serve --draft /abs/session-... \
  --host 127.0.0.1 --port 8770 --image sha256:<64 hex> \
  --pair-code "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

它会打印一行 JSON，包含 API 地址、访问码以及 OpenCode URL/配对 URL；密码绝不会
被打印。`--host` 是绑定地址，通配绑定会公布主 IPv4 地址，该地址必须能从手机访问
（WSL2 NAT 还需要 Windows 端口转发）。

不要为通配绑定在互联网上做端口转发；参见
[绝不要暴露后端端口](#never-expose-the-backend-port)。默认模式仍可用
`--pair-code` 的 1–64 个可打印 ASCII 字符（六位数字只是 LAN 便利码）；
`--lan` 要求至少 16 个字符并默认隐藏令牌，见下一节。`--image` 也可来自
`CRABIT_WORKSHOP_SDK_IMAGE`；没有它时，构建/归档路由返回 409。

<a id="windows-app-one-click-lan"></a>
### Windows App 一键模式（`--lan`）

这是 Windows App 一键开启 LAN 工坊的后端切片。后端本身仍只处理**已有 stage 和固定
image** 的工程：它接收一个已经存在的工程草稿和镜像，不负责从 Git checkout 初始化
工程、打包运行时、GUI 或安装引导。Windows App 会在首次开启前，用当前 checkout 的
一个明确本地提交创建这个 stage（见下文接线）。

```powershell
# The App writes {"pair_code":"<long token>"} to the child's stdin.
python sdk/workshop/backend.py serve --lan --host 192.0.2.1 --port 8770 `
  --draft ./session-example `
  --image sha256:<64 hex> --pair-code-stdin
```

- `--lan` 必须同时给出一个**具体的私网** `--host`，以及 `--image`。通配地址、
  loopback、公网地址和主机名都会被拒绝，端口绑定失败也不会回退到别的接口。
  `--advertise` 若出现必须等于 `--host`；`make_server()` 也不接受别的绑定地址，
  所以 LAN 参数不会静默扩宽。App 选择哪个 LAN 地址，服务就只出现在哪个地址上。
- `--lan` 的访问令牌必须至少 16 个可打印 ASCII 字符。没有显式令牌来源时，后端
  生成 `secrets.token_urlsafe(32)`，但**默认不打印**；启动行的 `code` 为
  `***`。不要回落到六位数字，也不要把长 token 放进 argv。
- GUI 的私有管道契约：App 生成令牌，向子进程 stdin 写**一行**有界 JSON，
  例如 `{"pair_code":"..."}`（上限 4096 字符，只接受这一个键），再用
  `--pair-code-stdin` 启动。错误不会回显该值，测试也不打印令牌。显式
  `--pair-code` 仍可用于人工 CLI，但不应作为 App 的传递方式。
- 默认服务只把 API 端口开放到 LAN，**不启动 OpenCode 创作容器**：LAN 默认
  不提供创作。冻结改为在既有 work lock 内直接调用现成的
  `opencode_local.freeze_snapshot`，也就是 `workspace.py project-freeze` 的
  相同快照与前后源摘要校验契约；失败时不留下候选或 stage。dev 模式的
  `Session.freeze`（idle → pause → 复制 → unpause）保持原语义。
- 默认 LAN 和单独使用 `--authoring` 时不暴露 OpenCode 网页。所有 LAN 模式
  的启动行都没有 `opencode` 字段。默认及非共享文字模式不开放 OpenCode 自己的
  配对、终端、shell、凭据或配置接口；下述 `--author-web` 模式另有受限账号连接路由。
- 非共享文字模式使用显式 `--lan --authoring` 增加这一轮草稿的文字创作：仍只绑定用户选定的
  一个私网地址，仍用固定镜像和长令牌；OpenCode 容器**只发布到 loopback**，由
  后端在第一个已鉴权聊天请求时惰性启动。容器保持非 root、只读根、无设备，并沿用
  托管编辑策略。手机只得到
  `POST /api/chat/start`、`GET /api/chat/messages`、`POST /api/chat/message`、
  `POST /api/chat/stop`、`GET /api/chat/status`，以及一条只读提案查询和两条
  提案操作路由；它不能取得 OpenCode 端口或配对链接，也不能提交文件、skill、
  agent、provider 或任意工具参数。此模式只向模型暴露一个受限的
  `propose_phone_write`，它只能登记“建议用户打开 OTG 写入”的提案；OpenCode
  没有 `preview`、`trial_build`、`publish` 或 `flash`。手机只能编辑同一草稿，
  再通过普通路由预览、冻结和打包；提案本身不构建、不规划、不写表，也不会接触
  桌面 OpenCode、Android USB 或 WebView 的 JS 桥。`--authoring` 在 `--lan`
  之外会被拒绝，默认 LAN 的能力清单仍是 `preview`、`freeze`、
  `local-release`。
- 非共享手机文字创作固定使用项目已验证的官方免费模型
  `opencode/deepseek-v4.1-flash-free`，不在手机收集任何 provider 凭据。需要个人
  provider 的 Windows 用户仍使用本机 WebView 栏；免费模型的可用性可能变化。
- **共享原版网页（本机验收，可选）**：LAN 后端另加 `--author-web`；Windows
  工坊构建使用 `lib/main_sdk_workshop.dart`，在原有 Dart defines 上同时加
  `--dart-define=CRABIT_LOCAL_SDK_WORKSHOP=true`
  和 `--dart-define=CRABIT_WORKSHOP_AUTHOR_WEB=true`。勾选「同时开放 OpenCode 创作」
  再启动 LAN。电脑工坊的创作入口显示「打开手机同步创作」，和手机进入同一个工坊
  容器里的同一会话。容器仍只绑定 loopback；先前在本机 WSL 工坊创建的会话不会迁移。
  共享创作（包括未开启手机共享的单 owner 桌面入口）允许 AI 在现有的 OpenCode
  容器内直接运行 shell、联网、安装依赖和编译，不逐次审批；可用 `sudo`，不另开实验容器。
  首次打开创作会下载依赖并缓存创作镜像，之后重复使用；慢网下首次会较久。
  要使用新配置，保存当前工作、等待任务结束后正常退出工坊，再按原入口打开；
  只关创作网页不会换容器。草稿和模型账号保留，容器内临时文件和自装依赖不保留。
  不开 Docker 特权模式，不挂宿主仓库、Docker socket 或 USB；预览/打包仍走原入口，
  烧录仍由执行端确认。预览和打包成功不等于实机验收。
  旧桌面 `flash` 入口和非共享文字创作不改变权限。
  在打开的共享创作页里使用原版 OpenCode 的 Connect 入口连接 **OpenCode Go**；
  电脑日常开发实例的登录状态不会带入工坊。连接后重新打开共享创作页，手机不需要登录。
  桌面就绪面板不再单独放「连接模型账号」按钮；旧非共享模式仍保留
  `openAuthorSetup` 控制命令，供独立入口使用。
  共享创作默认选择 `opencode-go/deepseek-v4.1-flash`，可在 OpenCode 内切换；如果 Go 已连接但服务拒绝
  DeepSeek 请求，检查 [Go 工作区的区域设置](https://opencode.ai/docs/go#enable-restricted-models)。
  桌面和手机的创作网页都使用原版 OpenCode 接口，不按功能过滤。手机配对后可操作
  整个工坊创作实例（包括其会话、草稿和账号配置），只与信任且愿意授予该权限的人配对。
  LAN 网页只在可信网络使用：当前为明文 HTTP。关闭网页不停止容器，结束时在电脑
  关闭局域网工坊。Provider 账号由 OpenCode 服务端存入专用的 Docker named volume
  （默认 `crabit-sdk-workshop-opencode-v1`，可用
  `CRABIT_WORKSHOP_OPENCODE_VOLUME` 指定另一个明确卷名；不接受主机路径），
  设计上容器或 owner 重启后仍保留；关闭只删会话容器和本次租约，不删卷。卷首次使用由固定镜像的
  无网络一次性容器初始化权限，失败则拒绝启动，不退回临时目录。网页 Cookie 仍是
  一次性入口票据，不是 key 存储。卷初始化、SQLite/WAL 和账号重启保留尚未在真实
  Docker 引擎上验收，当前测试使用 mock。虚拟手表支持最多 4 个客户端同时预览；手机和电脑可使用同一
  候选快照，各自运行独立模拟器，按键与关闭操作互不影响，不会另开 OpenCode 会话。
- 网页使用一次性入口和同源 Cookie，通过受限路由读写这一会话；不暴露上游地址、
  密码、配置、文件系统接口、终端或凭据。原版 OpenCode 的 provider 登录/连接路由
  （`/api/provider`、`/api/integration`、`/api/credential`）仍保留，以便在工坊内连接
  模型账号；它们只在一次性入口兑换并携带同源 Cookie 后可访问，未配对请求返回 403，
  返回体按凭据字段脱敏。不要为了收紧路由而删除用户要求的 `/connect` 能力。模型可
  准备预览、打包本地双芯固件、或对最新用户消息里明确指定的已打包版本提出写入建议；
  建议不接触 USB，不规划、不暂存、不写入。手机 App 的检查和明确确认仍是独立步骤。
- 能力协商是新增字段，旧客户端可以忽略。`GET /api/health` 返回
  `mode`（`dev`/`lan`/`local`，后者是 `--single-owner`）、`authoring`（布尔）和
  `features`（字符串数组）。默认
  模式保留完整能力和 `authoring`；`--lan` 的 `features` 只宣告这一轮已验证的
  `preview`、`freeze`、`local-release`，加 `--authoring` 时宣告 `authoring`，
  共享网页模式另宣告 `author-web`。UI 应先读 health；共享模式使用 `/api/chat/web`
  取网页入口，不使用旧文字消息或聊天停止接口。`/api/pair` 不对 LAN 开放。
- `features` 是能力清单，不等于路由清单。现有 Android 客户端在打开工坊时会调用
  `GET /api/versions`，所以该路由在 LAN 下仍保持原行为；`/api/build`、
  `/api/bundle`、`/api/open` 等也没有删除，但它们**不在** LAN 的
  `features` 中，本轮不宣传 Windows 归档、构建或发布能力。
- 启动行是 App 需要的全部连接信息，例如（令牌已隐藏）：

  ```json
  {"ok":true,"app":"crabit-workshop","api":"http://192.0.2.1:8770/","code":"***","mode":"lan","authoring":false,"features":["preview","freeze","local-release"],"version":1}
  ```

  其中没有 OpenCode URL、配对链接或访问令牌。
- 启动失败（例如选择的地址不属于本机、Docker 不可用）和正常关闭都会关闭 API
  socket 并清理内部状态；`SIGTERM`/`SIGINT` 走同一清理路径，不会留下预览锁。
  默认 LAN 不启动 OpenCode 创作容器；预览仍会按需为候选快照启动一个禁网、只读、
  `--rm` 的短生命周期容器。断开预览、关闭后端或等待首帧超时都会在有限时间内
  关闭预览子进程（先关 stdin，超时才强杀）；容器正常退出时由 Docker 删除。
  预览、冻结和 `local-release` 与默认模式共用同一实现与校验。
- **App 侧停机协议**：`--pair-code-stdin` 读完第一行后，App 可以再写一行
  `{"command":"shutdown"}`，或直接关闭 stdin。后端走与 `SIGTERM` 相同的正常
  清理路径。EOF 也能在 App 崩溃时回收子进程。Dart 侧先发命令并等待进程退出，
  只有超过边界后才把强杀当兜底，因此 Windows 的 `TerminateProcess` 不是唯一
  停止路径。

<a id="windows-single-owner"></a>
#### 单实例本机 owner（`--single-owner`，可选）

Windows 免源码验收包用这个入口。包内程序会从旁边的 `workshop-runtime/`
读取运行脚本，首次启动从同目录内的 `workshop-starter/` 初始化手表项目，
不读取开发仓库或未提交文件。初始项目由打包方用 `project_draft.py stage`
从选定版本生成；不要改写其中的文件或换行，否则首启的完整性校验会拒绝。
已有用户项目不会被新版初始项目覆盖。安装包自带 Windows Python，固件编译仍需
Docker Desktop（Linux 容器）；本地验收通过不等同于公开分发许可或实机验收。

Windows 工坊构建加上 `--dart-define=CRABIT_WORKSHOP_SINGLE_OWNER=true` 后，电脑的
创作入口不再需要先开 LAN：

```powershell
# stdin: {"pair_code":"<local owner token>"}, then lan-open / lan-close / shutdown
python sdk/workshop/backend.py serve --single-owner --host 127.0.0.1 --port 8770 `
  --draft <stage> --image sha256:<64 hex> --author-web --pair-code-stdin
```

- owner 只绑定 loopback，启动行 `mode` 为 `local`，不含 `opencode` 字段、上游地址
  或配对链接。桌面创作入口在本机读 `/api/chat/web`，第一次请求才惰性启动唯一的
  受限 OpenCode 容器；桌面和手机进入的是同一容器、同一原始网页和同一 Go 授权。
- 打开手机共享只是给同一个 owner 附加一个私有 LAN 监听，App 通过 stdin 再写一行
  `{"command":"lan-open","host":"192.0.2.1","port":8770,"pair_code":"<新令牌>"}`；
  `{"command":"lan-close"}` 只关闭这个附加监听并撤销手机的入口票据、Cookie、
   实时事件流和预览连接，本机会话与容器继续运行；已经提交给工坊的演示或打包
   可能继续完成，不会因此触发写表。`GET /api/owner/lan` 只在
  loopback 汇报是否已附加。owner 令牌与共享令牌互不通用；共享监听不接受
  `/api/session`、`/api/pair`、`/api/open`、`/api/release`、`/api/build`，
  也不接受上游 OpenCode 端口。关闭 owner 进程（`shutdown` 或关闭 stdin）才结束
  整轮会话；没有 WSL 回落，也不会读取日常 OpenCode 的 home。
- 鉴权只在这次 owner 进程内有效，不会跨进程重启保存；共享关闭后旧手机凭据、
   Cookie 和已连接流立即失效。打开/关闭共享可重复，不重建容器或另一个 App 会话。
- 两端创作都使用同一份 Windows 草稿。该模式不显示旧 WSL 草稿的预览、打包或
  历史；已发布固件的本机入口仍保留。

#### Windows App 接线（本轮范围）

Windows 本地工坊在“Docker 已就绪”后显示一个默认关闭的“局域网工坊（Windows
本地工程）”区。它复用已经配置好的固定 SDK 镜像和 Windows 本地工程快照；快照
不存在时从当前 checkout 创建，但不负责安装 Docker、构建镜像、同步 WSL 草稿或
修改系统设置：

- 启动进程是 **Windows 原生 Python**（`CRABIT_WORKSHOP_PYTHON` 或 `where.exe`
  找到的 `python.exe`），不是 WSL Python。未找到 Python 或固定镜像时直接显示缺少
  的条件；显式配置的 stage 路径不存在也会报错。默认 stage 路径不存在不算错误，
  首次开启时按下面的规则创建。不会退回到 WSL。
- 工程快照优先使用显式路径：编译期 `CRABIT_WORKSHOP_LAN_STAGE`，或环境变量
  `CRABIT_WORKSHOP_LAN_STAGE`。没有显式路径时使用
  `%LOCALAPPDATA%\Crabit\SdkWorkshop\lan\stage`。若该目录不存在，首次开启会用
  `project_draft.py stage --revision <commit>` 从当前仓库的明确本地提交创建独立
  快照；它只读 Git 对象，不复制用户草稿、WSL 私有状态或未跟踪文件。提交可用
  `CRABIT_WORKSHOP_LAN_REVISION` 固定，否则解析当前 `HEAD` 并在 UI 显示短 SHA。
  首次开启包含创建快照，生产启动器一次实测约 74 秒，之后直接复用；实际耗时随
  机器、Git 对象和 Docker 状态变化。
- 私网地址由 App 枚举并让用户选择；只有一个物理私网 IPv4 时才自动选中。存在
  多个地址或只有 VPN/虚拟网卡（Tailscale、WireGuard、WSL、vEthernet 等）时必须
  手动选择，不会静默把手机指向 VPN。端口固定为 `8770`，App 会核对启动行确实
  绑定所选地址和该端口。关闭时先通过 stdin 发送 `shutdown` 并等待进程退出，
  超时才使用有界的强杀兜底。只有唯一物理私网地址时，卡片用一行“开放到 …（自动
  选择）”代替选择器；多个地址或只有 VPN/虚拟网卡时才显示选择器。
- App 生成 32 字节随机令牌，只通过 `--pair-code-stdin` 写入，不出现在 argv、
  启动行、错误或日志。UI 显示后端启动行中的地址和 App 内存中的配对凭据。
- 卡片上的“同时开放 OpenCode 创作”默认不勾选；勾选后启动命令才附加
  `--authoring`，App 也会核对启动行的 `authoring` 与所选值、能力清单和“启动行
  不含 opencode 字段”一致。非共享构建只增加文字聊天；启用
  `CRABIT_WORKSHOP_AUTHOR_WEB` 的共享构建还附加 `--author-web`，通过后端网关提供
  同一会话的网页，不向 LAN 直接开放 OpenCode 容器端口。
  初始为关闭；运行中不能切换该项，下一次开启沿用当前选择。
- 后端运行后，卡片默认只显示二维码、简短的同一 Wi-Fi 提示和关闭按钮；地址与
  配对凭据收在默认折叠的“无法扫码？手动连接”里。工程/提交 SHA、快照路径和固定
  镜像收在默认折叠的“工程与镜像详情”里。二维码生成失败时会主动提示，并直接展开
  手动连接。二维码内容只含本次会话的地址和凭据。
- Android App 的连接页默认先显示“扫描电脑上的二维码”，地址和配对码收在“无法
  扫码？手动连接”里；没有扫码入口的平台仍直接显示手输字段。扫描或连接失败会显示
  原因并展开手输，方便立即重试。其他平台也可手输。二维码等同访问凭据：只应在
  可信的同网段内使用，不要截图、转发或发到聊天里；每次开启都会重新生成，停止后
  旧码失效。
- 默认非共享 LAN 区只开放 `preview`、`freeze`、`local-release`；不开放 OpenCode。手机端读到
  `authoring:false` 后不请求 `/api/chat/*`，① 预览和 ② 双芯打包不受影响；
  缺少 `authoring` 的旧后端仍按完整能力处理。即使 `authoring:true`，写作栏也只
  是收发文字，不加载任何后端网页；启用 `author-web` 的共享模式则打开同一会话网页。
  Android Release 包连上
  后端后，② 显示产物版本，完整清单 SHA-256 收在可展开的详情里。③ 在手机上复用
  该产物；用 OTG 接表后，核对手表和产物、明确确认，才会开始写入。打包不会自动写表，
  LAN 后端也不获得烧录权限。BW16 写入自动使用 App 内置的 Realtek RAM loader，
  正常更新不会要求选择加载器文件；内置组件缺失或校验不匹配时会要求更新 App，
  两个芯片都不会写入。诊断、实验及 ROM 恢复仍只在 Debug 提供。
- 这不声称开箱即用，也不是独立安装器：需要本机 Git checkout、Windows 原生
  Python、已准备好的固定镜像、已安装的 Docker Desktop（Linux 容器），以及手机
  可达、已放行 8770 入站的 Windows 私网地址。Docker 的安装/启动引导见上文
  “Docker 就绪引导”：App 只显示官方安装说明、在你点击时按已知路径启动 Docker
  Desktop、检查 Linux 容器模式；它不自动安装、不替你切换容器类型、不添加防火墙
  规则或修改 WSL。后端只接受私网来源，但这不替代防火墙和同网段信任边界。
- 已验证：生产启动器能从当前 checkout 创建或复用 stage、精确绑定 8770，手输
  地址和凭据可以连接，关闭后释放端口；Windows 原生后端的 loopback
   session/preview 也已实测。Pixel 5 上的 Android Release 已实测从手输配对到
   ① 预览与模拟按键、② 双芯打包、③ 手机端原生校验固件 ZIP；未接表或生成写入计划。
   待验：真实手机相机扫描二维码，以及本次 Release 的 OTG 实写。早期 Android Debug
   的双芯写入实测不替代本次验收。
- Windows App 的一键 LAN 只面向可信的同网段调试，不要暴露到公网或不可信网络；
   LAN 服务会打包固件但不写入手表，也不上传或发布任何产物。手表插在电脑上时，
   Windows 本地工坊原有的 AI 授权烧录仍是独立入口。

#### LAN 验收清单（真实设备）

1. 在 Windows App 选择私网地址，点“开启局域网工坊”，等二维码出现（地址和凭据
   在默认折叠的“无法扫码？手动连接”里）。这一步验证真实按钮、stage 创建/复用和
   后端绑定。
2. 用 Android App 扫描二维码，不手输，确认连接成功。相机实扫是本轮必须新增的
   实机项；手输已在当前基线实测，扫码失败时可先用它确认后端可达。
3. 空闲时确认手机和电脑均显示黑屏的 3D 手表。共享创作中对 AI 说“预览一下”
   （旧本机草稿入口使用 ① 预览），分别操作模型侧键
   （上、下、短按确认、长按返回），确认各自画面和事件独立。关闭一端后另一端
   应仍可操作；模型加载失败时显示重试入口，不回退到 2D。
4. 共享创作中要求 AI“打包并保存版本”（旧本机入口使用 ②），确认出现 release tag；
   展开详情可看到清单 SHA-256。
5. 确认“选择版本写入”可以复用刚生成的产物（旧本机入口使用固件版本区）。
   只读验收停在「固件已核对」，不必连接手表。
   实写验收仅使用明确授权的测试表和产物。若写入失败，请保留现场、联系工程支持，
   不要重试、拔插或复位；正式版不提供恢复，重开 App 不会恢复手表。
6. 关闭预览和局域网工坊，确认进程退出、8770 释放，App 回到未连接状态。不要把
   二维码截图留档。

#### 易用性验收边界

当前本地基线已经具备：Docker 就绪引导（官方安装说明、按已知路径启动、Linux
容器检查）、私网地址枚举与安全默认选择（只有唯一的物理私网 IPv4 才自动选中）、
扫码与手输连接、① 预览、② 双芯打包以及 Android 的 ③ OTG 写入入口。这只是开发机
和受控环境的基线，不等于面向普通用户的易用性验收。

正式对外验收必须由**干净 Windows 上的普通用户**完成：只按 App 内的指示操作，
不读本 README、不打开终端、不自己查 IP/端口/镜像/Python。验收重点：

- 默认只呈现下一步；首次准备有可见进度，失败时给出可以执行的下一步；
- 术语、镜像、路径等技术信息放在“高级”或“详情”里，不挡主流程；
- 相机权限被拒绝、手机与电脑不在同一网段时有明确的恢复提示；
- 不要求用户理解 Docker、WSL、端口或二维码内容。

这项验收尚未执行，不能据此宣称“开箱即用”。

默认模式（不带 `--lan`）保持现有 WSL/LAN 行为：`--host` 仍可用通配地址，
`--advertise` 仍可覆盖显示地址，OpenCode 仍发布在广告地址上，创作路由仍可用，
六位便利码仍默认打印；`--hide-code` 和 `--pair-code-stdin` 也可用（stdin 形式
不打印令牌）。

路由：`GET /api/health`（无需 code）、`GET /api/versions`、`POST /api/freeze`、
`POST /api/build`、`POST /api/local-release`、`POST /api/open`、
`POST /api/release`、`GET /api/bundle?version=`，以及 `/preview?version=`
WebSocket。显式 `--lan --authoring` 另有 `GET /api/chat/status`、
`POST /api/chat/start`、`GET /api/chat/messages`、`POST /api/chat/message`、
`POST /api/chat/stop`，以及 `GET /api/chat/proposal`、
`POST /api/chat/proposal/open` 和 `POST /api/chat/proposal/reject`。默认开发
模式保留 `POST /api/pair` 与
`GET /api/session`；LAN 模式对这两条返回 404。除 health 外的一切都需要
`x-crabit-code` 头，包括 WebSocket；预览发送 1024 字节帧并接受桥的事件消息。
仍把 code 放在 `?code=` 中的旧客户端会得到 400，所以请同时更新 App 和后端。
只接受 loopback、私有 LAN、CGNAT（包括 Tailscale）、链路本地和唯一本地对端；
最多同时运行 4 个预览客户端，每个连接拥有独立模拟器子进程、帧流和按键确认；
容量满时新连接返回 503，关闭连接后释放槽位。

工坊候选默认最多保留 8 个临时 stage。冻结、打开归档或返回作者构建包时，如果容量
已满且没有可回收的候选，后端返回 409，不会登记第 9 个候选；删除失败时磁盘上可能
暂留额外 stage。正在预览、已交给调用方或正在 `release`（释放）的候选不会被容量
回收。作者构建包返回后保留到显式 `release` 或关闭；保存已构建的包不会释放该候选，
满容量下仍可保存，但新的冻结在无可回收候选时会被拒绝。
超额回滚时删除 stage 失败，未删目录会进入进程内待清理记录；之后的准入或关闭会
带可读原因拒绝，清理成功后恢复。该记录不跨进程保留。显式 `release` 删除失败则
保留候选并返回错误。普通容量回收和关闭清理忽略删除错误、不登记待清理，也不保证
目录删除成功。
预览会临时 pin 住候选，`release` 时会标记为正在释放，结束或失败后解除标记；`close_for_exit`
在进程退出时等待已登记工作到有界时限，超时保留尚未清理的候选或暂存目录以及未结束
的会话句柄并如实返回，不在运行中的操作下面删除。

停止工坊会请求关闭所有预览；若等待超时，会输出告警并保留候选快照，避免删除仍在
使用的文件。

手机聊天请求只读取 `{"text": "..."}`，忽略其他字段，去掉首尾空白后长度为 1–4000；响应只
返回 `{"role": "user"|"assistant", "text": "..."}` 的可见文字，丢弃
reasoning、tool 调用和其他消息类型。消息按 `order=desc&limit=100` 取最新
100 条，再按时间正序返回，避免长会话只看到最早的内容。`POST /api/chat/start`
返回 200 只表示 loopback 容器和固定 session 已就绪，并且 OpenCode 实际选中的
就是 `opencode/deepseek-v4.1-flash-free`；模型不符或创建失败会关闭并清理容器。
`/api/chat/start` 用固定后端 session id 创建，重试安全。

容器启动完成后，后端会读取完整的 `docker port` 结果，只接受恰好一条、绑定地址
等于请求的 loopback 地址（dev 模式等于配置的 advertise 地址）的映射；通配、额外
映射、其他地址、无效端口或与请求端口不符都会失败并清理本会话自己的容器。
`/api/chat/stop` 会取消仍在拉取/启动/等待就绪的会话，并且只有在停止和删除都确认
成功后才会返回 `started:false`；Docker 清理失败会返回错误并保留句柄供重试，手机
不会显示“OpenCode 已停止”。长聊天和冻结的阻塞工作不持有 `_chat_lock`，所以
Windows 正常关闭可以先请求取消并完成清理，而不是只能等到超时强杀。

共享工坊通过 `request_flash` 创建绑定版本、摘要、客户端和手表序列号的待确认请求。
助手先说明要写入的版本和目标，用户明确表示“烧这个”或“确认烧录”即可，无需在
当前消息复述完整 tag；工具参数中的精确 tag 由助手从已打包产物读取。
“好了，连上了”等连接状态不代表烧录意图。版本或目标改变后必须重新确认。
创建请求不授予实际写入权限；执行端 Flutter 仍复核产物与手表，并显示人工确认，
AI 没有确认或执行接口。多目标选择、不自动重试和不改投设备的边界不变。

以下为旧非共享模式的手机提案流程；共享模式不挂载该入口。
手机写入提案只由聊天模型通过 `propose_phone_write` 登记，HTTP 没有创建入口。
工具只接受一个精确 tag，可选的 `manifest_sha256` 必须与宿主缓存一致；宿主只在
**当前 LAN 后端**自己的候选列表中解析唯一一个仍然存在、已构建且通过归档校验的
release，缺失、重复或摘要不符都会失败关闭。提案只包含编号、tag、清单 SHA-256
和创建时间，不含路径、URL、凭据或字节。该旧入口从 OpenCode 的 MCP 调用
上下文读取发起会话，并核对该会话最新一条用户消息确实点名了精确 tag；不会使用模型
提供的会话号，也不会回退去查默认会话。整个工坊只保留一条待处理提案；
`GET /api/chat/proposal` 只返回它，`open` 和 `reject` 都要带匹配编号，打开成功
即消费提案，停止聊天、关闭后端或发布/丢弃对应候选会使其失效。工具回调绑定到
创建它的会话代次；停止或重启后的迟到回调会在提案锁内被拒绝，不能写回已结束的
会话。

打开提案后才由手机把后端交回的缓存包交给既有的
`WorkshopAndroidReleaseWrite`：先原生校验 ZIP，再读取手表、显示目标与写入计划，
并沿用原来的用户确认和一次性写入器。手机界面必须显示提案的 tag 和清单 SHA-256，
由用户决定打开或忽略；模型调用、构建、发布或旧提案都不构成写入授权，也不会自动
暂存、规划、写入或重试。Android 之外不显示可用的打开按钮，电脑不代为写入。

<a id="never-expose-the-backend-port"></a>
### 绝不要暴露后端端口

六位 code 是 LAN 便利措施，不是互联网密码。后端会拒绝公网源地址，但端口转发或
公网云地址会让该检查失去意义。把这个端口当作设备控制服务：

- 让后端留在 `127.0.0.1`，并通过加密隧道访问：
  `ssh -N -L 8770:127.0.0.1:8770 user@host`，再让手机或桌面连接到
  `http://127.0.0.1:8770`，或使用 Tailscale/WireGuard 对端。不要直接对 8770 做
  端口转发。
- LAN 文字创作不需要额外的 OpenCode 端口：容器只在电脑 loopback 发布，手机只
  访问后端自己的端口。默认开发模式的 OpenCode 栏仍是单独监听器，需要时同样为
  该端口做隧道或代理。
- 如果无法避免 TLS 反向代理，就在那里终止 TLS（Caddy、nginx、Traefik），让后端
  留在 loopback，并且只代理到它。客户端接受 `https://` 并把预览切换为 `wss://`。
  也可以传 `--tls-cert` 和 `--tls-key` 让此后端直接说 HTTPS（TLS 1.2+）；公网
  证书仍需为主机名签发和续期，而 OpenCode 端口是单独的监听器。自签名证书会被 App
  拒绝，除非设备信任它，所以隧道通常比在手机上安装证书更省事。
- 对可信 LAN 之外的任何场景，设置一个长随机 `--pair-code`，并在 App 中作为访问
  token 输入。绝不要把它放进 URL：`/preview` 上的 `?code=` 会被拒绝，因为代理
  日志和 shell 历史会保留查询字符串。
- 如果 stdout 会被收集（systemd、Docker 日志、共享终端），加上 `--hide-code`，
  让打印的启动行隐藏访问码（默认开发模式还会隐藏一次性 OpenCode 配对链接）；
  自行从密钥存储设置 `--pair-code`，再在 App 中作为访问 token 输入。LAN 模式
  从不打印或返回 OpenCode 配对链接。
- 同一对端在十分钟内输错十次 code，会被锁定十五分钟（HTTP 429 带
  `Retry-After`）。这能限制猜测，但不会把六位密钥变成公网凭据。在反向代理后面，
  每个客户端都有代理的地址，于是一个攻击者就能把所有人锁在外面；请保持端口私有，
  并在那里使用长 token。
- `POST /api/pair` 链接是带自身有效期的一次性 OpenCode 链接；它们不替代传输
  安全。

默认开发模式的 `POST /api/pair` 返回 `{"pair_url": ..., "expires_in": ...}`，
其中是新的 OpenCode 一次性配对链接；当编写会话未运行时返回 503。LAN 模式返回
404。`POST /api/open` 接受
`{"version": "<archived build id>"}`，把该归档条目恢复到新的临时 stage，并返回
其预览候选
`{"version": {"id", "digest", "app_id", "build_id", "built_at", "archived": true}}`；
该候选可用于 `/preview?version=` 和 `/api/bundle?version=`，但不会被重新构建。
未知归档 id 返回 404，没有 `--image` 的后端返回 409。`POST /api/release` 接受
`{"id": "<candidate id>"}` 并删除该临时候选 stage；之后对同一 id 的预览或 bundle
请求返回 404。release 绝不会删除已发布归档，候选 id 只在后端进程存活期间存在。

`POST /api/build` 像工坊构建动作一样发布。其可选字段 `{"publish": false}`（默认
true）运行同样的试构建但不归档，对应运行时的试构建与发布步骤。后端复用现有的
freeze、build、restore、archive 和 bundle 辅助函数。

手机连接支持共享创作的后端后，预览页使用与电脑一致的共享入口：3D 手表、聊天预览
提示、“去聊天”和手表/版本卡片。预览与打包由同一共享聊天触发，不显示旧的
① 预览、② 打包或保存主控候选；设备状态、版本写入、操作记录与详细信息复用共享面板。
关闭聊天页面不停止设备 worker，返回预览不创建另一会话；确认与写入边界不变。

共享写入的本地结果由手机持有：执行端完成写入后立即记录成功或失败并显示；如果
回传在写入后断网或被拒，只标记“结果尚未同步”，用户可重新上报同一条结果，不会
再次接受、准备或写入。重复轮询也不会把同一任务写第二次。配对、心跳、任务查询、
接受、回传和写入请求由独立的设备任务服务编排，最终状态仍读写共享任务存储，服务
本身不另建状态缓存。预览控制器同样单飞：只在候选变化或用户显式重连时切换，关闭
和取消都去重收尾，并依赖底层连接与关闭的超时机制；控制器返回不保证在途连接或关闭
已经全部结束。

以下为非共享本机草稿流程，不适用于上述手机共享界面。
打开 **设备 → App 工坊**。**① 预览当前 App** 无需配置模型即可工作。第一个版本
从 Timer 播种；每个新的工坊窗口都会在 WSL 文件系统中获得自己的草稿。成功的快照、
A7 导出和构建回执一起保存在 Docker 命名卷中，而不是 Windows 产物目录。重新打开
工坊会为当前 SDK 镜像加载最近一次成功构建。展开 **预览记录** 可选择较早的构建：
其冻结源码驱动预览，且其自身导出是写入按钮唯一可用的导出。构建失败不会覆盖较早
构建，也不会悄悄选中它进行写入。只要保留命名卷
`crabit-sdk-workshop-versions-<WSL UID>`，容器停止后历史仍会保留。此版本不会导入
现有 Windows 会话文件夹，也不会显示来自不同固定 SDK 镜像的构建。3D 预览在宿主上
运行 App，而不是 STM32 ELF。手机和电脑都只显示 **3D 手表**，空闲时也加载模型，
OLED 保持黑屏。直接操作模型侧键：上、下、短按确认、长按返回，不另设重复文字按键；
共享页左栏只用一个滚动区，预览下给出聊天操作提示；连接状态与写入结果直接显示，
技术身份和操作记录默认折叠。版本标签可换行，写入按钮独立显示；确认时仍展示完整目标。
没有可用预览时不会发送按键事件。电脑也可用方向键、Enter 确认和 Esc 返回。
模型加载时显示占位，失败后可重新加载 3D，不提供 2D 切换或降级。首帧成功后
连接断开时，预览不再每 2 秒自动重试，改为显示 **重新连接预览**；重连只尝试同一
候选，不重新冻结、不重启 OpenCode。手动重连失败时按钮保留，可再次重试。要以不同的
App 启动，在 `$flags` 中加入
`--dart-define=CRABIT_WORKSHOP_APP_SOURCE=C:/path/to/app`，并启动新的工坊。所选
目录只能包含其 `app.json`、`app.h`，以及可选的私有 `.h`/`.hpp` 头文件。它会被
复制进新草稿；原始目录和其他工作区不会以可写方式挂载用于编写。副本保留种子
manifest 的 App ID；`draft` 只是私有目录名。要使用随附的 SDK 示例，请把其
manifest 和头文件暂存到一个不含其 README、场景或其他文件的新文件夹。没有窗口内
项目切换器。

当你想编辑时，在右栏启动 OpenCode。在其首页使用 **添加项目** 选择 `/workspace`，
然后在该项目中创建会话。`/workspace` 是当前 App 草稿，不是 SDK。你可以直接在
OpenCode 中连接接受 API key 的 provider。该栏会阻止弹窗和跨源顶层导航。WebView2
文档规则还会阻止跨源 frame 请求；这一点已用第二个本地源和一次重定向验证。不支持
基于浏览器的 OAuth。文档规则不是针对子资源或 WebSocket 流量的网络沙箱。OpenCode
固定为 2.3.2，其 provider 状态使用上述专用命名卷，与个人开发实例隔离，不因正常关闭
容器而删除；真实重启后的账号保留仍待验收。所选 provider 可能会收到你的提示、它读取的项目源码以及预览工具返回的
任何 OLED 帧。失败的候选会保留最后一次可用的预览和已保存构建。归档会在报告成功
之前检查快照和导出。该哈希标识本次导出，而不是可复现构建：每次调用都会生成新的
build ID。

<a id="project-view-simulator-calls-and-delivery"></a>
## 项目视图、模拟器调用与交付

每个工坊窗口都从单一已提交基线（受跟踪的 Git blob，排除私有路径）暂存一个项目
会话。整个项目视图就是真实仓库路径上的可写草稿，包括构建文件、其他 App 和板级
入口点。字体、模型和媒体 blob 不会复制；固定 SDK 镜像已为构建携带它们，复制它们
会让每个窗口增加数百 MB。

预览和 A7 构建编译草稿的 `firmware/` 与 `libraries/` 源码，而不是镜像的副本。
厂商 SDK 目录树（`firmware/stm32/Drivers`、`firmware/stm32/Middlewares`）和
`assets/` 目录树保持固定在镜像中；每个冻结源码根都挂载到其镜像路径之上，因此父
挂载绝不会遮蔽它们。`apps/`、`sdk/`、`tools/` 和 `docs/` 下的编辑保留在草稿中，
但不改变可信构建。

桌面开发会话的固定 MCP 服务器 `crabit-app-workshop` 向模型暴露四个工具。它们
通过私有 host mailbox 回调 Flutter 窗口；模型不能运行 shell 命令、直接打开设备
或选择端口。对于写入，它指定 release tag；对于本地包，可以提供其目录。宿主在
写入前解析、规划并校验 release。LAN 手机创作会话不复用这四个工具，只通过独立
的受限服务器暴露 `propose_phone_write`，并且没有 `flash`。桌面会话通过
`OPENCODE_CONFIG` 加载
`sdk/workshop/author_policy.json`，并把 `sdk/workshop/author_instructions.md`
挂载进镜像。OpenCode 2.3.2 从 `$HOME/.config/opencode` 而不是 `/etc/opencode`
读取其全局文档，因此需要显式路径。仓库的工程 `AGENTS.md` 被刻意排除，使编写者只
看到工坊契约。

| 工具 | 效果 |
| --- | --- |
| `preview` | 冻结当前草稿，启动或刷新左侧模拟器，可选地重放最多 16 个 `UP`/`DOWN`/`OK`/`OK_LONG`，并返回同一 OLED 帧的 PNG。不构建固件。 |
| `trial_build` | 对已预览快照进行离线 A7 构建。返回大小和诊断。不归档，不改变候选。 |
| `publish` | 归档该试构建并选为工坊候选。仍不写设备。 |
| `flash` | 仅当用户在聊天中明确请求该 tag 后，把指定 release 写入已连接手表。对于 `local-*` tag，使用 `local_dir` 或固件库中已加载的匹配包。宿主只运行计划中的写入步骤；App 跳过使用设备 build ID，BW16 跳过使用匹配的本地回执。返回回执和设备回读。被阻止的计划或需要整片恢复的计划不会写入任何内容。 |

聊天请求就是 AI 路径的用户确认；它不会打开第二个确认对话框。编写说明规定模型
何时可以调用 `flash`；宿主校验 release 和设备计划，而不是对话。手动固件库路径
仍然可用，并在写入前显示自己的确认。`preview`、`trial_build` 和 `publish` 从不会
授权或启动写入。不要自动重试失败或状态不确定的写入，也不要使用 `flash` 做整片
恢复。

模型触发的冻结不会暂停编写容器，因为请求来自该会话内部。工具通道是单飞的，冻结
会在复制前后重新哈希应用树，因此并发编辑会失败关闭，而不是产生混合快照。

预览和 A7 构建都编译真实的 `firmware/` 源码，包括 `app_real/` 以及草稿编辑过的
任何共享头文件或 NanoUI 源码。模拟器用固定值替换只读平台服务（RTC、传感器、
天气、BLE 状态），因此模拟帧不能作为真实设备渲染、输入或时序的证据。`publish`
要求候选就是左栏当前显示的快照；不匹配会被拒绝，而不是悄悄替换可见预览。

向模型传递图像取决于所选 provider 和模型。固定的 OpenCode 版本会传递 MCP 图像
内容，但不接受图像的 provider 将看不到该帧。请用你自己的模型验证；聊天中的
缩略图不能证明模型收到了它。

使用 **停止 OpenCode** 结束编写容器，同时不丢失草稿或预览。在锁定桌面下进行的
程序化关窗检查在 debug 和 release 中都会遇到原生异常，甚至在 OpenCode 启动之前
就会如此。在此环境中，关闭前请显式停止 OpenCode；原生崩溃可能绕过 Flutter 的
常规关闭钩子。原生窗口冒烟测试验证了显式停止会移除编写容器并保留已编辑草稿，
即使随后关闭 debug runner 失败。未测试在未锁定桌面上手动关闭。当 Flutter 在冻结
或构建期间收到正常退出请求时，它会等待当前操作完成。如果崩溃的窗口留下了容器，
只用 `wsl.exe -d Ubuntu-22.04 -- docker ps -a --filter label=crabit.sdk-workshop.opencode`
列出工坊编写容器。只移除属于已关闭窗口的容器；不要停止其他活跃的工坊会话。移除
编写容器不会删除其草稿。

这是本地开发者工作流，不是用来运行陌生人的 C++ 的沙箱，也不是把 OpenCode 端口
发布到 LAN 的方式。不要使用无关的个人凭据，也不要挂载你正常的 OpenCode 主目录。

<a id="one-click-a7-write-on-a-compatible-watch"></a>
## 在兼容手表上进行一键 A7 写入

这是针对已保存构建的独立、仅限 A7 的面板，不是固件库的 release 计划对话框，也不是
OpenCode 的 `flash` 工具。

手表必须已运行正常的 A7 固件并通告更新协议 1，且已安装匹配的 resident 和 A7
布局身份。这是更新，不是首次安装或迁移：旧固件和无法识别的布局会在不写入的情况下
停止。SDK 镜像也需要协议 1 支持，以免一次写入移除对未来更新的支持。此更新不需要
登记文件、串口输入或手动进入 DFU。工坊不会把协议 1 安装到缺少它的手表上。初始
配置是独立操作，不是此工作流的一步。在旧 SDK 镜像下归档的构建不能用新客户端
写入；请恢复源码并用支持协议的镜像重新构建。

在 Windows 宿主上，Python 必须安装 `pyserial` 并在 PATH 上，或通过
`--dart-define=CRABIT_WORKSHOP_PYTHON=C:/path/to/python.exe` 指定。使用经过台架
测试的 STM32CubeProgrammer v2.22.0 构建；离线包使用包内版本，其他构建从标准安装目录
或 PATH 查找。工坊会按内置摘要校验该 CLI 可执行文件。保留兼容的恢复产物。

1. 预览并构建同一快照，或选择一个已保存构建。用 A7 面板的详情检查 App、快照、
   build ID 和 ELF 哈希。这不会检查手表，也不能证明它之前未被写入。
2. 用 USB 连接一块兼容且正常启动的手表。关闭其他烧录器和串口终端，断开其他
   STM32 DFU 设备。
3. 在 A7 面板中点击 **烧录到手表**。点击即开始操作，不再有第二个确认对话框。
   Flutter 检查所选固件，将其暂存到私有 Windows 临时目录，并在允许 CLI 接触 USB
   之前运行现有的离线检查。CLI 检查手表的协议，通过现有受管路径停止 BLE，并请求
   ROM DFU。实时串口和 USB 位置会关联这两种模式；它们不会与清单比较。在此增量
   路径上，实时的 A7 协议 1 交接就是 resident/布局证明；写入器仍会检查芯片、负载
   和写入几何，然后校验回读并等待应用 CDC。它绝不引导或重试。正常完成时 Flutter
   会在操作后移除临时目录；强制退出进程可能留下临时文件。写入提交后，不要关闭或
   强制退出窗口、断开手表或重启工具。如果 Flutter 收到关闭请求，可能在提交前中止
   预检；它不会取消已提交的写入。技术信息在 **详情** 下。
4. 把 Windows 锁和硬件记录保存在 `%LOCALAPPDATA%\Crabit\SdkWorkshop` 下，包括
   `a7-operations/<version-id>/a7-write/`。这些不是固件副本。如果结果未知，手表
   可能已被写入。停止并保留证据；不要用另一个构建、窗口或 CLI 重试。持久锁需要
   受监督的恢复，而不是自动删除。
5. 写入成功后，**verify-app** 是独立的、显式的 Timer 风格探针。它打开指定的 CDC
   COM 端口并匹配同一串口。它的运行中构建证明并不确认物理 OLED、按键或正常手表
   使用；请在手表上检查这些。

该锁为同一 Windows 用户跨窗口和版本串行化工坊硬件操作。它不锁定外部工具或其他
Windows 用户。单独的 verify 操作会重新获取锁；它与写入不是原子的。

<a id="acceptance"></a>
## 验收

从仓库根目录使用相同设置进行无模型测试。无论上面选择的可选 app seed 是什么，两个
CLI 冒烟测试都使用 Timer：

```powershell
Push-Location apps/mobile
flutter pub get
Pop-Location
$smokeFlags = $flags |
  Where-Object { $_ -notlike '--dart-define=CRABIT_WORKSHOP_APP_SOURCE=*' } |
  ForEach-Object { $_ -replace '^--dart-define=', '--define=' }
$smokeFlags = @("--packages=$repo/apps/mobile/.dart_tool/package_config.json") + @($smokeFlags)
$env:CRABIT_VERSION_STORE_TEST_VOLUME = "crabit-sdk-workshop-versions-test-$([guid]::NewGuid().ToString('N'))"
$env:WSLENV = (@($env:WSLENV, 'CRABIT_VERSION_STORE_TEST_VOLUME/u') | Where-Object { $_ }) -join ':'
& $dart @smokeFlags sdk/workshop/windows_smoke.dart
```

该测试编辑一个本地 Timer 文本常量（不经过模型），演练 Windows 到 Docker 的 NanoUI
流和实际 A7 构建器，检查跨运行时实例的两版本归档，然后执行负向结构和编译检查。
它不是 WebView2 交互、模型登录、AI 编写编辑或实际固件执行的证据。Windows 桌面
冒烟测试配对了实际 WebView2 栏，在项目 `/workspace` 中打开会话，向 composer 输入
中文字符，并确认该 composer 中的方向键按下不会改变 NanoUI 帧。这没有演练中文 IME
候选窗口，也没有从该栏提交模型请求。

另一个经过认证的服务器冒烟测试是可选加入的：

```powershell
& $dart @smokeFlags sdk/workshop/windows_smoke.dart --free-model
```

冒烟测试运行后，只用
`wsl.exe -d Ubuntu-22.04 -- docker volume rm $env:CRABIT_VERSION_STORE_TEST_VOLUME`
移除它们生成的测试卷。启动常规客户端前清除该测试变量。

这会把公共 Timer 示例和一条测试提示，通过固定的 OpenCode 2.3.2 容器发送给官方
免费 provider，不导入账户凭据，也不回退到付费模型。它会用
`opencode/deepseek-v4.1-flash-free` 在 `/workspace` 创建会话，并要求只有 `app.h`
发生变化（`TIMER` → `WORKS`）。会话空闲后，runner 将其冻结。Windows 工坊运行时
确认了不同的 NanoUI 首帧、对 `OK` 的响应，以及来自同一快照的 A7 构建
`ae61520ace54`。在复核的 CLI 运行中，ELF 哈希与回执一致（`fc5bcf14aa33…`，布局
`stm32-a7-three-page-v3`，212888/221184 字节，`written:false`）。这证明了无需个人
账户的真实模型编辑，但不是栏内提示提交或个人 provider 登录。免费模型的可用性可能
变化。

同一运行时还从快照 `d10ca8fab220…` 预览并构建了 SDK Reflex 示例，使用其 manifest
和头文件的干净副本作为启动种子。Timer 冒烟测试另外拒绝了一个禁止文件和损坏的
C++，并保留之前的预览和回执。实时容器检查拒绝写入挂载的 SDK 参考和一个人造同级
工作项；宿主文件保持不变。

<a id="same-window-acceptance"></a>
### 同窗口验收

一次隔离的 Windows WebView2 运行，使用真实离线 Timer，展示了在模拟侧键按下后，
原始 3D OLED 从 `IDLE` 变为 `RUN`。预览和 A7 构建匹配快照 `3f6304928890`；ELF
哈希与其回执一致，`written:false`。输入是在 WebView2 内部注入的，不是由桌面上的
人操作。这没有写入设备。

自动化原生窗口冒烟测试在 WebView2 中配对了官方页面，选择了带 **Free** 徽标的
**DeepSeek V4.1 Flash**，并通过官方 composer 提交了下面的中文编辑。Flutter
播放/构建动作显示了变化后的 NanoUI 首帧，并对 `OK` 作出响应。两个结果都显示
`ae61520ace54`；最终检查的 ELF 哈希为
`249c37a54b406ef97cf51963434798f939ef86ab1b3969721e6d3d4683f0a9b0`，
`written:false`。该探针在 Windows 锁定时于进程内驱动原生窗口。这不是手动键盘、
IME 或个人账户验收。

要完成手动检查：

1. 在新的 Timer 工坊中，启动 OpenCode，添加 `/workspace`，并在该项目中创建会话。
   如果可用，选择带 **Free** 徽标的 **DeepSeek V4.1 Flash**；不要回退到付费模型。
   使用中文 IME 编写时保持左侧预览可见。检查其候选窗口工作，且 composer 获得焦点
   时按方向键不会操作 Timer。
2. 在右栏发送 `只把 app.h 里的 Timer 界面标题从 TIMER 改成 WORKS，不要改其他文件。`
   等待 OpenCode 完成，然后点击 **① 预览当前 App**。在左侧验证 `WORKS`，操作
   `OK`，并检查预览和构建显示相同的快照前缀。
3. 重新打开工坊，从 **预览记录** 选择该构建。检查标题和快照前缀匹配，且 **详情**
   报告相同的 ELF SHA-256。独立的无设备冒烟测试还会检查归档恢复，并在内存中取回
   所选固件。
4. 单独记录个人 provider 验收：启动新会话，在右栏连接已授权的 API-key provider，
   重复该编辑和验证。不要从另一个客户端复制凭据。
# Windows USB / ROM DFU

正常模式 USB CDC 使用 Windows 自带 `usbser`，不应换成 DFU 或通用 USB 驱动。
找不到串口或 DFU 接口不证明驱动缺失：先检查数据线、连接及设备当前模式。
离线安装包在安装目录的 `workshop-dfu-driver` 提供 STM32 ROM DFU 驱动；
仅当设备管理器显示硬件 ID `USB\VID_0483&PID_DF11` 的设备且驱动有问题时，
可右键设备、更新驱动程序、浏览计算机并选择该文件夹，按 Windows 提示自行批准管理员请求。
没有该设备时不能靠安装驱动代替连接或进入 DFU。安装程序不会安装驱动。

离线打包从固定的 STM32CubeProgrammer 2.22.0 安装中提取
`Drivers/DFU_Driver/Driver/SignedDrivers/b7412da1-181b-4168-96d7-c8f5773a9024`；
所有六个文件的 SHA-256 固定在 `tools/stage_workshop_dfu_driver.py`。
原始 INF 含 ST SLA0048 条款；CAT 是 Microsoft Windows Hardware Compatibility
签名（Windows 10 x64，RS4），INF 指定 WinUSB 和设备接口 GUID
`01105872-BF45-43BE-8B67-3C0F2B8CF0D9`。验证使用 Windows SDK 10.0.22621.0
`signtool verify /kp /c <cat> <file>` 对 INF 和四个 co-installer 分别验证，
另用 `signtool verify /o 2:10.0.19041 /c <cat> <inf>` 验证目标版本。
这些检查不等于在实际设备上安装或验证；Windows 策略仍可能拒绝安装。
修改 host 源码须从新提交重新暂存并重新打包安装程序；不要求重新编译 Flutter 或 SDK 镜像，
但复用前须核对对应 app 和 SDK build context 没有其他改动。

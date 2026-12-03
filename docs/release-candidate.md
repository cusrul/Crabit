# GitHub 发布、候选包与回退包

## 正式发布流程

1. **冻结来源。** 记录发布标签、源码完整提交、工具版本和工坊 Docker 镜像
   ID。保留各制品的实际来源；若固件复用较早提交的候选，保留原提交和回执，
   不把它改记成发布标签所指的提交。
2. **构建产品包。** 按[工坊打包流程](../sdk/workshop/README.md)生成 Windows
   安装程序，不以裸 EXE 或更新 ZIP 替代。安装后用空白工坊工程核对预览
   到双芯片候选包；发布说明注明旧工坊工程不会自动
   更新源码。固件只打包 `stm32-product` 和 `bw16-product`，构建输出均须
   为 `sdk_app=false`。按[固件发布规范](../sdk/workshop/firmware-release.md)
   生成清单，要求双端构建回执并核对镜像、源码指纹和所有文件哈希。
3. **签名。** 维护者在项目的受控签名环境中保管 Android 发布签名和固件
   P-256 签名，分别设置访问权限和备份。首次发布前登记负责人、备份恢复
   流程和两个公开指纹；没有已登记的签名环境，不使用调试签名冒充正式版。
   用固件签名生成 `manifest.sig`，签名后不再改动 `manifest.json`；
   APK 内置对应的 `CRABIT_PUBLIC_FIRMWARE_KEY` 和已核对的 BW16 RAM loader。
   正式候选设置 `CRABIT_ANDROID_UNSIGNED_RELEASE=1`，使用
   `flutter build apk --release --build-name=<版本> --build-number=<版本号>`
   加上下一步的 `--dart-define`。该模式要求设置 `CRABIT_BW16_LOADER` 和
   `CRABIT_PUBLIC_FIRMWARE_KEY`，输出交由受控签名环境处理，不分发未签名包。
   不设置该开关仍是原来的本地调试签名构建，不可发布。
   用 `apksigner verify --print-certs` 核对 APK 的实际签名证书；有上一正式版
   时核对证书和应用 ID 兼容，且新 `versionCode` 严格大于旧版。
   用 APK 内的 `assets/public-firmware/publisher.der` 核验最终固件清单：
   `openssl dgst -sha256 -keyform DER -verify publisher.der -signature manifest.sig manifest.json`。
   默认测试公钥不能作为正式发布公钥。
4. **准备 GitHub 更新。** 正式 APK 构建时显式配置
   `--dart-define=CRABIT_APP_UPDATE_URL=https://github.com/cusrul/Crabit/releases/latest/download/app-update.json`。
   `app-update.json` 中 Android 项指向本次**签名后**的 APK，记录其实际字节数、
   SHA-256 和 APK 内版本，用明确的 `/releases/download/<tag>/...` HTTPS URL。
   测试预发布使用专属标签，不占用 `latest`。任何设为 `latest` 的正式版本
   都必须带可用的更新清单；单独发布固件不能把旧客户端的更新地址变成 404。
5. **上传并复核。** 先在 GitHub Release 草稿中核对标签、目标提交和资产
   列表；公开前确定验收结果及尚未覆盖的场景。公开后从 GitHub 再下载，
   对照本地签名制品复核字节数、SHA-256、验签和地址。标签与固件资产
   不原地替换；发现问题保留证据，修复后用新标签发布。

首次正式 APK 不能覆盖不同签名的测试 APK。首个正式版可以验 GitHub 下载
和烧录；应用内升级须用已安装的正式基线，从 GitHub 下载并安装更高
`versionCode` 的同签名包，再核对安装后版本。本地 HTTP、ADB 安装或 Windows
USB 烧录成功，都不能替代这两项验收。

### 每次发行要归档的信息

| 归档位置 | 保存内容 |
| --- | --- |
| GitHub Release 或版本库 | 发布标签与源码完整 SHA、各制品来源 SHA、工具版本、Docker 镜像 ID、制品文件名/字节数/SHA-256、两份发布清单与固件签名、Android 应用 ID/`versionCode`/签名证书 SHA-256、固件发布公钥 SHA-256、更新地址、已测与未测项。 |
| 维护者受控记录 | 签名负责人或值班角色、密钥托管引用、备份与恢复核验记录、原始构建回执和验收证据。实机证据记录受测版本、设备型号、写入范围和结果；私人设备标识不放公开仓。 |

不要保存私钥、口令、本机绝对路径或个人信息到 GitHub。验收记录分别标明
Windows 安装与工坊、Windows IMU 浮窗、GitHub 固件 OTG、GitHub 应用内升级
的通过、失败或未测；不能用其中一项代替另一项。

## 候选包与回退包

当前不把编译成功的源码快照称为稳定发行版。发行资料分为两类：

- **复现候选**：固定源码提交、工具版本、构建结果及逐文件校验值。实机未复测
  的项目明确列为未复测；BW16 使用认证模板编译的镜像只能放在
  `compile-checks/` 并标记 `DO_NOT_FLASH`。
- **本地回退包**：保存此前操作者确认过的精确固件和客户端。不因为整理了
  文件就把它改称最新版本；旧固件可能内含旧设备认证配置，不公开上传。

## 保留的历史回退指纹

| 对象 | SHA256 | 证据范围 |
| --- | --- | --- |
| STM32 ELF | `61f6da96c86abda5e3047f5b4a1a68353cae1419c93e2f97259d70abefffb3ea` | 2026-10-24 操作者确认的固件；2026-10-27 找回文件并核对相同指纹 |
| BW16 packed image | `2d26d882e6d7f2d75e440272bd8f86dbf06fa57d7c49edb127b93f2ba9d6bf78` | 同期收尾保留的既有固件；本次未重新烧录 |
| Windows `data/app.so` | `1b4a42165c39a1b0610cc0f24eb33fc9defa145a2bded1417081d2eb49d7507f` | 既有完整 Release 归档；不能只分发这个文件或 exe |

上述历史来源和最新 GitHub 源码不是同一个提交。包内清单分别记录源代码提交、
每项制品的来源提交、哈希和验收状态；不能声称最新源码必然重建出上述指纹。
编译器路径、调试信息、认证配置等都可能影响完整二进制指纹，不能据此擅自
判断差异全都无害，也不能把不同哈希的文件当作同一份验收产物。

## 打包要求

`tools/package_release_candidate.py --help` 提供离线候选打包入口。
必须显式提供固定的完整 SHA、制品映射和来源记录，且使用干净的交接源码仓库。
工具不会执行编译、烧录、上传或发布，也不会读取设备认证头文件。

工具核对来源记录中的输入哈希，生成源码 ZIP、逐文件 SHA256 和候选 ZIP，
随后实际读取 ZIP 核对文件集合与校验值。输出必须是新目录，不覆盖旧包。
Windows 只收录程序根目录的 exe/dll/运行元数据和 data 资源；浏览器运行档案、
缓存、日志、PDB、本地认证文件和 AI 工作记录不作为交付内容。

源码过滤不是秘密检测器。源码仓库必须先完成交接审查；生成候选包也不代表
第三方许可全部通过。具体未决项以根目录 `THIRD_PARTY_NOTICES.md` 为准。
客户端包除 `data/flutter_assets/NOTICES.Z` 外，还应附带锁定依赖的许可清单和
适用的原生 SDK notices；`collect_flutter_notices.py` 提供前者的收集入口。

## 烧录与复核

1. 保存现有可用包和它的 manifest；不要只靠文件名判断版本。
2. 确认硬件是 Crabit V2、STM32L432CBU6 256 KiB，核对两个固件的完整哈希。
3. STM32 用既有受支持烧录流程；BW16 用已有 STM32 控制的烧录桥或文档里的
   Arduino 流程，不改 BOOT、电源、UART、OLED 交接或 Flash 布局。
4. 只由操作者烧录、复位、上电；一次替换一端并记录对应文件。
5. 检查表盘/设置、BLE 开关及客户端往返、BW16 进入退出、Wi-Fi、USB CDC/键盘、
   电池供电休眠/运动唤醒及唤醒后插 USB。记录每项通过、失败或未测。
6. 失败时保留失败包和复现步骤，用保存的同一套回退文件恢复，不混用另一条
   历史实验分支的镜像。完整步骤见[构建与烧录](guide/build-and-flash.md)。

正式公开发行还要求：组合制品的对应源码可取得，第三方分发条件已满足，
认证配置不会变成所有公开设备共用的秘密，且清单准确列明已测与未测。

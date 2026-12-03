# BW16 App 包格式

`app/apps/` 下每个 App 一个目录，便于单独复制、审查和分享。

```text
apps/<category>/<id>/
├── app.json       元数据、入口、构建开关
├── app.h          App 类入口
├── README.md      操作、限制、验证范围
├── LICENSE        上游/作者许可
├── src/           可选；只放 .h / .inc.h
└── assets/        可选；只读资源
```

`category` 目前使用 `games`、`wireless`、`system`。`id` 使用小写字母、数字和
连字符，例如 `hollow`、`ble-spam`，不能包含路径分隔符。

## app.json

```json
{
  "schema": "crabit-bw16-app-v1",
  "id": "games.hollow",
  "name": "Hollow Seeker",
  "version": "1.0.0",
  "category": "games",
  "entry": "app.h",
  "class": "HollowSeekerApp",
  "mode": "frame",
  "build_flag": "CRABIT_BW16_ARDUBOY_PORTS",
  "requires": ["arduboy2-compat"],
  "permissions": [],
  "license": "MIT"
}
```

- `mode`：`frame`（推荐）或 `cooperative`。
- `build_flag`：必须在 `src/CrabitBuildProfile.h` 中存在；不要用未定义宏。
- `permissions`：`wifi`、`ble`、`radio-owner` 等；未声明时默认只能使用普通 UI。
- `requires`：依赖的兼容层/服务，例如 `arduboy2-compat`。
- `license`：SPDX 标识或明确的 `unknown`，不能留空。

## 约束

- 固件是**静态链接**，不是运行时加载二进制插件。分享 App 等于分享源码包，
  合并后重新编译。
- Arduino 会递归编译 sketch 下的 `.cpp`/`.ino`；App 源码使用 `.inc.h` 包含体，
  避免被单独编译和重复定义。`.inc` 后缀不会被 sketch 暂存复制。
- App 不应有可变文件级 `static`/namespace 全局状态；使用类成员，或进入时
  分配、退出时释放。无线服务等确有常驻需求的状态必须在 README 和 manifest
  中说明。
- 不复制真实 `ble_auth.local.h`、私钥、绝对机器路径或设备凭据。
- 涉及 Wi-Fi/BLE/射频的 App 必须声明权限，并遵守现有 radio owner 规则。

## 工具

```powershell
python tools/bw16_apps.py list
python tools/bw16_apps.py validate
python tools/bw16_apps.py scaffold games my-game
```

`validate` 检查 manifest、入口、许可/说明、`.inc.h` 约定和明显的安全问题；
它不能替代编译、实机、无线共存或法律审查。

新 App 模板位于 `apps/_template/`。复制后修改 `app.json` 的 `id`、`name`、
`class`、`build_flag`，再在 `app/core/launcher.h` 登记。需要自动生成菜单注册时，
再单独引入 registry 生成器，不把动态加载或任意二进制插件伪装成当前能力。

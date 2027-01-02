# 海月Fairy · Umiki-Fairy

在 Windows 上跟踪 B 站直播间和 UP 主，把开播、下播、新动态和视频投稿通过 **QQ 官方机器人** 推送给指定个人或群。每个直播间都可以单独选择机器人、接收对象和通知类型。

[下载最新版](https://github.com/HoshiyomiUmiki/Umiki-Fairy/releases/latest) · [快速开始](#快速开始) · [升级与换机](#升级与换机)

## V1.3.0 界面预览

以下截图使用演示数据。点击图片可查看大图。

[![海月Fairy V1.3.0 仪表盘](docs/screenshots/dashboard.png)](docs/screenshots/dashboard.png)

| 常规 · B 站登录 | 浏览器 · 动态卡片 |
| --- | --- |
| [![扫码登录与 Cookie 验证](docs/screenshots/settings-general.png)](docs/screenshots/settings-general.png) | [![浏览器设置与截图测试](docs/screenshots/settings-browser.png)](docs/screenshots/settings-browser.png) |
| **通知方式 · 下播与 @全体** | **通知模板 · 加粗与初始化** |
| [![下播默认值和群提醒](docs/screenshots/settings-atall.png)](docs/screenshots/settings-atall.png) | [![四类通知模板和占位符](docs/screenshots/settings-templates.png)](docs/screenshots/settings-templates.png) |

<details>
<summary>查看直播间编辑界面 · 个人与群聊混选、独立下播开关</summary>

[![直播间编辑与接收对象设置](docs/screenshots/room-dialog.png)](docs/screenshots/room-dialog.png)

</details>

## 下载与运行环境

支持 Windows 10 / 11 x64。两个版本都免安装，无需另装 Python。解压到有写入权限的独立文件夹，运行 **海月Fairy.exe**。

| V1.3.0 下载 | 怎么选 |
| --- | --- |
| [单文件版](https://github.com/HoshiyomiUmiki/Umiki-Fairy/releases/download/v1.3.0/Umiki-Fairy-v1.3.0-win64.zip) | 主程序内置依赖，方便单独存放。 |
| [便携目录版](https://github.com/HoshiyomiUmiki/Umiki-Fairy/releases/download/v1.3.0/Umiki-Fairy-v1.3.0-win64-portable.zip) | 启动时无需临时解包。请保留同目录的 `_internal` 文件夹。 |

> **Windows 下载提示**　当前发行包未签名，首次运行可能出现 SmartScreen 提示。请先核对仓库、版本和发布页的 SHA-256。若文件缺失或校验失败，请重新下载完整压缩包。

## 功能一览

- **直播提醒**　开播和下播独立控制。下播提醒可跟随全局设置，也可按直播间单独开启或关闭。
- **动态与投稿**　新视频单独设置开关和模板。动态可发文字、原图或浏览器渲染的卡片，自动跳过开播生成的直播动态。
- **个人与群聊**　可同时选择多个个人和群。个人消息不会使用 @全体。群内的开播、动态、投稿可分别设置 @全体，也可以为单个直播间覆盖默认值。
- **通知模板**　在「设置 → 通知与模板」用 `**{title}**` 加粗标题，用 `**文字**` 加粗固定内容。「初始化模板」会要求确认，点击「保存设置」后生效。
- **后台运行**　支持开机自启和最小化到托盘。隐藏窗口时暂停界面刷新，直播与动态仍按原间隔检查。
- **通知中心与环境自检**　查看发送结果，排查失败和补发情况。完整检测可检查网络、系统时间和浏览器截图，不会向群里发送消息。

## 快速开始

1. **添加机器人**　在 [QQ 开放平台](https://q.qq.com/) 获取 AppID 和 AppSecret，启动程序，在首次引导中填写并验证。
2. **绑定接收对象**　点「绑定个人或群」，让对方私聊机器人，或在群内 @机器人。核对消息后勾选目标，再点「测试主动推送」检查权限。
3. **添加直播间**　输入房间号并查询，选择机器人和通知类型。「全部已启用群」不含个人，取消勾选后可单选个人或混选个人与群。
4. **登录 B 站（可选）**　在首次引导或「设置 → 常规」扫码登录，也可按「填写教程」粘贴自己的 Cookie 并验证。登录可能减少 412 风控报错，仍有报错时请等待自动重试。
5. **选择卡片样式**　需要动态卡片时，自动检测或指定 Chrome、Edge、Firefox，再点击「测试截图」。只发文字或原图可以跳过。
6. **开始监听**　按需开启自启，完成引导。先确认主界面显示服务正在运行，再最小化到托盘。

## 升级与换机

**从旧版升级**　先退出旧版，备份原数据目录。将新版解压到独立目录，把原来的 `config.json` 和 `state.json` 复制到新版 EXE 旁。若直接在原目录升级，请保留这两个文件。启动后核对直播间、接收对象和自启设置，更新指向旧 EXE 的快捷方式。

**换电脑或 Windows 账户**　在旧电脑的「环境自检」导出 `.blnbackup`，在新电脑导入并重启，逐个重新填写机器人 AppSecret。导入会重置通知基线。迁移包不含密钥、Cookie、历史和待补发任务，但含账号及接收对象标识，请勿公开。

## 数据与安全

程序只读取 EXE 同目录的配置，首次运行会自动创建。不要同时运行使用相同机器人配置的两个副本，以免重复推送。

| 文件 | 用途 |
| --- | --- |
| `config.json` | 机器人、接收对象、直播间和偏好设置。AppSecret 和 B 站 Cookie 使用当前 Windows 账户的 DPAPI 加密。 |
| `state.json` | 直播状态、动态基线、待补发任务和每日提醒额度。 |
| `app.log`、`crash.log` | 运行和异常记录。反馈问题前请隐去个人信息。 |

旧版配置备份可能包含明文 Cookie，请妥善保管。换机后请重新登录 B 站。

## 命令行参数

```text
海月Fairy.exe --minimized       最小化到托盘
海月Fairy.exe --no-onboarding   跳过首次引导
海月Fairy.exe --debug           记录详细日志
海月Fairy.exe --version         显示版本
```

## 常见问题

- **启动后看不到旧配置？** 检查正在运行的 EXE 所在目录。新版不会自动从其他目录读取配置。
- **程序打不开？** 运行压缩包里的 `Diagnose.cmd`，检查目录写入权限和文件完整性。单文件版启动失败时可尝试便携目录版。
- **能连接 QQ 却收不到通知？** 绑定成功后仍需单独测试主动推送。不同 AppID 的接收对象标识不能混用，更换机器人后请重新监听并绑定。
- **动态卡片没有图片？** 在浏览器设置里测试截图。若网络检测失败，可在系统代理和直连之间切换后重试。

## 从源码运行 / 构建

在 Windows 上安装 Python 3.14 x64，在项目根目录执行以下 PowerShell 命令。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe main.py --debug
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
.\build.ps1
```

构建产物位于 `release\`。分发时请选择构建生成的 ZIP，避免把本地配置一起打包。

## 已知边界

- B 站接口可能限流，网络恢复或退避期间通知可能延迟。默认直播每 10 秒检查一次，动态每 60 秒检查一次。
- QQ 主动消息受平台权限和额度限制。@全体需要群管理员权限，程序按同一机器人、同一群每天最多一次控制。

## 许可证

本项目使用 [MIT 许可证](LICENSE)。

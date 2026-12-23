# 云台视觉 · PTZ Vision

给 [AstrBot](https://github.com/AstrBotDevs/AstrBot) 接入一台局域网云台摄像头。在指定的 QQ 私聊里，机器人可以按需看一眼、转向预设位、比较连续三帧中的动作。接入[陪伴小屋](https://github.com/menglimi/astrbot_plugin_private_companion)后，还可以在空闲时自行决定看哪个授权位置，或这次不看。

**已实测 TP-LINK TL-IPC48AW-PLUS V5.0**，固件 `1.0.3 Build 260119 Rel.38255n`。其他型号和硬件版本尚未实机验证。当前发行版面向原生 Windows、AstrBot 4.30.5 和 OneBot 私聊。

[下载 v1.2.0 插件 ZIP](https://github.com/Nijuu-20/astrbot_plugin_ptz_vision/releases/download/v1.2.0/astrbot_plugin_ptz_vision-1.2.0.zip) · [SHA-256 校验文件](https://github.com/Nijuu-20/astrbot_plugin_ptz_vision/releases/download/v1.2.0/astrbot_plugin_ptz_vision-1.2.0.zip.sha256) · [硬件选购](docs/hardware.md) · [观察决策树](docs/decisions.md) · [实测与排查](docs/verification.md) · [MITNC-1.0](LICENSE)

## v1.2.0 更新与升级

- **人形触发。** 支持的摄像头发出新的人形事件时，机器人会额外决定一次要不要看。连续通知会合并，原有定时计划不变。
- **同城补看。** 一处无重点时，按列表依次查看同一台云台中标有相同城市的其他授权位。每个角度最多看一次，找到重点立即停止。
- **自然开场。** 主动联系时优先问一个简短的问题。用户主动问“看到了什么”时，机器人会先答再顺着细节聊下去。久无人形后的合适话题可以获得更高优先级。
- **工作台。** 可以编辑城市标签，查看最近一次决策路径，以及当天的观察、补看、话题接收和确认送达次数。

从 v1.0.0 升级前，建议在本机备份插件配置和插件数据目录。插件 ID 保持不变，旧预设可继续读取，城市标签默认为空。人形触发、同城补看和话题加权默认关闭。**已开启主动素材的用户请留意**，本版会把清晰的单人日常活动纳入可选话题。若只想保留观察，请在升级前关闭 `share_interesting`，或撤回陪伴插件中的主动素材授权。

## 买摄像头前先确认什么

只看商品页上的“云台”“支持 ONVIF”还不够。**视频、位置反馈、指定位置移动、方向微调是四项独立能力。** 本插件在拍摄前后都会确认角度。按 [ONVIF PTZ 规范第 5.3.7 节](https://www.onvif.org/specs/2306/ONVIF-PTZ-Service-Spec-v2306.pdf#page=16)，未声明相应能力的设备可以省略位置或运动状态，这类设备即使能在其他软件中转动，也可能过不了本插件的检查。

| 要用的功能 | 当前版本对摄像头的要求 |
| --- | --- |
| 所有取景模式 | 可在内网用设备账号访问 ONVIF 和 RTSP。ONVIF 通过 HTTP 使用 `2020` 或 `80` 端口，可查设备身份、媒体配置和 PTZ 服务。`GetStatus` 须返回水平与俯仰坐标，并能确认 `IDLE`。 |
| 普通观察、空闲观察、三帧动作 | RTSP over TCP，端口 `554`，子码流 `/stream2` 可解码。动作模式还需要稳定连续出帧。 |
| 高清观察、中心放大 | 同一账号可读主码流 `/stream1`。中心放大由软件裁切完成。 |
| 保存位置、转向、回正、临时取景后复位 | 声明通用绝对坐标空间，支持 `AbsoluteMove` 和到位回读。异常时要能响应 `Stop`。 |
| 左、右、上、下微调 | 额外支持通用相对坐标空间和 `RelativeMove`。缺少它时，已能定位的设备仍可能用绝对预设位。 |
| 可选的人形触发 | 需设备启用人形检测，并能通过 ONVIF PullPoint 提供本驱动可解析的 `IsPeople` 事件。仅在手机 App 收到提醒无法证明兼容。 |

两路 RTSP 路径和端口是本版驱动的具体约定。两路可以分开验证。预设坐标保存在本机。**普通取景和定时观察无需机内 AI、内置预设位、存储卡、光学变焦或云录像订阅**。人形事件是可选能力。光有 RTSP 的固定机、只有手机 App 能转动的机型，以及只能连续转动却无法回读位置的设备，无法直接完成这套流程。

> 可以把这段话发给卖家
> 请按实际发货的硬件版本和固件确认。相机能否在同一局域网内使用本地账号读取 RTSP 主、子码流？ONVIF 的服务端口和路径是什么？PTZ 的 GetStatus 能否返回 PanTilt 的 x、y 以及 IDLE 或 MOVING？能否执行 AbsoluteMove、RelativeMove 和 Stop？能否提供去掉账号、序列号和地址的实测结果？

### 其他云台摄像头能用吗

| 型号或设备类型 | 当前结论 | 先核对什么 |
| --- | --- | --- |
| TL-IPC48AW-PLUS V5.0 | **同一台实机跑通** | 已验证配对、两路取景、微调、预设转向、复位、空闲补看与 ONVIF 人形回报。 |
| 同名 V6.0、其他 TL-IPC | 待验证 | 同一商品名不保证固件接口相同。先跑只读检查，再验证视频和回位。 |
| [Tapo C200 / C210](https://www.tp-link.com/hk/support/faq/2680/) | 可优先试验，未实测 | [常见端口和码流路径](https://www.tp-link.com/us/support/faq/4465/)接近。仍要核对设备账号、PTZ 状态和绝对移动。 |
| [海康威视网络云台](https://supportusa.hikvision.com/support/solutions/articles/17000129064-how-do-i-get-my-rtsp-stream-) | 通常需调整驱动 | 常用 `/Streaming/channels/101` 和 `/Streaming/channels/102`，需要匹配码流和 ONVIF 能力。 |
| [Reolink 网络云台](https://support.reolink.com/articles/360007010473-How-to-Live-View-Reolink-Cameras-via-VLC-Media-Player/) | 通常需调整驱动 | 常见路径含 `Preview_01_main` / `Preview_01_sub`，[默认 ONVIF 端口 8000](https://support.reolink.com/articles/360003601394-How-to-Add-Reolink-Cameras-to-Blue-Iris/)不在本版允许列表中。 |

品牌示例只用来说明接口差异。购买前请核对[具体机型、固件与测试步骤](docs/hardware.md)。欢迎用[脱敏反馈模板](docs/verification.md#反馈其他机型)记录测试结果。

## 主机和软件

| 部分 | 运行条件与选配建议 |
| --- | --- |
| 电脑 | 运行 AstrBot 的 Windows 主机能访问摄像头。使用远程视觉模型时，建议从 4 核 CPU、8 GB 内存、SSD 起步。多插件或 4K 解码建议 16 GB 内存。以上是选配建议，未测出最低配置。 |
| 运行环境 | 建议 Windows x64、Python 3.12、带 Tk 的桌面环境。配对和运行使用同一 Windows 用户。凭据使用 [Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 保护。当前配对方式不支持普通 Linux、NAS 容器或 WSL。 |
| 视觉与对话 | 私聊主模型要支持工具调用。图像理解模型要能接收图片，动作观察需支持单次三张图。两者可用同一个模型。远程推理无需专用显卡，本地部署模型另计资源。 |
| 网络 | 主机能直连相机的内网 IPv4 地址和相应端口。建议固定 DHCP 租约，禁止把摄像头和管理端口映射到公网。 |
| 可选联动 | 陪伴插件 7.6.6 上验证了 CEP v2 扩展接口。独立私聊取景不依赖它，启用自主观察才需要连接并授权。无需改陪伴插件源码。 |

## 安装和第一次取景

1. 给摄像头通电、联网并完成激活，开启厂商提供的局域网 ONVIF 与 RTSP 访问，准备有视频读取和云台操作权限的本地设备账号。
2. 在 [AstrBot 插件管理](https://docs.astrbot.app/use/plugin.html) 中安装上方发行 ZIP。默认关闭镜头。确认 AstrBot 的 Python 环境已装好 [requirements.txt](requirements.txt) 中的依赖。
3. 在 AstrBot 根目录打开 PowerShell，使用运行机器人的同一个 Python 执行下面的配对工具。只在本机窗口输入设备凭据。配对只核验设备身份。

   ```powershell
   python .\data\plugins\astrbot_plugin_ptz_vision\pair.py
   ```

4. 建议先做只读检查。它只查询已配对的设备，不扫描网络、不转动、不取景、不调用模型。通过后仍要分别验证视频和实际移动。

   ```powershell
   Push-Location .\data\plugins
   try {
       python -m astrbot_plugin_ptz_vision.check_camera
   } finally {
       Pop-Location
   }
   ```

5. 在插件配置填好下表前五项，核对后开启 `enabled` 并保存。请使用自己的适配器 ID 和人格 ID。
6. 在**同一台电脑**登录 AstrBot 管理面板，打开侧栏「镜头工作台」。先「读取位置」，用手机确认朝向并保存第一个预设位。第一个位置用于回正。调整到第二处后再保存。仅给允许空闲时取景的位置勾选授权。
7. 在绑定的 QQ 私聊里发「镜头状态」「镜头位置」，再试“看看当前画面里桌上有什么”。确认画面可用后，再试“看看二号位，然后回到原来的方向”。

| 配置 | 填写方式 |
| --- | --- |
| `platform_id` | QQ 适配器实例 ID，与 AstrBot 中配置的名称一致 |
| `bot_id` | 实际接收消息的机器人 QQ 号 |
| `owner_id` | 唯一获准使用的私聊用户 QQ 号 |
| `persona_id` | 当前私聊生效的人格 ID |
| `provider_id` | AstrBot 已配置的多模态供应商 ID |
| `view_hint` | 可选的方向说明，如“一号位是书桌，二号位是窗边” |
| `enabled` | 镜头总开关，默认关闭 |
| `idle_enabled` / `share_interesting` | 分别控制空闲观察和主动联系素材，默认均关闭 |
| `idle_after_minutes` / `consider_minutes` | 默认空闲 10 分钟后开始判断，之后每 20 分钟考虑一次 |
| `people_enabled` / `person_rearm_seconds` | 人形触发默认关闭。设备没有报告离开时，默认连续 60 秒未报人形后才能重新触发 |
| `same_city_fallback` | 默认关闭。开启后，在工作台编辑每个机位，为同组填完全相同的非空城市标签 |
| `return_boost` | 久无人形后的话题加权，默认关闭。需要人形触发、主动素材开关与对应授权 |
| `empty_rounds_before_boost` / `person_silence_minutes` | 默认同组连续 3 个完整空轮，且在线连续 60 分钟无人形阳性信号 |

## 私聊与自主观察

- “你看看我手上在做什么。” 机器人可选择约两秒内的三帧观察。它可以描述可见动作，无法据此确认身份、意图或持续时长。
- “去二号位看一眼再回来。” 临时取景会先尝试恢复原朝向，再交给视觉模型识别。
- “转到二号位停住。” 只转动，不拍照。若想恢复，发送「镜头回正」。

| 私聊指令 | 作用 |
| --- | --- |
| 镜头状态 / 镜头位置 | 读取当前服务状态或云台方向，不拍摄 |
| 镜头回正 | 回到第一个预设位 |
| 镜头停止主动 / 镜头开启主动 | 单独控制空闲观察，保留私聊按需取景 |
| 镜头暂停 / 镜头恢复 | 暂停或恢复插件调用，暂停状态跨重启保留 |

**陪伴联动为可选功能。** 开启所需的空闲开关后，在陪伴小屋选择对应的本人私聊窗口，打开「行动 → 外部插件授权」，选择 `astrbot_plugin_ptz_vision`。允许“生活、日程与实况天气”即 `role_context.read`，用于判断忙碌、睡眠和免打扰。需要分享时再允许“提交主动联系素材”即 `proactive.signal`。回到镜头工作台刷新确认。

空闲时只能查看勾选授权的预设位。每次判断和每个角度的单帧识别都可能产生模型费用，每天没有固定取景次数上限。启用人形触发时，首看必须是当前方向唯一对应的授权位。遇到画面不清、多人、疑似入睡、隐私、控制权变化或用户开始聊天时，停止本轮。

例如，同城补看开启后，机器人先看一号位，确认无人且没有重点，再从二号位看见一位清醒的人在读书。它可以向陪伴插件提供“读到什么有意思的地方了？”作为开场建议。一轮最多提交一个话题，同类话题被接收后一小时内去重。决定联系的时间、免打扰、连续未回复暂停和额度仍由陪伴插件管理。镜头插件没有独立的主动发送通道。

在「镜头工作台」点「刷新状态」，可区分定时决策、人形触发、实际观察、同城补看、素材接收与确认送达。详见[决策树与统计口径](docs/decisions.md)。

## 数据边界与停用

- 图像在内存中解码并发送给你选定的视觉模型。插件不保存照片、不录音。若模型由远程服务提供，图像会离开本机。代理、供应商和聊天系统可能有各自的留存策略。请只在获准的空间使用。
- 陪伴插件收到文字。空闲摘要在插件内存中最多保留 15 分钟，主动联系素材的提交有效期为 10 分钟。正常对话或记忆记录的保存期限由相应服务设置决定。
- `today.json` 只记录北京时间的当日日期与汇总数字。最近决策路径、去重状态和待确认的回执标识只留在内存中。暂停、撤权或重载后回执可能无法补记。
- 预设位只限制**空闲观察**。在授权私聊里可以看当前朝向或小幅转动。相机自身的人形跟踪、巡航或其他客户端仍可能改变镜头方向。取景前后若检测到偏移，本次画面会被丢弃。
- 复位未确认时插件会暂停。主动总暂停可能让镜头停在当时的位置。暂停只影响本插件，不能撤回已提交的请求或关闭厂商录像。
- 本机数据位于 `data/plugin_data/astrbot_plugin_ptz_vision/`。请勿上传配对文件、预设、日志、配置、完整码流地址或现场图像。换机时须重新配对。

## 许可证与参考

本项目按 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE) 公开源代码，标识为 `LicenseRef-MITNC-1.0`。许可含针对 Anthropic 及相关主体的排除条款，使用和再分发请阅读[完整文本](LICENSE)。[许可模板来源](https://github.com/the-shop/mitnc)。第三方项目及依赖保留各自的许可证。

设备控制参考了 [open-tplink-ipc](https://github.com/tree-lancer/open-tplink-ipc) 的机型验证信息与 [ONVIF PTZ 规范](https://www.onvif.org/specs/2306/ONVIF-PTZ-Service-Spec-v2306.pdf)。本插件通过 Python 直接访问设备，无需另行启动该项目。

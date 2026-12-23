# 选摄像头与适配其他机型

[返回项目主页](../README.md) · [执行实机检查](verification.md)

如果希望买到后尽量少调试，优先核对 **TL-IPC48AW-PLUS、硬件 V5.0、固件 1.0.3 Build 260119 Rel.38255n**。这是目前跑通的组合。产品名称、外壳、像素数或“支持 ONVIF”都不能单独证明兼容。[厂商产品页](https://www.tp-link.com.cn/product_3279.html?v=specification)可以核对产品能力，购买时仍需查看机器铭牌与固件版本。

## 先判断自己需要哪种能力

| 摄像头能做什么 | 按 v1.0.0 的行为判断 |
| --- | --- |
| 只有手机云服务或私有 App | 没有当前驱动所需的本地接口。仅在厂商提供正式本地接口时考虑单独实现驱动。 |
| 只有 RTSP 或 USB 视频 | 能提供画面，但当前入口会先检查 ONVIF 身份和云台状态。需要另做固定视角模式。 |
| 有 ONVIF 和视频，只能按方向连续转动 | 有方向控制也不能保证准确到位。无坐标或无停稳反馈时，不能用于本插件的自主取景。 |
| 有坐标、运动状态和匹配的 RTSP 路径 | 可以测试当前朝向取景。若缺少绝对移动能力，不能按本版方式保存和调用预设。 |
| 再支持绝对移动、异常停止和复位 | 可进一步验证预设位与空闲观察。若没有相对移动，方向微调不可用。 |
| 也提供相对移动，主子码流均匹配 | 具备完整功能的候选条件。还需验证移动方向、幅度、停止、回位和视频时效。 |

[ONVIF Profile S](https://www.onvif.org/profiles/profile-s/) 和 [Profile T](https://www.onvif.org/profiles/profile-t/) 涵盖多种设备能力。具体设备是否提供某个动作和完整状态，要结合 [PTZ 规范第 5.3 节](https://www.onvif.org/specs/2306/ONVIF-PTZ-Service-Spec-v2306.pdf#page=11)与实机结果判断。可在 [ONVIF 产品数据库](https://www.onvif.org/conformant-products/)核对型号和固件，认证范围与版本有关。

## 设备与网络接口清单

以下约束对应当前 Python 驱动。有些来自硬件，有些来自本版实现。换品牌前先区分两者。

### 1. 能验证同一台相机

- 主机到相机可直连，支持私有 IPv4 网段 `10.0.0.0/8`、`172.16.0.0/12` 和 `192.168.0.0/16`。使用稳定的地址。配对后不依赖广播发现。
- 设备入口为 HTTP 的 `/onvif/device_service`，端口仅允许 `2020` 或 `80`。使用 SOAP 和 WS-Security UsernameToken PasswordDigest。只支持 HTTPS、只接受另一种鉴权方式或只开放其他端口时需要改驱动。
- `GetDeviceInformation` 至少要有型号和序列号。插件使用型号、序列号、硬件标识生成设备指纹。固件升级、改地址或换机后先确认身份，不能把同一 IP 当成同一设备。
- `GetCapabilities` 返回 Media 与 PTZ 的 `XAddr`。当前校验要求 HTTP、与配对地址完全相同的主机和显式端口、路径匹配 `/onvif/[A-Za-z0-9_/-]+`。返回主机名、不同端口或非标准路径时，需做受约束的适配。不要关闭地址校验。
- 使用 Media v1 的 `GetProfiles`，选择第一个具有可用 Profile token 和 PTZConfiguration token 的媒体配置。只有 Media2 或多镜头对应关系不同的设备需专门适配。设备控制和两路视频共用同一组本地账号密码。

对应实现见 [device.py](../device.py) 和 [camera.py](../camera.py)。ONVIF 入口使用 HTTP，取流使用 RTSP over TCP。请限定在受信任的局域网或隔离网络内使用，避免将端口直接暴露到公网。

### 2. 能回读、到位和停止

| 接口或字段 | 本版如何使用 |
| --- | --- |
| `GetConfigurationOptions` | 查询运动空间。设备明确不支持该操作时回退至 `GetNodes`。需要可用的范围和通用坐标空间标识。 |
| `GetStatus → Position/PanTilt` | 必须返回有限数字 x、y，值在 `[-1, 1]` 内。缺失、越界或设备报错时放弃取景。 |
| `GetStatus → MoveStatus/PanTilt` | 可识别 `IDLE` 和 `MOVING`。缺失、`UNKNOWN` 或无法连续确认停稳时放弃取景。 |
| `AbsolutePanTiltPositionSpace` / `AbsoluteMove` | 保存本地预设，转到指定坐标，临时取景后回到操作前的位置。相机可以没有原生 `SetPreset`、`GotoPreset`。 |
| `RelativePanTiltTranslationSpace` / `RelativeMove` | 私聊与工作台的小幅调整。默认水平方向一步 ±0.05，俯仰一步 ±0.09。使用相对微调还需要绝对位置范围。 |
| `Stop` | 移动异常或取消时尝试停止 Pan/Tilt。命令超时后不会反复重发同一动作。只读检查不会触发 Stop。 |

当前只解析 URI 含 `GenericSpace` 的对应坐标空间，声明范围需在 `[-1, 1]` 以内。归一化位置不等于角度。不同机型的机械行程、镜像、倒装和坐标原点会改变转动方向与幅度。**不能把 V5 的坐标差值当作所有机型的 90°。**

驱动的停稳轮询窗口默认为 9 秒，通常间隔约 180 毫秒，要求两次稳定读数。水平允许差小于 0.004，俯仰允许差小于 0.012。网络延迟会增加总耗时。若设备回读精度不足，先检查固件和坐标换算，避免简单放宽阈值后误拍其他方向。

工作台用手机实景辅助标定。方向图只表示相对关系，按已验证机型的行程估算。更换安装位置、倒装或升级固件后，先停用空闲观察，再重新检查每个授权视角。建议关闭厂商巡航和自动跟踪，以免其他控制端改变取景方向。取景前后的读数无法证明两次检查之间绝无偏移。

### 3. 能提供可解码的实时画面

| 场景 | 传输要求 | 实测样机 |
| --- | --- | --- |
| 普通、空闲、动作 | RTSP/TCP，端口 `554`，路径 `/stream2` | 640 × 360。单帧或约两秒内的三帧 |
| 高清、中心细节 | RTSP/TCP，端口 `554`，路径 `/stream1` | 3840 × 2160。普通高清缩至 1600 × 900 后送入模型 |

- 主、子码流由 [frame_worker.py](../frame_worker.py) 选择。当前没有自动调用 `GetStreamUri` 来更改地址。只要编码能被本机 OpenCV 的 FFmpeg 后端解码即可。H.264 是便于排查的起点，使用 H.265 时应分别测试两路。
- 解码器接受宽度 160 至 4096、高度 90 至 2304 像素。中心模式先裁取宽高各一半的中间区域，再按需要缩放。单张输出最宽 1600 像素，JPEG 最大 2,000,000 字节。近乎全黑或严重遮挡的画面会被拒绝。
- [取景进程](../vision.py)的外层超时为普通单帧 12 秒、三帧动作 16 秒。启动慢、码流缓存过长或同时连接数不足，都可能使取景失败。优先使用能持续供电、能随时建立 RTSP 会话的设备。
- 1080p 主码流和较小的子码流适合一般室内用途。若要看手势，请优先保证子码流中手部足够清楚。高像素主码流不会自动提高三帧模式的分辨率。

## 迁移到其他品牌

下面列出需要逐项排除的差异。厂商资料能证明接口的常见形式，实际能力以手中的硬件与固件为准。

| 候选 | 已知差异或相近之处 | 可行路径 |
| --- | --- | --- |
| TL-IPC48AW-PLUS V6.0，或同系列其他硬件版本 | 当前只有 V5.0 实测。 | 先用已支持的端口配对、检查状态，再验两路视频和回位。没有把 V6 列为已兼容。 |
| [Tapo C200、C210 等有线供电云台机](https://www.tp-link.com/hk/support/faq/2680/) | [Tapo 官方 FAQ](https://www.tp-link.com/us/support/faq/4465/)列出 2020、554 和常见的 `stream1`、`stream2`。多镜头机型路径可能不同。 | 在 App 中创建本地摄像头账号。检查录像并发限制，实测 `GetStatus`、`AbsoluteMove` 与 `RelativeMove`。端口相同只能减少一项适配工作。 |
| [海康威视 IP 云台](https://supportusa.hikvision.com/support/solutions/articles/17000129064-how-do-i-get-my-rtsp-stream-) | 第一通道常见路径为 `/Streaming/channels/101` 与 `/Streaming/channels/102`。 | 增加厂商码流映射，核对实际通道、ONVIF 用户权限、服务端口和 PTZ 坐标系。 |
| [Reolink IP 云台](https://support.reolink.com/articles/900000621783-How-to-Configure-Reolink-Ports-Settings/) | 部分机型或硬件版本不开放相应端口。[默认 ONVIF 端口](https://support.reolink.com/articles/360003601394-How-to-Add-Reolink-Cameras-to-Blue-Iris/)常为 8000，[常用视频路径](https://support.reolink.com/articles/360007010473-How-to-Live-View-Reolink-Cameras-via-VLC-Media-Player/)为 `/Preview_01_main` 和 `/Preview_01_sub`。 | 核实支持后增加受限端口及主子码流映射，再验证服务地址、鉴权、回读和复位。当前版不能直接填写端口 8000。 |

### 开发者适配顺序

1. **先查设备身份。** 在 [device.py](../device.py) 和 [pair.py](../pair.py) 处理额外的明确端口、鉴权及配对字段。不要把用户名、口令或完整流地址放进模型参数。
2. **再接视频。** 在 [frame_worker.py](../frame_worker.py) 提供机型对应的固定路径，或从已认证的 Media 服务读取并校验流地址。保持配对主机限制，拒绝跳转到其他设备。
3. **最后接运动。** 在 [camera.py](../camera.py) 转换坐标与步长。若只有硬件预设位，可设计硬件 token 映射，但仍需验证实际到位和安全回位。不能可靠回读的设备应禁用自动转向。
4. **保留授权边界。** [controller.py](../controller.py) 负责互斥、授权复核、取景前后检查和复位。[companion.py](../companion.py) 只通过 CEP v2 提交文字。换摄像头时无需为此改动陪伴插件。
5. **用实际画面校准。** 如需更改方向图或描述，检查 [工作台](../views/camera/app.js) 与 [工具说明](../main.py) 中的 V5 行程估算。用两处安全视角完成[验收清单](verification.md)，再开启空闲观察。

## 电脑如何选配

本版一次只操作一台相机，按需短时解码。远程推理时，主机主要承担 Windows、AstrBot、消息适配器和视频解码。没有固定的录像盘容量或显存门槛。

- **现有电脑**可先试普通取景、三帧和高清，观察启动延迟、内存余量和多插件同时工作时的响应。先测试，再决定是否升级。
- **新购小主机**可从 4 核 x64 CPU、8 GB 内存和 SSD 选起。希望同时运行多插件、桌面客户端和 4K 解码时建议 16 GB 内存。该建议没有经过最低配置压测。
- **本地视觉模型**需要按模型大小、量化方式、输入图片数量和推理框架单独估算内存与显存。使用远程模型会产生网络和模型调用成本。
- **长期运行**需要持续供电、避免主机休眠，保持运行用户可以解密配对文件。无需为本插件购买存储卡、录像机或专用 AI 加速卡。

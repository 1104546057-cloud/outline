# Cursor 新对话接入指南：室外项目 → 服务器 → 车端（网页 / 终端）

更新时间：2026-11-09（北京时间；客户端已集中到 tools/cursor_connect.py，指南仅保留教程）。这是当前室外项目的接入说明。地址和设备身份应在每次连接时核实，在线状态不能沿用上次聊天的结论。

## 1. 在 Cursor 新对话中直接粘贴这段

```text
请先阅读当前工作区的《Cursor新对话接入指南.md》和 tools/cursor_connect.py。
本次操作的是室外巡检项目 DevicesWebControl。

本地项目：C:\Users\11045\Desktop\室外巡检项目开发\DevicesWebControl
生产网页：https://8.134.135.58:52734
服务器：huyunfeng@8.134.135.58，SSH 端口 22
既有 SSH 私钥：C:\Users\11045\.ssh\huyunfeng_openssh.pem
服务器项目：/home/huyunfeng/projects/DevicesWebControl
服务器服务：outdoor-deviceswebcontrol.service（systemctl --user）

目标车辆：室外巡检车01，平台 device_id=1，ZeroTier IP=10.139.91.240
车端用户/主机：wheeltec / wheeltec
车端工作目录：/home/wheeltec/Dong/DevicesWebControl

请实际执行连接和只读验证：
1. 用上述私钥连接服务器，确认 hostname、whoami、项目路径和室外服务。
2. 运行服务器 tools/cursor_connect.py status，检查平台健康、车辆身份、控制、媒体、Remote Access、录像与推理状态。
3. 按任务选择网页或命令行入口。仅需车端交互终端时可跳过网页，使用第 5 节方式 C；需要网页时打开 52734 并使用已有真实账号登录。服务器 API 验证成功不等于浏览器已登录。
4. 连接正确车辆。直连 SSH 可用则使用；直连不通时，通过第 5 节方式 C 持续交互，或用 tools/cursor_connect.py vehicle 执行单次命令。两者均走平台 Remote Access 反向通道。
5. 确认车端 hostname=wheeltec、whoami=wheeltec，核对服务和路径；分别报告控制、摄像头、推理的真实状态。

先只读，连接成功不要顺手重启、发运动指令、启停 DAI、启动录像或更改网络。
后续修改按我的具体任务执行，保留现有未提交改动，部署前先比对服务器/车端实际文件。
密码、Token、私钥内容不得写进文件、命令参数、报告或聊天；缺少车端密码时请我在交互式终端输入。
浏览器证书提示由我手动处理，不自动绕过。
室内 18443、旧室外 52733/:88 和 DAI 10.139.91.78 不是这台目标车辆，不要混用。
```

建议在 Cursor 打开 `DevicesWebControl` 文件夹，再把本文件用 `@文件` 加入新对话。只粘贴上面这一段也能明确连接目标。

## 2. 已确认的入口与路径

- Windows 工作区：`C:\Users\11045\Desktop\室外巡检项目开发\DevicesWebControl`。
- 当前生产网页：`https://8.134.135.58:52734`，使用 HTTPS。
- 网页路由：`/video-analysis` 视频识别分析、`/patrol/results` 巡检成果、`/remote-access` 远程访问、`/devices` 设备管理。
- 服务器：`huyunfeng@8.134.135.58:22`，主机名 `icclab-aliyungz`。
- 服务器项目：`/home/huyunfeng/projects/DevicesWebControl`。
- 服务器 Python：该项目的 `.venv/bin/python`。
- 服务器服务：用户级 `outdoor-deviceswebcontrol.service`；不要漏掉 `--user`。
- 目标车辆：平台 `id=1`、名称 `室外巡检车01`、IP `10.139.91.240`。先查平台设备列表再连接；身份不一致时先查清楚。
- 车端用户与主机名：`wheeltec`；车端目录 `/home/wheeltec/Dong/DevicesWebControl`。
- 车端主要服务：系统级 `DevicesWebControl-robot_control_server.service`、`DevicesWebControl-camera.service`。
- DAI 推理节点：`10.139.91.78:9100`，独立于车端，连接车端不要求启动它。

2026-10-14 实测：服务器 SSH、HTTPS 平台状态查询、平台反向车端终端均成功。车端登录返回主机/用户 `wheeltec`，上述两个车端服务 `active`。这只是该次验证结果，不代表以后一直在线。

## 3. 第一步：Windows PowerShell 连接服务器

以下命令在本机 Windows PowerShell 执行：

```powershell
ssh -i C:\Users\11045\.ssh\huyunfeng_openssh.pem -o BatchMode=yes -o ConnectTimeout=10 huyunfeng@8.134.135.58
```

连接后的服务器终端执行：

```bash
hostname
whoami
cd /home/huyunfeng/projects/DevicesWebControl
pwd
systemctl --user is-active outdoor-deviceswebcontrol.service
.venv/bin/python tools/cursor_connect.py status
```

也可在 Windows 一次完成平台状态检查：

```powershell
ssh -i C:\Users\11045\.ssh\huyunfeng_openssh.pem -o BatchMode=yes huyunfeng@8.134.135.58 'cd /home/huyunfeng/projects/DevicesWebControl && .venv/bin/python tools/cursor_connect.py status'
```

`status` 只读取状态，不启动录像、不启停推理、不发送云台或底盘动作。它在已授权服务器 SSH 会话中使用项目现有账号生成三分钟内存登录凭据，调用经过认证的平台接口，不打印 Token，也不创建或重置账号。

脚本使用服务器已部署的公钥证书 `/home/huyunfeng/.config/outdoor-dwc/tls/server.crt` 作为信任来源，并校验 HTTPS 地址。它不读取 TLS 私钥，也不绕过浏览器证书提示。

重点查看：

- `platform_health.status` 是否为 `ok`。
- `vehicle` 身份是否仍是室外巡检车01、`id=1`、`10.139.91.240`。
- `control_connected`、`media_connected` 与 `remote_access.connected`，这三个状态分别判断。
- 摄像头 `recognition.camera.online`，以及推理 `enabled/online/stopped/live`。推理停止时摄像头仍可在线。
- `recording.recording`：有人正在录制时，不通过重启服务中断录像。

仅有设备 `status=online` 不足以证明车端连接有效；关机后此字段可能暂时滞后。还要检查各通道和真实响应。

## 4. 第二步：打开对应网页

浏览器打开：

```text
https://8.134.135.58:52734/video-analysis
https://8.134.135.58:52734/patrol/results
https://8.134.135.58:52734/remote-access
```

如果跳转到 `/login`，使用已有真实账号登录。不要照搬旧交接文档中的默认密码。登录态主要通过 Cookie `access_token` 传递，不能直接假设加 Bearer Token 就可调用所有接口。

出现自签名证书提示时，由用户在自己的浏览器中手动处理。Cursor 不自动关闭校验或绕过浏览器安全提示。服务器状态检查可以先完成，不要把浏览器证书阻拦误判为平台服务故障。

进入视频页后选中室外巡检车01。图像应有持续变化的新帧；设备列表在线、旧画面、单次成功快照都不能独立证明视频持续正常。

## 5. 第三步：连接车端

### 方式 A：本机经 ZeroTier 直连

在 Windows PowerShell 执行：

```powershell
ssh -o ConnectTimeout=8 wheeltec@10.139.91.240
```

需要密码时在终端交互输入。没有已经配置并验证过的车端免密密钥时，不要宣称能免密直连。

直连超时不代表车辆没有互联网，也不代表平台 Remote Access 已断开。不要为解决一次直连失败就更改车端网络、删除路由或重装 ZeroTier。

### 方式 B：通过平台反向通道连接（直连失败时使用）

车端 Remote Access Agent 主动连接平台，平台再转接车端本机 SSH。服务器不必能直接路由到车端 ZeroTier IP。它不是普通 `ssh -J` 跳板。

在 Windows PowerShell 执行：

```powershell
ssh -t -i C:\Users\11045\.ssh\huyunfeng_openssh.pem -o BatchMode=yes huyunfeng@8.134.135.58 'cd /home/huyunfeng/projects/DevicesWebControl && .venv/bin/python tools/cursor_connect.py vehicle'
```

它默认执行只读诊断：主机名、用户名、当前目录和两个车端服务状态。若出现 `Vehicle SSH password (not saved):`，在该交互式终端输入车端口令；输入不会回显，也不会保存。Cursor 自动执行器无法交互时，请用户在终端完成输入，不要把密码改成命令参数。

执行指定只读命令的例子（依然在 Windows PowerShell）：

```powershell
ssh -t -i C:\Users\11045\.ssh\huyunfeng_openssh.pem -o BatchMode=yes huyunfeng@8.134.135.58 'cd /home/huyunfeng/projects/DevicesWebControl && .venv/bin/python tools/cursor_connect.py vehicle --command "hostname; whoami; pwd; ip route get 192.168.1.11"'
```

默认命令超时为 35 秒。确有必要时用 `--timeout 60`。超时只表示本次等待结束，不能保证远端命令已经被终止；不要用长时间前台任务测试连接。

本脚本也支持 `--sudo`，但接入检查不需要它。仅在用户具体任务已经授权特权操作、且目标核实后使用。已经安全注入执行环境的车端凭据可以通过 `DWC_VEHICLE_PASSWORD` 读取；本指南不提供其值，也不建议把口令写入 PowerShell 历史、`.env` 或仓库。

网页方式：在 `/remote-access` 选择室外巡检车01，进入 SSH 终端；使用 `wheeltec` 登录。该页另有文件管理和远程桌面，车端桌面目录是 `/home/wheeltec/Desktop`。

车端关机或 `remote_access.connected=false` 时，先报告离线并等待车辆开机/网络恢复。不要反复重启服务器，不要把室外巡检车02或 DAI 当作替代目标。

### 方式 C：服务器终端中的持续交互会话

交互客户端、文件上传和文件下载均由 `tools/cursor_connect.py` 提供。本指南只保留使用步骤；不要再从 Markdown 提取 Python 代码执行。

#### C1. 登录服务器

在已配置该连接别名的本机 Windows PowerShell / Windows Terminal 中执行：

```powershell
ssh -tt lab-server-huyunfeng-self-driving-car
```

其他电脑也可使用第 3 节的既有服务器账号和密钥，并为 `ssh` 增加 `-tt`。已经在服务器交互式终端中时，无需再次登录。

#### C2. 打开车端交互终端

在服务器终端执行：

```bash
cd /home/huyunfeng/projects/DevicesWebControl
.venv/bin/python tools/cursor_connect.py shell
```

`ssh` 子命令与 `shell` 等效。工具先核对目标仍是 `id=1`、`室外巡检车01`、`10.139.91.240`，然后通过平台现有通道打开车端终端。车端离线时会报错，请等待车辆开机或联网。

出现车端 OpenSSH 密码提示后，在当前终端输入 `wheeltec` 用户的密码。密码不回显、不保存。认证后先用以下只读命令核对身份：

```bash
hostname
whoami
pwd
```

预期主机名和用户名为 `wheeltec`；目录以实际输出为准。建立交互连接本身不自动执行车端命令。

#### C3. 按键、窗口与退出

- 普通输入、中文、方向键、Tab 和控制字符实时转发，输出实时显示。
- `Ctrl+C` 发给车端，用于中断当前前台程序。
- 在车端 Shell 输入 `exit`，或在合适的 Shell 状态下按 `Ctrl+D`，退出车端会话；`Ctrl+]` 直接断开客户端并返回服务器终端。
- 窗口尺寸变化会转发给车端。正常退出、断线及可处理的进程终止会恢复服务器终端设置；异常后回显不正常时，在服务器终端执行 `stty sane`。
- 此模式没有原单次命令模式的 35 秒等待期限，不自动重连或重放输入。
- 如果全屏程序提示 `TERM` 未设置，可在车端当前 Shell 执行 `export TERM=xterm-256color`，只影响该次会话。

本工具转发的是终端数据，不能直接作为原生 `ssh -J`、SCP 或 VS Code Remote SSH 的传输入口。文件传输使用下一节的专用命令。

### 方式 D：服务器与车端之间上传、下载文件

所有命令都在服务器的项目根目录执行。若当前仍在车端 Shell，先退出或另开一个服务器终端。这里的“本地路径”指服务器文件路径，不是 Windows 电脑路径。

#### D1. 上传：服务器文件 → 车端文件

```bash
.venv/bin/python tools/cursor_connect.py upload /tmp/example.txt /home/wheeltec/example.txt
```

只有两个必填参数：第一个是服务器源文件，第二个是车端目标文件。

#### D2. 下载：车端文件 → 服务器文件

```bash
.venv/bin/python tools/cursor_connect.py download /home/wheeltec/example.txt /tmp/example-downloaded.txt
```

只有两个必填参数：第一个是车端源文件，第二个是服务器目标文件。命令输出传输方向和字节数，失败时以非零状态退出。

#### D3. 路径和覆盖规则

- 车端路径推荐填写真实绝对路径，如 `/home/wheeltec/Dong/DevicesWebControl/robot_control_server.new.py`。客户端读取 Agent 报告的文件根目录，自动换算为接口路径；用户不用填写 `/Dong/...` 这样的接口虚拟路径。
- 也接受相对于车端文件根目录的路径，例如 `Dong/DevicesWebControl/example.py`。当前目标车报告的根目录为 `/home/wheeltec`，不能访问该范围以外的文件。
- 上传目标以 `/` 结尾时，使用源文件名；下载目标为服务器已有目录时，使用车端文件名。目标父目录需要已存在，路径有空格时使用引号。
- 上传和下载默认覆盖同名目标。上传由车端临时文件完成后替换；下载在服务器临时文件中完成并检查长度后替换，失败时保留原目标文件。
- 支持单个普通文件及二进制数据，不支持直接传目录；目录先打包再上传。上传压缩包不会自动解压。
- 默认传输网络超时为 180 秒，可按需在命令末尾加 `--timeout 300`。
- 文件传输使用平台认证和现有 Remote Access 通道，不需要再次输入车端 SSH 密码。交互终端登录仍需要车端账号认证。

#### D4. 上传代码不等于启用新版本

建议先上传成 `.new.py`，核对完整依赖和语法，再按具体任务备份、替换并重启对应业务服务。不要覆盖车端自己的配置、地图、运行数据或独立维护 Agent。更新维护 Agent 自身需要另外设计重连和回退步骤。

### 方式 E：旧的单次命令模式及帮助

第 5 节方式 B 的 `vehicle --command`、`--timeout`、`--sudo` 用法继续保留；不需要使用持续交互模式执行自动化单条命令。

```bash
.venv/bin/python tools/cursor_connect.py --help
.venv/bin/python tools/cursor_connect.py upload --help
.venv/bin/python tools/cursor_connect.py download --help
```

### 本次客户端验证记录

2026-11-09：已在本机模拟 HTTP/WebSocket 和虚拟终端中验证二进制与中文路径、空文件、覆盖、目录目标、路径范围、下载中断后原文件保留、交互按键、缩放、退出恢复及旧单次命令兼容性。

已通过真实平台向目标车家目录上传一个独立的 262174 字节测试文件并下载，内容 SHA-256 一致；测试文件随后清理。真实终端连接已取得车端 OpenSSH 密码提示，使用 Ctrl+] 正常断开并恢复终端；没有输入车端密码、没有执行车端命令。密码认证后的持续会话和全屏程序仍需由用户在终端实际验证。

上述验证没有更改后端服务、车端业务程序或手柄控制代码，也没有发出运动指令。本次只更新服务器的客户端脚本和本指南。

## 6. 接入后应核对的配置基线

以下是 2026-10-13 已部署配置与验收记录，用于定位，不代替当前只读检查：

- 有线摄像头：`192.168.1.11`，主流 `rtsp://192.168.1.11/live/0/MAIN`，实际 SDP 编码为 H.265。
- ONVIF 型号：`G3CLA-52PHM-S/G`。云台控制走摄像头 ONVIF；网页的底盘方向键走另一条控制链。
- 摄像头配置文件：车端工作目录中的 `gun-camera.conf`（旧版部署为 `/etc/devices-web-control/gun-camera.env`），可能含口令；不要 `cat` 全文到聊天或工具报告。
- 当前画质基线：转发分辨率 `1920×1080`，JPEG 质量 `85`。4G 带宽影响实际网页帧率，不能把配置上限当作实测值。
- 云台按钮为按住持续转动、松开停止；用户已确认实机操作正常。不要仅凭 ONVIF `IDLE` 或请求中的超时参数断言断网自动停止已验收。
- 视频页提供开始录制、停止并保存、时长和查看巡检成果；录像保存至服务器 `data/camera_videos/`，元信息为同名 JSON。
- 有该车进行中的巡检任务时自动关联；没有进行中的任务时 `task_id=null` 是正常结果，不应捏造关联。
- 视频成果可经 `/api/patrol-results/media/{relative_path}` 回放，支持 Range；持久化视频清单看巡检成果接口。`/api/devices/camera/recordings` 返回的是当前录制会话，不是历史成果清单。
- 车端 `eth0` 用于雷达，摄像头在 `eth1`。检查 `ip route get 192.168.1.11` 时应确认走摄像头接口；`carrier=off` 表示链路没有接通，先检查供电和网线。

接入不要求 DAI 推理在线；不要因为推理停止，就禁用车辆控制或把摄像头判为离线。

## 7. 后续任务的操作范围

首次接入只读，报告实际连接结果；用户另行要求修复时再按授权执行必要修改。不要因接入成功而自行移动、关机、重启整车、开始录像或启停推理。

本地有多项尚未提交的修改，服务器/车端文件也可能与本地不同。不要直接覆盖整套目录；修改前读取当前文件，备份后做目标补丁。

车端部署目录是平铺脚本目录。源码在本地 `agent/ros/`，实际运行文件在 `/home/wheeltec/Dong/DevicesWebControl/`；不要误以为车上也有同样的 `agent/ros/` 层级。

需要发布前端时，在服务器项目 `frontend` 目录使用其现有环境构建：

```bash
cd /home/huyunfeng/projects/DevicesWebControl/frontend
mise exec node@24.19.0 -- npm run build
```

先检查服务器环境是否仍有这个版本。不要上传 Windows 构建的 `dist` 覆盖服务器现有配置。

需要重启室外后端时，先确认没有人工录像或其他会受影响的任务，然后按当前任务授权操作：

```bash
systemctl --user restart outdoor-deviceswebcontrol.service
```

不要改动室内 `indoor-platform.service`、`18443`，旧室外 `52733/:88`，其他用户账号或 FRP。

## 8. 本文和脚本的维护

- 本地文档：项目根目录 `Cursor新对话接入指南.md`。
- 本地脚本：`tools/cursor_connect.py`。
- 服务器已放置同名脚本：`/home/huyunfeng/projects/DevicesWebControl/tools/cursor_connect.py`。
- 服务器文档副本：`/home/huyunfeng/projects/DevicesWebControl/Cursor-connect-guide.md`。
- 不依赖旧的 `/tmp/dwc-vehicle-terminal-run.py`，避免临时文件清理后新对话失去连接入口。
- `docs/handover-for-gpt-lab-server.md` 是较早的部署记录，其中旧 HTTP 地址、安全组状态、默认账号和车辆旧平台配置不能作为当前依据。
- 本说明不包含密码、Token 或密钥内容。没有有效凭据时只能请用户输入或提供已有凭据渠道，不能承诺凭空免密登录。

## 大车 ROS 一键覆盖更新

服务器开发目录为 `agent/ros/`。自写服务直接读取 INI 配置，不再将业务参数注入环境变量：

| 文件 | 读取者 |
| --- | --- |
| `iot_client.conf` | 主控、状态上报、远程维护 Agent；平台连接及上报参数 |
| `robot_control.conf` | 主控；导航、建图、路径和控制参数 |
| `camera.conf` | 相机服务和启动脚本；采集参数、端口及驱动启动参数。主控和 WebRTC 也读取相机端口 |
| `gun-camera.conf` | 相机服务和主控中的云台模块；网络相机及 ONVIF 参数 |
| `rtk.conf` | 主控、NTRIP、航向模块；共享定位和校正参数 |
| `dai-control.conf` | 主控；远程推理主机连接和服务控制参数 |

配置都放在项目工作目录。服务器实际配置权限 0600，已排除 Git。新维护服务器需要填写实际配置。各模块直接使用 Python 标准库 `configparser` 读取所需的 `.conf`，不经过公共配置模块，也不使用业务环境变量回退；相机启动脚本在脚本内部解析 `camera.conf`。

更新入口（在服务器项目根目录运行）：

```bash
.venv/bin/python tools/deploy_ros.py
```

脚本仅面向设备 ID 1（室外巡检车01），复用已有文件上传和维护终端。运行时输入一次车端 SSH/sudo 密码，仅在内存复用。

流程：检查配置及源码 → 核实设备和 Token → 打包上传 → 校验完整性 → 项目外保存恢复副本 → 停止服务 → 覆盖工作目录文件、安装服务单元和辅助脚本 → daemon-reload → 启动并检查连接。

- 不打包测试、缓存、备份、地图、轨迹、标定结果、日志、Git 元信息或旧 `.env` 文件；未命中排除规则的 `.md` 说明文档一同上传。
- 不清空车端工作目录，不删除运行数据。所有业务 `.conf` 安装在工作目录，无需再安装到 `/etc/devices-web-control/`。
- systemd 配置安装到 `/etc/systemd/system/`；辅助脚本安装到 `/usr/local/sbin/`。原生 ROS、Cartographer、systemd 配置格式保留。
- 更新时停止并启动主控、相机、上报、NTRIP、G70 和底盘 ROS 服务。远程维护 Agent、SSH、VNC 保持运行。
- 失败时保留车端 `/var/backups/devices-web-control/ros/` 的恢复副本，业务服务保持停止，没有自动回滚。
- 不执行初始化用的 `deploy.sh`，不安装依赖，不修改 sudo 权限。超时或终端中断时车端操作可能继续，应先检查状态。

本次配置格式改造仅在服务器完成，未向车端部署。车端在执行更新前仍使用旧版配置；旧 `/etc/devices-web-control/*.env` 在新版服务中不会再加载，无需为更新而先删除它们。


## 大车上位机手柄

主控进程中的 `joystick_control.py` 直接读取 `joystick.conf`，使用 Linux 输入接口，
不启动厂家示例手柄节点、不修改下位机固件。无需额外 Python 包。

- 左摇杆超过死区后只选择前进、后退，不按幅度缩放速度；前后常态目标速度均为 0.5 m/s。
- 右摇杆左右控制转向；按行驶方向换算角速度，使前进、倒车时的转向轮方向与摇杆方向一致。转向平滑在换算之前进行，避免前后切换时短暂打反。
- 前进并按住 Y，以 0.375 m/s² 从 0.5 m/s 提高至 2 m/s，约需 4 秒，与左摇杆推多远无关。
- 松开 Y，以 0.75 m/s² 在约 2 秒内恢复常速；左摇杆回中或倒车立即清除加速状态。
- A 软件急停优先于所有驾驶来源，同时取消导航；释放后需两个摇杆回中且 A/Y 松开 0.4 秒才重新允许驾驶。
- 设备按 `/dev/input/by-id/` 中带序列号的身份识别；拔出停车，重插后等待回中。
- 手柄操作接管时关闭导航速度出口并取消路线，回中后释放；导航须重新下发。
- `/dwc/joystick_status` 提供输入、连接、就绪、控制权和速度状态，便于只读检查。
- `python3 joystick_control.py --duration 60` 只读取并打印手柄状态，不向 ROS 或电机发速度。

`tools/deploy_ros.py` 会携带此模块、实际 `joystick.conf` 和地图导航速度重映射启动文件。
`joystick.conf` 与其余实际配置一样权限为 0600，不提交 Git。

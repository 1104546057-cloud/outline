# 无预建图 RTK 室外导航

该模式与原 AMCL 地图导航互斥，不读取 PGM/YAML 静态地图。G70 输出 WGS-84，前端高德地图点位（GCJ-02）在下发前转换为 WGS-84；车端再通过 `navsat_transform_node` 的 `/fromLL` 服务转换为本地 `map` 坐标。

定位链为：G70 `/gps/fix` + `/gnss/gpgga`、IMU `/imu`、轮式里程计 `/odom` -> `robot_localization` -> `map -> odom_combined -> base_footprint`。规划链为：200 m 滚动全局代价地图 + 16 m 激光局部代价地图 -> `move_base`。

安全门槛：仅接受 `gps_qual=4`（RTK Fixed）；定位超时、Float/单点、跳点均拒绝新目标。目标执行中持续失锁超过宽限时间后，Agent 会取消目标并发布零速度。G70 的 `NavSatStatus=GBAS` 不能单独区分 Fixed/Float，因此不会作为放行条件。

上线前必须在静止、架空轮或封闭场地完成：话题名/频率、IMU 航向和 `yaw_offset`、车体 footprint、TF 唯一发布者、激光 frame、低速参数、失锁停车和急停验证。默认 footprint 与速度是保守初值，不代表已经适配实车尺寸。

本车实测 G70 为 `/dev/wheeltec_gnss -> /dev/ttyACM0`，车载网络来自独立 Quectel 4G 模块。`ntrip_rtcm_client.py` 使用现有 4G 网络连接 FindCM，将 RTCM3 直接写入 G70 USB；不要求额外购买或配置 4G DTU。它从 `/gps/nmea_sentence` 取得新鲜 GGA 回传给 NTRIP caster，并通过本地状态文件向控制 Agent 暴露连接质量。

主控和 NTRIP 客户端各自使用 `configparser` 直接读取车端工作目录中的 `rtk.conf`，格式为 INI 的 `[rtk]` 节。服务器对应文件为 `agent/ros/rtk.conf`，权限为 0600，实际配置不提交 Git。凭据不进入网页、业务状态上报或日志。

不再通过 systemd 的 EnvironmentFile 加载业务参数；旧补充配置已改为清空该加载列表。ROS 的原生环境变量仍由启动配置管理。修改 INI 后需重启对应服务。

## WGS-84 道路采集与规划框架

道路采集由人工驾驶触发：操作员在网页点击一次“开始采集”，车端 Agent 随后从 `/gps/fix` 自动连续记录 WGS-84 轨迹；不需要逐点点击。只有新鲜的原始 GGA `gps_qual=4` 才会写入有效轨迹，失去 Fixed 时自动停止收点，恢复后继续。人工可暂停、继续、停止保存或放弃本次会话。

原始轨迹与生成后的道路网络只保存在车端 `road_workspace_dir`（默认 `/home/wheeltec/Dong/DevicesWebControl/rtk_roads`）。多次采集的支路可以合并为节点/道路边图，目标先吸附到最近道路节点，再由 A* 只读规划。现场验收前，规划结果只在网页预览，不会自动变成车辆运动命令。

`[rtk]` 节中的可选参数：

- `road_workspace_dir`：轨迹和道路网络目录。
- `road_preview_points`：网页预览最大点数，默认 500。
- `road_record_spacing_m`：原始轨迹最小去重间距，默认 1.0 米。
- `road_network_spacing_m`：生成道路网络前的采样间距，默认 0.25 米。
- `road_merge_radius_m`：相邻轨迹节点合并半径，默认 0.75 米；必须依据道路宽度和实测结果复核。

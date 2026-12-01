#!/usr/bin/env python3
"""Outbound WebSocket agent for ROS1 wheeltec control and media relay."""

import argparse
import asyncio
import base64
import json
import logging
import math
import os
import signal
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from configparser import ConfigParser
from pathlib import Path
from typing import Dict, Tuple

import rospy
import tf2_ros
import websockets
from actionlib_msgs.msg import GoalID, GoalStatus, GoalStatusArray
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped, Twist
from nav_msgs.msg import OccupancyGrid
from sensor_msgs.msg import NavSatFix
from std_srvs.srv import Empty
from rtk_navigation_core import RtkHealthTracker, RtkThresholds
from rtk_road_network import RoadWorkspace
from rtk_route_executor import RtkRouteExecutor
from rtk_heading import ALIGNED_TOPIC, install_heading, require_heading, heading_status
from rtk_velocity_guard import RAW_TOPIC, RtkVelocityGuard
from dai_runtime import gpu_ready_from_payload, parse_systemctl_show
from joystick_control import JoystickService, JoystickSettings
from std_msgs.msg import String
try:
    from move_base_msgs.msg import MoveBaseActionResult
except ImportError:
    MoveBaseActionResult = None
try:
    from geographic_msgs.msg import GeoPoint
    from robot_localization.srv import FromLL, FromLLRequest
except ImportError:
    GeoPoint = None
    FromLL = None
    FromLLRequest = None


SCRIPT_DIR = Path(__file__).resolve().parent
CONTROL_CONFIG = ConfigParser(interpolation=None)
with (SCRIPT_DIR / "robot_control.conf").open(encoding="utf-8") as config_file:
    CONTROL_CONFIG.read_file(config_file)
RTK_CONFIG = ConfigParser(interpolation=None)
with (SCRIPT_DIR / "rtk.conf").open(encoding="utf-8") as config_file:
    RTK_CONFIG.read_file(config_file)
DAI_CONFIG = ConfigParser(interpolation=None)
with (SCRIPT_DIR / "dai-control.conf").open(encoding="utf-8") as config_file:
    DAI_CONFIG.read_file(config_file)
CAMERA_CONFIG = ConfigParser(interpolation=None)
with (SCRIPT_DIR / "camera.conf").open(encoding="utf-8") as config_file:
    CAMERA_CONFIG.read_file(config_file)
CONFIG_FILE = SCRIPT_DIR / "iot_client.conf"
CMD_TIMEOUT_SEC = 0.5
MAX_LINEAR = 3.0
MAX_ANGULAR = 2.0
MANUAL_MAX_ANGULAR_RATE = float(CONTROL_CONFIG.get('control', 'manual_max_angular_rate', fallback="1.2"))
# Must stay root-owned; the sudoers rule only allows this exact path with no arguments.
POWER_OFF_SCRIPT = "/usr/local/sbin/dwc-power-off"
POWER_OFF_DELAY_SECONDS = 5
RECONNECT_DELAY_MAX_SEC = 2
WEBSOCKET_OPEN_TIMEOUT_SEC = 5
WEBSOCKET_PING_INTERVAL_SEC = 5
WEBSOCKET_PING_TIMEOUT_SEC = 5
MEDIA_SEND_TIMEOUT_SEC = 3
LOCAL_CAMERA_BASE = "http://127.0.0.1:" + CAMERA_CONFIG.get("camera", "port", fallback="8080")
LOCAL_CAMERA_URL = LOCAL_CAMERA_BASE + "/?action=stream&view={view}"
LOCAL_DETECTIONS_URL = LOCAL_CAMERA_BASE + "/detections"
LOCAL_DETECTION_CONTROL_URL = LOCAL_CAMERA_BASE + "/detections/control"
DAI_SSH_HOST = DAI_CONFIG.get('dai', 'ssh_host', fallback="10.139.91.78").strip()
DAI_SSH_USER = DAI_CONFIG.get('dai', 'ssh_user', fallback="dai").strip()
DAI_SSH_PORT = int(DAI_CONFIG.get('dai', 'ssh_port', fallback="22"))
DAI_SSH_IDENTITY_FILE = DAI_CONFIG.get('dai', 'ssh_identity_file', fallback="").strip()
if not DAI_SSH_IDENTITY_FILE and os.path.exists("/home/wheeltec/.ssh/id_ed25519"):
    DAI_SSH_IDENTITY_FILE = "/home/wheeltec/.ssh/id_ed25519"
DAI_SERVICE_NAME = DAI_CONFIG.get('dai', 'service', fallback="dai-remote-yolo.service").strip()
DAI_HTTP_STATUS_URL = DAI_CONFIG.get('dai', 'status_url', fallback=f"http://{DAI_SSH_HOST}:9100/status").strip()
DAI_SSH_TIMEOUT_SEC = float(DAI_CONFIG.get('dai', 'ssh_timeout', fallback="8"))
DAI_START_TIMEOUT_SEC = float(DAI_CONFIG.get('dai', 'start_timeout', fallback="60"))
DAI_SERVICE_LOCK = threading.Lock()
MEDIA_HEADER = struct.Struct("!BQ")
MEDIA_VIEW_CODES = {"color": 1, "depth": 2, "lidar": 3, "gun": 4}
SLAM_MAP_DIR = Path(CONTROL_CONFIG.get('control', 'slam_map_dir', fallback="/home/wheeltec/Dong/DevicesWebControl/slam_map"))
NAV_LOG_FILE = Path(CONTROL_CONFIG.get('control', 'nav_log_file', fallback="/tmp/devices_web_control_navigation.log"))
NAV_PREVIEW_MAX_SIZE = int(CONTROL_CONFIG.get('control', 'nav_preview_max_size', fallback="1000"))
MAPPING_PREVIEW_MAX_SIZE = int(CONTROL_CONFIG.get('control', 'mapping_preview_max_size', fallback="700"))
MAPPING_LOG_FILE = Path(CONTROL_CONFIG.get('control', 'mapping_log_file', fallback="/tmp/devices_web_control_mapping.log"))
MAPPING_ALGORITHM = "cartographer"
AMCL_POSE_STALE_SEC = float(CONTROL_CONFIG.get('control', 'amcl_pose_stale_sec', fallback="2.0"))
AMCL_MAX_COVARIANCE_X = float(CONTROL_CONFIG.get('control', 'amcl_max_covariance_x', fallback="0.25"))
AMCL_MAX_COVARIANCE_Y = float(CONTROL_CONFIG.get('control', 'amcl_max_covariance_y', fallback="0.25"))
AMCL_MAX_COVARIANCE_YAW = float(CONTROL_CONFIG.get('control', 'amcl_max_covariance_yaw', fallback="0.3"))
AMCL_SETTLE_SEC = float(CONTROL_CONFIG.get('control', 'amcl_settle_sec', fallback="2.0"))
AMCL_POSE_SAVE_INTERVAL_SEC = float(CONTROL_CONFIG.get('control', 'amcl_pose_save_interval_sec', fallback="5.0"))
ROS_SETUP = CONTROL_CONFIG.get('control', 'ros_setup', fallback="/opt/ros/noetic/setup.bash")
LIDAR_SETUP = CONTROL_CONFIG.get('control', 'lidar_setup', fallback="/home/wheeltec/wheeltec_lidar/devel/setup.bash")
WHEELTEC_SETUP = CONTROL_CONFIG.get('control', 'wheeltec_setup', fallback="/home/wheeltec/wheeltec_robot/devel/setup.bash")
CARTOGRAPHER_SETUP = CONTROL_CONFIG.get('control', 'cartographer_setup', fallback="/home/wheeltec/cartographer_ws/devel/setup.bash")
SCAN_CONVERTER_LAUNCH = Path(
    CONTROL_CONFIG.get('control', 'scan_converter_launch', fallback=str(SCRIPT_DIR / "launch" / "dwc_pointcloud_scan.launch"))
)
CARTOGRAPHER_LAUNCH = Path(
    CONTROL_CONFIG.get('control', 'cartographer_launch', fallback=str(SCRIPT_DIR / "launch" / "dwc_cartographer_2d.launch"))
)
CARTOGRAPHER_CONFIG_DIR = Path(
    CONTROL_CONFIG.get('control', 'cartographer_config_dir', fallback=str(SCRIPT_DIR / "cartographer"))
)
RTK_NAV_LOG_FILE = Path(RTK_CONFIG.get('rtk', 'nav_log_file', fallback="/tmp/devices_web_control_rtk_navigation.log"))
RTK_NTRIP_STATUS_FILE = Path(
    RTK_CONFIG.get('rtk', 'ntrip_status_file', fallback="/tmp/devices_web_control_ntrip_status.json")
)
RTK_NAV_LAUNCH = Path(
    RTK_CONFIG.get('rtk', 'nav_launch', fallback=str(SCRIPT_DIR / "launch" / "dwc_rtk_navigation.launch"))
)
RTK_GPS_TOPIC = RTK_CONFIG.get('rtk', 'gps_topic', fallback="/gps/fix")
RTK_GGA_TOPIC = RTK_CONFIG.get('rtk', 'gga_topic', fallback="/gnss/gpgga")
RTK_IMU_TOPIC = RTK_CONFIG.get('rtk', 'imu_topic', fallback="/imu")
RTK_ODOM_TOPIC = RTK_CONFIG.get('rtk', 'odom_topic', fallback="/odom")
RTK_SCAN_TOPIC = RTK_CONFIG.get('rtk', 'scan_topic', fallback="/scan")
RTK_BASE_FRAME = RTK_CONFIG.get('rtk', 'base_frame', fallback="base_footprint")
RTK_ODOM_FRAME = RTK_CONFIG.get('rtk', 'odom_frame', fallback="odom_combined")
RTK_GPS_FRAME = RTK_CONFIG.get('rtk', 'gps_frame', fallback="navsat_link")
RTK_GPS_OFFSET_X = float(RTK_CONFIG.get('rtk', 'gps_offset_x', fallback="0.0"))
RTK_GPS_OFFSET_Y = float(RTK_CONFIG.get('rtk', 'gps_offset_y', fallback="0.0"))
RTK_GPS_OFFSET_Z = float(RTK_CONFIG.get('rtk', 'gps_offset_z', fallback="0.0"))
RTK_LOSS_GRACE_SEC = float(RTK_CONFIG.get('rtk', 'loss_grace_sec', fallback="1.0"))
RTK_ROUTE_MAX_DISTANCE_M = float(RTK_CONFIG.get('rtk', 'route_max_distance_m', fallback="inf"))
RTK_ROUTE_STRAIGHT_SPACING_M = float(RTK_CONFIG.get('rtk', 'route_straight_spacing_m', fallback="3.0"))
RTK_ROUTE_TURN_SPACING_M = float(RTK_CONFIG.get('rtk', 'route_turn_spacing_m', fallback="1.0"))
RTK_ROUTE_TURN_THRESHOLD_DEG = float(RTK_CONFIG.get('rtk', 'route_turn_threshold_deg', fallback="12.0"))
RTK_ROUTE_TURN_WINDOW_M = float(RTK_CONFIG.get('rtk', 'route_turn_window_m', fallback="0.75"))
RTK_ROUTE_START_SKIP_DISTANCE_M = float(RTK_CONFIG.get('rtk', 'route_start_skip_distance_m', fallback="1.0"))
RTK_ROUTE_MAX_DEVIATION_M = float(RTK_CONFIG.get('rtk', 'route_max_deviation_m', fallback="1.2"))
RTK_ROUTE_DEVIATION_GRACE_SEC = float(RTK_CONFIG.get('rtk', 'route_deviation_grace_sec', fallback="1.0"))
RTK_ROUTE_WAYPOINT_TIMEOUT_SEC = float(RTK_CONFIG.get('rtk', 'route_waypoint_timeout_sec', fallback="45.0"))
RTK_ROUTE_STARTUP_TIMEOUT_SEC = float(RTK_CONFIG.get('rtk', 'route_startup_timeout_sec', fallback="20.0"))
RTK_FROM_LL_TIMEOUT_SEC = float(RTK_CONFIG.get('rtk', 'from_ll_timeout_sec', fallback="12.0"))
RTK_TF_READY_TIMEOUT_SEC = float(RTK_CONFIG.get('rtk', 'tf_ready_timeout_sec', fallback="12.0"))
RTK_TRACKER = RtkHealthTracker(
    RtkThresholds(
        stale_sec=float(RTK_CONFIG.get('rtk', 'fix_stale_sec', fallback="2.0")),
        gga_stale_sec=float(RTK_CONFIG.get('rtk', 'gga_stale_sec', fallback="2.0")),
        min_jump_m=float(RTK_CONFIG.get('rtk', 'min_jump_m', fallback="1.0")),
        max_jump_speed_mps=float(RTK_CONFIG.get('rtk', 'max_jump_speed_mps', fallback="3.0")),
        recovery_fixes=max(1, int(RTK_CONFIG.get('rtk', 'recovery_fixes', fallback="3"))),
    )
)
RTK_ROAD_WORKSPACE_DIR = Path(
    RTK_CONFIG.get('rtk', 'road_workspace_dir', fallback="/home/wheeltec/Dong/DevicesWebControl/rtk_roads")
)
RTK_ROAD_WORKSPACE = RoadWorkspace(
    RTK_ROAD_WORKSPACE_DIR,
    preview_limit=int(RTK_CONFIG.get('rtk', 'road_preview_points', fallback="500")),
    min_record_spacing_m=float(RTK_CONFIG.get('rtk', 'road_record_spacing_m', fallback="1.0")),
    turn_record_spacing_m=float(RTK_CONFIG.get('rtk', 'road_turn_record_spacing_m', fallback="0.5")),
    turn_threshold_deg=float(RTK_CONFIG.get('rtk', 'road_turn_threshold_deg', fallback="12.0")),
    network_spacing_m=float(RTK_CONFIG.get('rtk', 'road_network_spacing_m', fallback="0.25")),
    merge_radius_m=float(RTK_CONFIG.get('rtk', 'road_merge_radius_m', fallback="0.75")),
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("robot_agent")

motion_lock = threading.RLock()
joystick_service = None
joystick_cancel_event = threading.Event()
joystick_cancel_pending = False
navigation_allowed = False
motion_shutdown = False
state_lock = threading.Lock()
last_cmd_time = 0.0
current_v = 0.0
current_w = 0.0
last_output_w = 0.0
last_output_w_time = 0.0
cmd_vel_pub = None
rtk_velocity_guard = None
simple_goal_pub = None
initial_pose_pub = None
cancel_goal_pub = None
global_localization_client = None
nomotion_update_client = None
tf_buffer = None
tf_listener = None
nav_lock = threading.Lock()
nav_process = None
nav_map_name = None
nav_mode = None
nav_pose_lock = threading.Lock()
nav_pose = None
nav_pose_time = 0.0
nav_pose_last_saved = 0.0
localization_lock = threading.Lock()
localization_source = "none"
localization_seeded_at = 0.0
localization_pose_updates = 0
localization_restore_state = "idle"
localization_restore_error = ""
global_localization_active = False
global_localization_started_at = 0.0
nav_goal_lock = threading.Lock()
nav_goal_status = None
nav_goal_status_time = 0.0
nav_goal_sent_time = 0.0
rtk_state_lock = threading.Lock()
rtk_goal_active = False
rtk_safety_tripped = False
rtk_safety_reason = ""
rtk_safety_tripped_at = 0.0
rtk_gga_subscriber = None
from_ll_client = None
rtk_route_executor = None
mapping_lock = threading.Lock()
mapping_process = None
mapping_started_at = 0.0
mapping_paused = False
mapping_error = ""
live_map_lock = threading.Lock()
live_map = None
live_map_time = 0.0
sensor_lock = threading.Lock()
sensor_times = {"odom": 0.0, "scan": 0.0, "scan_raw": 0.0, "point_cloud_raw": 0.0}

GOAL_STATUS_LABELS = {
    GoalStatus.PENDING: "PENDING",
    GoalStatus.ACTIVE: "ACTIVE",
    GoalStatus.PREEMPTED: "PREEMPTED",
    GoalStatus.SUCCEEDED: "SUCCEEDED",
    GoalStatus.ABORTED: "ABORTED",
    GoalStatus.REJECTED: "REJECTED",
    GoalStatus.PREEMPTING: "PREEMPTING",
    GoalStatus.RECALLING: "RECALLING",
    GoalStatus.RECALLED: "RECALLED",
    GoalStatus.LOST: "LOST",
}


def configure_local_ros_network() -> None:
    """Advertise a reachable local address for this single-host vehicle ROS graph."""
    master_uri = os.environ.get("ROS_MASTER_URI", "http://localhost:11311")
    ros_ip = os.environ.get("ROS_IP", "127.0.0.1").strip() or "127.0.0.1"
    os.environ.pop("ROS_HOSTNAME", None)
    os.environ["ROS_IP"] = ros_ip
    log.info(
        "ROS 网络环境 master=%s ROS_IP=%s ROS_HOSTNAME=%s",
        master_uri,
        os.environ.get("ROS_IP", ""),
        os.environ.get("ROS_HOSTNAME", ""),
    )


def load_config(config_path: Path) -> Tuple[str, str]:
    parser = ConfigParser(interpolation=None)
    parser.read(str(config_path), encoding="utf-8")
    server = parser.get("client", "server", fallback="").strip().rstrip("/")
    token = parser.get("client", "token", fallback="").strip()
    if not server:
        raise RuntimeError(f"未在 {config_path} 中配置 server")
    if not token or token == "YOUR_DEVICE_TOKEN_HERE":
        raise RuntimeError(f"未在 {config_path} 中配置有效 token")
    return server, token


def websocket_url(server: str, channel: str) -> str:
    parsed = urllib.parse.urlsplit(server)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError(f"无效的服务器地址: {server}")
    scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit(
        (scheme, parsed.netloc, f"{base_path}/api/agent/ws/{channel}", "", "")
    )


def clamp(value: float, limit: float) -> float:
    return max(-limit, min(limit, value))


def send_cmd_to_motor(v: float, w: float, require_subscriber: bool = True,
                      source: str = "web") -> int:
    # Guard, joystick and output publication share one lock, including zeros.
    with motion_lock:
        if cmd_vel_pub is None:
            raise RuntimeError("ROS /cmd_vel Publisher 尚未初始化")
        subscribers = cmd_vel_pub.get_num_connections()
        if motion_shutdown and (v != 0.0 or w != 0.0):
            return subscribers
        if source == "navigation" and (not navigation_allowed or joystick_cancel_pending):
            return subscribers
        if source not in {"joystick", "stop"} and joystick_service is not None:
            if joystick_service.blocked():
                return subscribers
        if require_subscriber and subscribers <= 0:
            raise RuntimeError("ROS /cmd_vel 没有订阅者，请检查 wheeltec_robot_node 是否运行")
        twist = Twist()
        twist.linear.x = v
        twist.angular.z = w
        cmd_vel_pub.publish(twist)
        logger = log.info if source == "web" else log.debug
        logger("发布 /cmd_vel source=%s v=%.3f w=%.3f subscribers=%s", source, v, w, subscribers)
        return subscribers


def stop_navigation_output() -> None:
    # A cancelled route may not overwrite a joystick command with planner zeros.
    if rtk_velocity_guard is not None:
        rtk_velocity_guard.stop()
    else:
        send_cmd_to_motor(0.0, 0.0, require_subscriber=False, source="navigation")


def remote_motion_blocked() -> bool:
    return joystick_cancel_pending or (joystick_service is not None and joystick_service.blocked())


def joystick_output(result: dict) -> None:
    global navigation_allowed, joystick_cancel_pending, last_cmd_time, current_v, current_w
    global rtk_goal_active
    with motion_lock:
        if result["takeover"]:
            navigation_allowed = False
            joystick_cancel_pending = True
            if rtk_velocity_guard is not None:
                rtk_velocity_guard.stop()
            with rtk_state_lock:
                rtk_goal_active = False
            joystick_cancel_event.set()
            log.info("手柄接管控制%s", "：A 急停" if result["estop"] else "")
        send_cmd_to_motor(result["linear"], result["angular"], require_subscriber=False, source="joystick")
        with state_lock:
            last_cmd_time = 0.0
            current_v, current_w = result["linear"], result["angular"]
        if result["released"]:
            log.info("手柄已停车并释放控制权；导航需重新下发")


def joystick_cancel_loop() -> None:
    global joystick_cancel_pending
    while not rospy.is_shutdown():
        if not joystick_cancel_event.wait(0.2):
            continue
        joystick_cancel_event.clear()
        try:
            if rtk_route_executor is not None:
                rtk_route_executor.stop("手柄接管或急停")
            cancel_navigation_goals()
        except Exception:
            log.exception("手柄接管时取消导航失败；导航速度出口保持关闭")
        finally:
            with motion_lock:
                joystick_cancel_pending = joystick_cancel_event.is_set()



def hard_stop() -> None:
    global current_v, current_w, last_output_w, last_output_w_time
    with motion_lock:
        if joystick_service is not None:
            joystick_service.inhibit()
        with state_lock:
            current_v = current_w = last_output_w = 0.0
            last_output_w_time = time.monotonic()
        if rtk_velocity_guard is not None:
            rtk_velocity_guard.stop()
        if cmd_vel_pub is not None:
            send_cmd_to_motor(0.0, 0.0, require_subscriber=False, source="stop")


def remember_sensor(name: str):
    def callback(_msg) -> None:
        with sensor_lock:
            sensor_times[name] = time.time()
    return callback


def on_live_map(msg: OccupancyGrid) -> None:
    global live_map, live_map_time
    origin = msg.info.origin
    snapshot = {
        "width": int(msg.info.width),
        "height": int(msg.info.height),
        "resolution": float(msg.info.resolution),
        "origin": [
            float(origin.position.x),
            float(origin.position.y),
            quaternion_to_yaw(origin.orientation.z, origin.orientation.w),
        ],
        "data": tuple(msg.data),
    }
    with live_map_lock:
        live_map = snapshot
        live_map_time = time.time()


def quaternion_to_yaw(z: float, w: float) -> float:
    return math.atan2(2.0 * w * z, 1.0 - 2.0 * z * z)


def on_amcl_pose(msg: PoseWithCovarianceStamped) -> None:
    global nav_pose, nav_pose_time, nav_pose_last_saved, localization_pose_updates
    pose = msg.pose.pose
    covariance = list(msg.pose.covariance)
    now = time.time()
    with nav_pose_lock:
        nav_pose = {
            "frame_id": msg.header.frame_id or "map",
            "x": pose.position.x,
            "y": pose.position.y,
            "yaw": quaternion_to_yaw(pose.orientation.z, pose.orientation.w),
            "stamp": msg.header.stamp.to_sec() if msg.header.stamp else time.time(),
            "covarianceX": float(covariance[0]),
            "covarianceY": float(covariance[7]),
            "covarianceYaw": float(covariance[35]),
        }
        nav_pose_time = now
    with localization_lock:
        if localization_source in ("saved", "manual", "global") and now >= localization_seeded_at:
            localization_pose_updates += 1
    status = localization_status()
    if status["valid"] and now - nav_pose_last_saved >= AMCL_POSE_SAVE_INTERVAL_SEC:
        try:
            save_localization_pose(status["pose"], "amcl")
            nav_pose_last_saved = now
        except Exception as exc:
            log.warning("保存 AMCL 位姿失败: %s", exc)


def on_rtk_fix(msg: NavSatFix) -> None:
    covariance = list(msg.position_covariance or [])
    covariance_x = float(covariance[0]) if len(covariance) > 0 and covariance[0] >= 0 else None
    covariance_y = float(covariance[4]) if len(covariance) > 4 and covariance[4] >= 0 else None
    try:
        RTK_TRACKER.update_fix(
            msg.latitude,
            msg.longitude,
            msg.altitude,
            covariance_x,
            covariance_y,
            int(msg.status.status),
        )
        health = RTK_TRACKER.snapshot()
        RTK_ROAD_WORKSPACE.add_fix(
            msg.longitude,
            msg.latitude,
            msg.altitude,
            int(msg.status.status),
            covariance_x,
            covariance_y,
            health,
        )
    except (TypeError, ValueError) as exc:
        log.warning("忽略非法 G70 定位数据: %s", exc)


def on_rtk_gga(msg) -> None:
    for field in ("gps_qual", "quality", "fix_quality"):
        if hasattr(msg, field):
            try:
                RTK_TRACKER.update_gga(int(getattr(msg, field)))
            except (TypeError, ValueError):
                log.warning("G70 GGA 质量字段不是整数: %r", getattr(msg, field))
            return
    log.error("%s 消息类型 %s 缺少 gps_qual 字段", RTK_GGA_TOPIC, type(msg).__name__)


def subscribe_rtk_gga_when_available() -> None:
    """Discover the vendor GGA message at runtime without hard-coding its package."""
    global rtk_gga_subscriber
    while not rospy.is_shutdown() and rtk_gga_subscriber is None:
        try:
            import rostopic

            message_class, resolved_topic, _ = rostopic.get_topic_class(RTK_GGA_TOPIC, blocking=False)
            if message_class is not None:
                rtk_gga_subscriber = rospy.Subscriber(
                    resolved_topic or RTK_GGA_TOPIC,
                    message_class,
                    on_rtk_gga,
                    queue_size=1,
                )
                log.info("已订阅 G70 RTK 质量话题 %s (%s)", resolved_topic, message_class.__name__)
                return
        except Exception as exc:
            log.warning("发现 G70 GGA 话题失败，将重试: %s", exc)
        time.sleep(2.0)


def status_stamp_to_sec(status) -> float:
    try:
        return status.goal_id.stamp.to_sec()
    except Exception:
        return 0.0


def remember_move_base_status(status, source: str) -> None:
    global nav_goal_status, nav_goal_status_time, rtk_goal_active
    with nav_goal_lock:
        sent_time = nav_goal_sent_time
        stamp = status_stamp_to_sec(status)
        if sent_time > 0 and stamp > 0 and stamp < sent_time - 1.0:
            return
        now = time.time()
        nav_goal_status = {
            "source": source,
            "status": int(status.status),
            "label": GOAL_STATUS_LABELS.get(int(status.status), str(status.status)),
            "text": status.text or "",
            "goalId": status.goal_id.id or "",
            "stamp": stamp,
            "updatedAt": now,
            "sentAt": sent_time,
        }
        nav_goal_status_time = now
    if int(status.status) in (
        GoalStatus.PREEMPTED,
        GoalStatus.SUCCEEDED,
        GoalStatus.ABORTED,
        GoalStatus.REJECTED,
        GoalStatus.RECALLED,
        GoalStatus.LOST,
    ):
        with rtk_state_lock:
            rtk_goal_active = False


def on_move_base_status(msg: GoalStatusArray) -> None:
    if not msg.status_list:
        return
    status = max(msg.status_list, key=status_stamp_to_sec)
    remember_move_base_status(status, "status")


def on_move_base_result(msg) -> None:
    remember_move_base_status(msg.status, "result")


def clear_navigation_pose() -> None:
    global nav_pose, nav_pose_time, nav_pose_last_saved
    with nav_pose_lock:
        nav_pose = None
        nav_pose_time = 0.0
        nav_pose_last_saved = 0.0


def clear_navigation_goal_status() -> None:
    global nav_goal_status, nav_goal_status_time, nav_goal_sent_time
    with nav_goal_lock:
        nav_goal_status = None
        nav_goal_status_time = 0.0
        nav_goal_sent_time = 0.0


def current_navigation_pose() -> dict:
    with nav_pose_lock:
        if nav_pose is None:
            return {}
        amcl_pose = dict(nav_pose)
        amcl_age = max(0.0, time.time() - nav_pose_time)
    if tf_buffer is not None:
        for child_frame in ("base_footprint", "base_link"):
            try:
                transform = tf_buffer.lookup_transform(
                    "map", child_frame, rospy.Time(0), rospy.Duration(0.05)
                )
            except (
                tf2_ros.LookupException,
                tf2_ros.ConnectivityException,
                tf2_ros.ExtrapolationException,
            ):
                continue
            translation = transform.transform.translation
            rotation = transform.transform.rotation
            stamp = transform.header.stamp.to_sec()
            return {
                **amcl_pose,
                "frame_id": transform.header.frame_id or "map",
                "child_frame_id": child_frame,
                "x": float(translation.x),
                "y": float(translation.y),
                "yaw": quaternion_to_yaw(rotation.z, rotation.w),
                "stamp": stamp,
                "age": max(0.0, time.time() - stamp) if stamp > 0 else 0.0,
                "amclPoseAge": amcl_age,
            }
    amcl_pose["age"] = amcl_age
    amcl_pose["amclPoseAge"] = amcl_age
    return amcl_pose


def localization_pose_path(map_name: str) -> Path:
    yaml_path = resolve_map_yaml(map_name)
    return yaml_path.with_suffix(".amcl_pose.json")


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def save_localization_pose(pose: dict, source: str, map_name: str = "") -> dict:
    selected_map = map_name
    if not selected_map:
        with nav_lock:
            selected_map = nav_map_name or ""
    if not selected_map:
        raise RuntimeError("当前没有启用的导航地图")
    values = [float(pose.get(key)) for key in ("x", "y", "yaw")]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("定位位姿必须是有限数值")
    record = {
        "mapName": selected_map,
        "x": values[0],
        "y": values[1],
        "yaw": values[2],
        "covarianceX": float(pose.get("covarianceX", 0.25)),
        "covarianceY": float(pose.get("covarianceY", 0.25)),
        "covarianceYaw": float(pose.get("covarianceYaw", 0.0685)),
        "source": source,
        "updatedAt": time.time(),
    }
    write_json_atomic(localization_pose_path(selected_map), record)
    return record


def load_localization_pose(map_name: str) -> dict:
    path = localization_pose_path(map_name)
    if not path.exists():
        return {}
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("mapName") != map_name:
        raise ValueError("保存的定位位姿与当前地图不匹配")
    values = [float(record.get(key)) for key in ("x", "y", "yaw")]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("保存的定位位姿包含非法数值")
    return record


def localization_status() -> dict:
    pose = current_navigation_pose()
    age = pose.get("age", -1.0)
    covariance_valid = bool(pose) and all((
        pose.get("covarianceX", float("inf")) <= AMCL_MAX_COVARIANCE_X,
        pose.get("covarianceY", float("inf")) <= AMCL_MAX_COVARIANCE_Y,
        pose.get("covarianceYaw", float("inf")) <= AMCL_MAX_COVARIANCE_YAW,
    ))
    valid = bool(pose) and 0.0 <= age <= AMCL_POSE_STALE_SEC and covariance_valid
    if not pose:
        last_error = "尚未收到 /amcl_pose"
    elif age > AMCL_POSE_STALE_SEC:
        last_error = "AMCL 位姿已超时"
    elif not covariance_valid:
        last_error = "AMCL 协方差过大，定位尚未收敛"
    else:
        last_error = ""
    with localization_lock:
        source = localization_source
        seeded_at = localization_seeded_at
        pose_updates = localization_pose_updates
        restore_state = localization_restore_state
        restore_error = localization_restore_error
        global_active = global_localization_active
        global_started = global_localization_started_at
    has_reference = source in ("saved", "manual", "global")
    settled = has_reference and time.time() - seeded_at >= AMCL_SETTLE_SEC and pose_updates >= 1
    valid = bool(valid and has_reference and settled)
    if not has_reference:
        last_error = "尚未提供该地图的初始位姿"
    elif not settled:
        last_error = "正在等待雷达匹配稳定"
    return {
        "valid": valid,
        "pose": pose,
        "source": source,
        "poseUpdates": pose_updates,
        "restoreState": restore_state,
        "restoreError": restore_error,
        "lastError": last_error,
        "thresholds": {
            "poseAge": AMCL_POSE_STALE_SEC,
            "covarianceX": AMCL_MAX_COVARIANCE_X,
            "covarianceY": AMCL_MAX_COVARIANCE_Y,
            "covarianceYaw": AMCL_MAX_COVARIANCE_YAW,
            "settleSeconds": AMCL_SETTLE_SEC,
        },
        "globalLocalization": {
            "active": global_active,
            "converged": bool(global_active and valid),
            "elapsedSeconds": max(0.0, time.time() - global_started) if global_active else None,
        },
    }


def current_mapping_pose() -> dict:
    if tf_buffer is None:
        return {}
    for child_frame in ("base_footprint", "base_link"):
        try:
            transform = tf_buffer.lookup_transform(
                "map", child_frame, rospy.Time(0), rospy.Duration(0.05)
            )
        except (
            tf2_ros.LookupException,
            tf2_ros.ConnectivityException,
            tf2_ros.ExtrapolationException,
        ):
            continue
        translation = transform.transform.translation
        rotation = transform.transform.rotation
        return {
            "frame_id": transform.header.frame_id or "map",
            "child_frame_id": child_frame,
            "x": float(translation.x),
            "y": float(translation.y),
            "yaw": quaternion_to_yaw(rotation.z, rotation.w),
        }
    return {}


def current_navigation_goal_status() -> dict:
    with nav_goal_lock:
        if nav_goal_status is None:
            return {}
        status = dict(nav_goal_status)
        status["age"] = max(0.0, time.time() - nav_goal_status_time)
        return status


def path_is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def parse_map_yaml(path: Path) -> dict:
    data = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            items = [item.strip() for item in value[1:-1].split(",") if item.strip()]
            parsed = []
            for item in items:
                try:
                    parsed.append(float(item))
                except ValueError:
                    parsed.append(item)
            data[key] = parsed
            continue
        try:
            data[key] = float(value)
            continue
        except ValueError:
            data[key] = value.strip("\"'")
    return data


def resolve_map_yaml(map_name: str) -> Path:
    if not map_name or "/" in map_name or "\\" in map_name:
        raise ValueError("地图名称非法")
    path = (SLAM_MAP_DIR / map_name).resolve()
    if path.suffix.lower() != ".yaml" or not path_is_relative_to(path, SLAM_MAP_DIR):
        raise ValueError("地图必须是 slam_map 目录中的 yaml 文件")
    if not path.exists():
        raise FileNotFoundError(f"地图不存在: {map_name}")
    return path


def map_summary(path: Path) -> dict:
    meta = parse_map_yaml(path)
    image_value = str(meta.get("image", "")).strip()
    image_path = Path(image_value)
    if not image_path.is_absolute():
        image_path = path.parent / image_path
    image_path = image_path.resolve()
    return {
        "name": path.name,
        "path": str(path),
        "image": str(image_path),
        "resolution": meta.get("resolution"),
        "origin": meta.get("origin", [0.0, 0.0, 0.0]),
        "imageExists": image_path.exists(),
    }


def list_navigation_maps() -> list:
    if not SLAM_MAP_DIR.exists():
        return []
    maps = []
    for path in sorted(SLAM_MAP_DIR.glob("*.yaml")):
        try:
            maps.append(map_summary(path))
        except Exception as exc:
            maps.append({"name": path.name, "path": str(path), "error": str(exc)})
    return maps


def read_pgm(path: Path) -> Tuple[int, int, int, bytes]:
    data = path.read_bytes()
    index = 0

    def next_token() -> bytes:
        nonlocal index
        while index < len(data):
            byte = data[index]
            if byte == 35:
                while index < len(data) and data[index] not in (10, 13):
                    index += 1
            elif chr(byte).isspace():
                index += 1
            else:
                break
        start = index
        while index < len(data) and not chr(data[index]).isspace():
            index += 1
        return data[start:index]

    magic = next_token()
    if magic != b"P5":
        raise ValueError("仅支持 P5 PGM 地图")
    width = int(next_token())
    height = int(next_token())
    max_value = int(next_token())
    while index < len(data) and chr(data[index]).isspace():
        index += 1
    if max_value > 255:
        raise ValueError("暂不支持 16-bit PGM 地图")
    pixels = data[index:index + width * height]
    if len(pixels) != width * height:
        raise ValueError("PGM 像素数据长度异常")
    return width, height, max_value, pixels


def downsample_gray8(width: int, height: int, pixels: bytes, max_size: int) -> Tuple[int, int, int, bytes]:
    stride = max(1, math.ceil(max(width, height) / max(1, max_size)))
    preview_width = math.ceil(width / stride)
    preview_height = math.ceil(height / stride)
    sampled = bytearray(preview_width * preview_height)
    out_index = 0
    for y in range(0, height, stride):
        row_offset = y * width
        for x in range(0, width, stride):
            sampled[out_index] = pixels[row_offset + x]
            out_index += 1
    return preview_width, preview_height, stride, bytes(sampled)


def navigation_map_preview(map_name: str) -> dict:
    yaml_path = resolve_map_yaml(map_name)
    summary = map_summary(yaml_path)
    image_path = Path(summary["image"])
    if not path_is_relative_to(image_path, SLAM_MAP_DIR):
        raise ValueError("地图 image 必须位于 slam_map 目录内")
    width, height, max_value, pixels = read_pgm(image_path)
    preview_width, preview_height, stride, preview_pixels = downsample_gray8(
        width,
        height,
        pixels,
        NAV_PREVIEW_MAX_SIZE,
    )
    return {
        "type": "nav_map_preview",
        "ok": True,
        **summary,
        "width": width,
        "height": height,
        "previewWidth": preview_width,
        "previewHeight": preview_height,
        "previewScale": stride,
        "maxValue": max_value,
        "encoding": "gray8",
        "data": base64.b64encode(preview_pixels).decode("ascii"),
    }


def mapping_process_running() -> bool:
    with mapping_lock:
        proc = mapping_process
    return proc is not None and proc.poll() is None


def sensor_age(name: str) -> float:
    with sensor_lock:
        stamp = sensor_times.get(name, 0.0)
    return max(0.0, time.time() - stamp) if stamp else -1.0


def mapping_sensor_status() -> dict:
    ages = {name: sensor_age(name) for name in sensor_times}
    lidar_candidates = [ages[name] for name in ("scan", "scan_raw", "point_cloud_raw") if ages[name] >= 0]
    ages["lidar"] = min(lidar_candidates) if lidar_candidates else -1.0
    return ages


def mapping_status_response(ok: bool = True, error: str = "") -> dict:
    with mapping_lock:
        proc = mapping_process
        started_at = mapping_started_at
        paused = mapping_paused
        remembered_error = mapping_error
    running = proc is not None and proc.poll() is None
    with live_map_lock:
        map_available = live_map is not None
        map_age = max(0.0, time.time() - live_map_time) if live_map_time else -1.0
    mode = "mapping_paused" if running and paused else "mapping" if running else "idle"
    return {
        "type": "map_status",
        "ok": ok,
        "mode": mode,
        "running": running,
        "paused": bool(running and paused),
        "pid": proc.pid if proc is not None and running else None,
        "elapsed": max(0, int(time.time() - started_at)) if running and started_at else 0,
        "mapAvailable": map_available and running,
        "mapAge": map_age if running else -1.0,
        "algorithm": MAPPING_ALGORITHM,
        "pose": current_mapping_pose() if running else {},
        "sensors": mapping_sensor_status(),
        "logFile": str(MAPPING_LOG_FILE),
        "error": error or remembered_error,
        "ts": int(time.time()),
    }


def mapping_preflight() -> None:
    if cmd_vel_pub is None or cmd_vel_pub.get_num_connections() <= 0:
        raise RuntimeError("底盘 /cmd_vel 无订阅者，请先恢复 turn_on_wheeltec_robot.service")
    sensors = mapping_sensor_status()
    if sensors["odom"] < 0 or sensors["odom"] > 2.0:
        raise RuntimeError("/odom 数据不可用或已超时，暂不能开始建图")
    mapping_sources = [sensors[name] for name in ("scan", "point_cloud_raw") if sensors[name] >= 0]
    if not mapping_sources or min(mapping_sources) > 2.0:
        raise RuntimeError("建图所需的 /point_cloud_raw 或 /scan 数据不可用，暂不能开始建图")


def stop_mapping_process() -> None:
    global mapping_process, mapping_started_at, mapping_paused
    hard_stop()
    with mapping_lock:
        proc = mapping_process
        mapping_process = None
        mapping_started_at = 0.0
        mapping_paused = False
    if proc is not None and proc.poll() is None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
    with live_map_lock:
        global live_map, live_map_time
        live_map = None
        live_map_time = 0.0


def start_mapping_process() -> dict:
    global mapping_process, mapping_started_at, mapping_paused, mapping_error
    mapping_preflight()
    hard_stop()
    stop_navigation_process()
    if mapping_process_running():
        stop_mapping_process()
    with live_map_lock:
        global live_map, live_map_time
        live_map = None
        live_map_time = 0.0
    MAPPING_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(MAPPING_LOG_FILE, "ab", buffering=0)
    command = (
        f"source {sh_quote(ROS_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(LIDAR_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(WHEELTEC_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(CARTOGRAPHER_SETUP)} 2>/dev/null || true; "
        "export ROS_MASTER_URI=${ROS_MASTER_URI:-http://localhost:11311}; "
        "export ROS_IP=${ROS_IP:-127.0.0.1}; unset ROS_HOSTNAME; "
        "trap 'kill 0' INT TERM EXIT; "
        f"roslaunch {sh_quote(str(SCAN_CONVERTER_LAUNCH))} scan_topic:=/scan & "
        "converter_pid=$!; "
        "sleep 1; "
        f"roslaunch {sh_quote(str(CARTOGRAPHER_LAUNCH))} "
        f"configuration_directory:={sh_quote(str(CARTOGRAPHER_CONFIG_DIR))} & "
        "mapper_pid=$!; wait $mapper_pid"
    )
    proc = subprocess.Popen(
        ["/bin/bash", "-lc", command],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,
        close_fds=True,
    )
    log_file.close()
    with mapping_lock:
        mapping_process = proc
        mapping_started_at = time.time()
        mapping_paused = False
        mapping_error = ""
    time.sleep(1.2)
    if proc.poll() is not None:
        with mapping_lock:
            mapping_error = "建图进程启动后立即退出，请查看日志"
        return mapping_status_response(False)
    return mapping_status_response(True)


def pause_mapping() -> dict:
    global mapping_paused
    if not mapping_process_running():
        return mapping_status_response(False, "当前没有运行中的建图任务")
    hard_stop()
    with mapping_lock:
        mapping_paused = True
    return mapping_status_response(True)


def live_mapping_preview() -> dict:
    if not mapping_process_running():
        raise RuntimeError("当前没有运行中的建图任务")
    with live_map_lock:
        snapshot = dict(live_map) if live_map is not None else None
        age = max(0.0, time.time() - live_map_time) if live_map_time else -1.0
    if not snapshot:
        raise RuntimeError("尚未收到 /map 数据，请稍候")
    width = snapshot["width"]
    height = snapshot["height"]
    occupancy = snapshot["data"]
    pixels = bytearray(width * height)
    output_index = 0
    for y in range(height - 1, -1, -1):
        row_offset = y * width
        for x in range(width):
            value = occupancy[row_offset + x]
            pixels[output_index] = 205 if value < 0 else max(0, min(254, 254 - round(value * 2.54)))
            output_index += 1
    preview_width, preview_height, stride, preview_pixels = downsample_gray8(
        width, height, bytes(pixels), MAPPING_PREVIEW_MAX_SIZE
    )
    return {
        "type": "map_live_preview",
        "ok": True,
        "width": width,
        "height": height,
        "previewWidth": preview_width,
        "previewHeight": preview_height,
        "previewScale": stride,
        "resolution": snapshot["resolution"],
        "origin": snapshot["origin"],
        "encoding": "gray8",
        "maxValue": 255,
        "age": age,
        "pose": current_mapping_pose(),
        "data": base64.b64encode(preview_pixels).decode("ascii"),
    }


def safe_map_stem(display_name: str) -> str:
    name = display_name.strip()
    if name.lower().endswith(".yaml"):
        name = name[:-5]
    if not name or len(name) > 64 or name in (".", ".."):
        raise ValueError("地图名称长度应为 1 到 64 个字符")
    if any(char in name for char in "/\\\0"):
        raise ValueError("地图名称不能包含路径分隔符")
    if any(ord(char) < 32 for char in name):
        raise ValueError("地图名称包含非法控制字符")
    target = (SLAM_MAP_DIR / name).resolve()
    if not path_is_relative_to(target, SLAM_MAP_DIR):
        raise ValueError("地图名称非法")
    return name


def save_mapping_map(display_name: str) -> dict:
    if not mapping_process_running():
        raise RuntimeError("当前没有运行中的建图任务")
    with live_map_lock:
        if live_map is None:
            raise RuntimeError("尚未收到 /map 数据，不能保存")
    hard_stop()
    mapping_pose = current_mapping_pose()
    stem = safe_map_stem(display_name)
    SLAM_MAP_DIR.mkdir(parents=True, exist_ok=True)
    prefix = (SLAM_MAP_DIR / stem).resolve()
    yaml_path = prefix.with_suffix(".yaml")
    pgm_path = prefix.with_suffix(".pgm")
    if yaml_path.exists() or pgm_path.exists():
        raise FileExistsError(f"地图已存在: {stem}")
    command = (
        f"source {sh_quote(ROS_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(WHEELTEC_SETUP)} 2>/dev/null || true; "
        "export ROS_MASTER_URI=${ROS_MASTER_URI:-http://localhost:11311}; "
        "export ROS_IP=${ROS_IP:-127.0.0.1}; unset ROS_HOSTNAME; "
        f"rosrun map_server map_saver -f {sh_quote(str(prefix))} map:=/map"
    )
    result = subprocess.run(["/bin/bash", "-lc", command], capture_output=True, text=True, timeout=20)
    if result.returncode != 0 or not yaml_path.exists() or not pgm_path.exists():
        raise RuntimeError((result.stderr or result.stdout or "map_saver 保存失败").strip())
    summary = map_summary(yaml_path)
    if mapping_pose:
        save_localization_pose(mapping_pose, "mapping", yaml_path.name)
        summary["initialPoseSaved"] = True
    else:
        summary["initialPoseSaved"] = False
    stop_mapping_process()
    return summary


def delete_navigation_map(map_name: str) -> dict:
    yaml_path = resolve_map_yaml(map_name)
    with nav_lock:
        if nav_process is not None and nav_process.poll() is None and nav_map_name == yaml_path.name:
            raise RuntimeError("该地图正在导航中，不能删除")
    summary = map_summary(yaml_path)
    image_path = Path(summary["image"])
    yaml_path.unlink()
    if image_path.exists() and path_is_relative_to(image_path, SLAM_MAP_DIR):
        image_path.unlink()
    pose_path = yaml_path.with_suffix(".amcl_pose.json")
    if pose_path.exists():
        pose_path.unlink()
    return {"name": map_name}


def navigation_status_response(ok: bool = True, error: str = "") -> dict:
    with nav_lock:
        proc = nav_process
        map_name = nav_map_name
        mode = nav_mode
    running = proc is not None and proc.poll() is None
    code = None if proc is None or running else proc.poll()
    localization = localization_status()
    return {
        "type": "nav_status",
        "ok": ok,
        "running": running,
        "pid": proc.pid if proc is not None else None,
        "returncode": code,
        "mapName": map_name,
        "mode": mode,
        "pose": localization["pose"] if running else {},
        "localization": localization,
        "goalStatus": current_navigation_goal_status(),
        "logFile": str(NAV_LOG_FILE),
        "error": error,
        "ts": int(time.time()),
    }


def current_rtk_local_pose() -> dict:
    if tf_buffer is None:
        return {}
    for child_frame in (RTK_BASE_FRAME, "base_link"):
        try:
            transform = tf_buffer.lookup_transform(
                "map", child_frame, rospy.Time(0), rospy.Duration(0.05)
            )
        except (
            tf2_ros.LookupException,
            tf2_ros.ConnectivityException,
            tf2_ros.ExtrapolationException,
        ):
            continue
        translation = transform.transform.translation
        rotation = transform.transform.rotation
        stamp = transform.header.stamp.to_sec()
        return {
            "frame_id": transform.header.frame_id or "map",
            "child_frame_id": child_frame,
            "x": float(translation.x),
            "y": float(translation.y),
            "yaw": quaternion_to_yaw(rotation.z, rotation.w),
            "stamp": stamp,
            "age": max(0.0, time.time() - stamp) if stamp > 0 else 0.0,
        }
    return {}


def rtk_provider_status() -> dict:
    mode = RTK_CONFIG.get('rtk', 'correction_mode', fallback="external_dtu")
    credentials_configured = all(
        RTK_CONFIG.get("rtk", name, fallback=None)
        for name in ("ntrip_host", "ntrip_port", "ntrip_username", "ntrip_password")
    )
    runtime = {}
    if mode == "ntrip_client":
        try:
            value = json.loads(RTK_NTRIP_STATUS_FILE.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                runtime = {
                    key: value.get(key)
                    for key in (
                        "connected",
                        "bytesReceived",
                        "lastCorrectionAgeSec",
                        "ggaAgeSec",
                        "ggaFresh",
                        "lastError",
                        "serialDevice",
                        "mountpoint",
                        "updatedAt",
                    )
                    if key in value
                }
        except (OSError, ValueError, TypeError):
            runtime = {}
    return {
        "provider": RTK_CONFIG.get('rtk', 'provider', fallback="qianxun_findcm"),
        "correctionMode": mode,
        "credentialsConfigured": credentials_configured if mode == "ntrip_client" else None,
        "credentialsLocation": "vehicle_only",
        "runtime": runtime,
    }


def rtk_navigation_status_response(ok: bool = True, error: str = "") -> dict:
    with nav_lock:
        proc = nav_process
        mode = nav_mode
    with rtk_state_lock:
        safety = {
            "tripped": rtk_safety_tripped,
            "reason": rtk_safety_reason,
            "trippedAt": rtk_safety_tripped_at or None,
            "goalActive": rtk_goal_active,
            "lossGraceSec": RTK_LOSS_GRACE_SEC,
        }
    running = mode == "rtk" and proc is not None and proc.poll() is None
    return {
        "type": "rtk_nav_status",
        "ok": ok,
        "running": running,
        "mode": mode,
        "pid": proc.pid if running else None,
        "returncode": None if proc is None or proc.poll() is None else proc.poll(),
        "rtk": RTK_TRACKER.snapshot(),
        "pose": current_rtk_local_pose() if running else {},
        "goalStatus": current_navigation_goal_status(),
        "safety": safety,
        "heading": heading_status(),
        "provider": rtk_provider_status(),
        "roadSurvey": RTK_ROAD_WORKSPACE.status(),
        "routeExecution": (
            rtk_route_executor.status()
            if rtk_route_executor is not None
            else RtkRouteExecutor._idle_state()
        ),
        "routeLimits": {
            "maxDistanceM": RTK_ROUTE_MAX_DISTANCE_M if math.isfinite(RTK_ROUTE_MAX_DISTANCE_M) else None,
            "straightSpacingM": RTK_ROUTE_STRAIGHT_SPACING_M,
            "turnSpacingM": RTK_ROUTE_TURN_SPACING_M,
            "turnThresholdDeg": RTK_ROUTE_TURN_THRESHOLD_DEG,
            "maxDeviationM": RTK_ROUTE_MAX_DEVIATION_M,
            "deviationGraceSec": RTK_ROUTE_DEVIATION_GRACE_SEC,
            "controller": "teb_ackermann",
            "intermediateYawRequired": False,
            "waypointTimeoutSec": RTK_ROUTE_WAYPOINT_TIMEOUT_SEC,
            "fromLlTimeoutSec": RTK_FROM_LL_TIMEOUT_SEC,
            "tfReadyTimeoutSec": RTK_TF_READY_TIMEOUT_SEC,
        },
        "topics": {
            "gps": RTK_GPS_TOPIC,
            "gga": RTK_GGA_TOPIC,
            "imu": RTK_IMU_TOPIC,
            "odom": RTK_ODOM_TOPIC,
            "scan": RTK_SCAN_TOPIC,
        },
        "logFile": str(RTK_NAV_LOG_FILE),
        "error": error,
        "ts": int(time.time()),
    }


def rtk_road_status_response(ok: bool = True, error: str = "") -> dict:
    return {
        "type": "rtk_road_status",
        "ok": ok,
        "survey": RTK_ROAD_WORKSPACE.status(),
        "error": error,
        "ts": int(time.time()),
    }


def cancel_navigation_goals() -> None:
    if rtk_velocity_guard is not None:
        rtk_velocity_guard.stop()
    if cancel_goal_pub is None:
        return
    cancel_goal_pub.publish(GoalID())


def request_nomotion_update_after_settle() -> None:
    time.sleep(AMCL_SETTLE_SEC + 0.2)
    if nomotion_update_client is None or rospy.is_shutdown():
        return
    try:
        rospy.wait_for_service("/request_nomotion_update", timeout=1.0)
        nomotion_update_client()
    except Exception as exc:
        log.warning("请求 AMCL 静止更新失败: %s", exc)


def publish_initial_pose(x: float, y: float, yaw: float, source: str = "manual") -> dict:
    global localization_source, localization_seeded_at, localization_pose_updates
    global localization_restore_state, localization_restore_error
    if initial_pose_pub is None:
        raise RuntimeError("ROS /initialpose Publisher 尚未初始化")
    values = [float(x), float(y), float(yaw)]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("初始位姿必须是有限数值")
    with nav_lock:
        running = nav_process is not None and nav_process.poll() is None
    if not running:
        raise RuntimeError("请先启动导航地图，再设置 AMCL 初始位姿")
    hard_stop()
    cancel_navigation_goals()
    clear_navigation_pose()
    with localization_lock:
        localization_source = source
        localization_seeded_at = time.time()
        localization_pose_updates = 0
        localization_restore_state = "published" if source == "saved" else "manual"
        localization_restore_error = ""
    pose = PoseWithCovarianceStamped()
    pose.header.frame_id = "map"
    pose.pose.pose.position.x = values[0]
    pose.pose.pose.position.y = values[1]
    pose.pose.pose.orientation.z = math.sin(values[2] / 2.0)
    pose.pose.pose.orientation.w = math.cos(values[2] / 2.0)
    pose.pose.covariance[0] = 0.25
    pose.pose.covariance[7] = 0.25
    pose.pose.covariance[35] = 0.0685
    for _ in range(3):
        pose.header.stamp = rospy.Time.now()
        initial_pose_pub.publish(pose)
        time.sleep(0.08)
    threading.Thread(
        target=request_nomotion_update_after_settle,
        name="amcl-nomotion-update",
        daemon=True,
    ).start()
    return {
        "accepted": True,
        "source": source,
        "x": values[0],
        "y": values[1],
        "yaw": values[2],
        "subscribers": initial_pose_pub.get_num_connections(),
    }


def restore_initial_pose_when_ready(map_name: str) -> None:
    global localization_restore_state, localization_restore_error
    try:
        record = load_localization_pose(map_name)
        if not record:
            with localization_lock:
                localization_restore_state = "missing"
                localization_restore_error = "没有该地图的历史可信位姿"
            return
        deadline = time.time() + 15.0
        while time.time() < deadline and not rospy.is_shutdown():
            with nav_lock:
                current_map = nav_map_name
                running = nav_process is not None and nav_process.poll() is None
            if not running or current_map != map_name:
                return
            if initial_pose_pub is not None and initial_pose_pub.get_num_connections() > 0:
                publish_initial_pose(record["x"], record["y"], record["yaw"], "saved")
                log.info("已为地图 %s 自动恢复 AMCL 初始位姿", map_name)
                return
            time.sleep(0.25)
        raise RuntimeError("等待 AMCL /initialpose 订阅者超时")
    except Exception as exc:
        with localization_lock:
            localization_restore_state = "failed"
            localization_restore_error = str(exc)
        log.warning("自动恢复 AMCL 位姿失败: %s", exc)


def start_global_localization() -> dict:
    global global_localization_active, global_localization_started_at
    global localization_source, localization_seeded_at, localization_pose_updates
    with nav_lock:
        running = nav_process is not None and nav_process.poll() is None
    if not running:
        raise RuntimeError("请先启动导航地图，再进行全局定位")
    if global_localization_client is None:
        raise RuntimeError("AMCL /global_localization 服务尚未初始化")
    hard_stop()
    cancel_navigation_goals()
    clear_navigation_pose()
    rospy.wait_for_service("/global_localization", timeout=5.0)
    global_localization_client()
    with localization_lock:
        global_localization_active = True
        global_localization_started_at = time.time()
        localization_source = "global"
        localization_seeded_at = global_localization_started_at
        localization_pose_updates = 0
    return localization_status()


def finish_global_localization() -> dict:
    global global_localization_active
    hard_stop()
    cancel_navigation_goals()
    with localization_lock:
        global_localization_active = False
    return localization_status()


def stop_navigation_process() -> None:
    global nav_process, nav_map_name, nav_mode, global_localization_active
    global localization_source, localization_seeded_at, localization_pose_updates
    global rtk_goal_active
    if rtk_route_executor is not None:
        rtk_route_executor.stop("RTK导航进程已停止")
    hard_stop()
    cancel_navigation_goals()
    clear_navigation_pose()
    clear_navigation_goal_status()
    with nav_lock:
        proc = nav_process
        nav_process = None
        nav_map_name = None
        nav_mode = None
    with rtk_state_lock:
        rtk_goal_active = False
    with localization_lock:
        global_localization_active = False
        localization_source = "none"
        localization_seeded_at = 0.0
        localization_pose_updates = 0
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGINT)
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except ProcessLookupError:
        pass


def start_navigation_process(map_name: str) -> dict:
    global nav_process, nav_map_name, nav_mode, localization_source, localization_seeded_at
    global localization_pose_updates
    global localization_restore_state, localization_restore_error
    if mapping_process_running():
        raise RuntimeError("建图任务仍在运行，请先保存或放弃本次建图")
    yaml_path = resolve_map_yaml(map_name)
    with nav_lock:
        current = nav_process
    if current is not None and current.poll() is None:
        stop_navigation_process()
    clear_navigation_pose()
    clear_navigation_goal_status()
    if cmd_vel_pub is not None and cmd_vel_pub.get_num_connections() <= 0:
        raise RuntimeError("底盘 /cmd_vel 无订阅者，请先恢复 turn_on_wheeltec_robot.service")
    NAV_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(NAV_LOG_FILE, "ab", buffering=0)
    command = (
        f"source {sh_quote(ROS_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(LIDAR_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(WHEELTEC_SETUP)} 2>/dev/null || true; "
        "export ROS_MASTER_URI=${ROS_MASTER_URI:-http://localhost:11311}; "
        "export ROS_IP=${ROS_IP:-127.0.0.1}; unset ROS_HOSTNAME; "
        "trap 'kill 0' INT TERM EXIT; "
        f"roslaunch {sh_quote(str(SCAN_CONVERTER_LAUNCH))} scan_topic:=/scan & "
        "converter_pid=$!; "
        "sleep 1; "
        f"roslaunch {sh_quote(str(SCRIPT_DIR / 'launch' / 'dwc_map_navigation.launch'))} "
        f"map_file:={sh_quote(str(yaml_path))} & "
        "navigation_pid=$!; wait $navigation_pid"
    )
    proc = subprocess.Popen(
        ["/bin/bash", "-lc", command],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,
        close_fds=True,
    )
    with nav_lock:
        nav_process = proc
        nav_map_name = yaml_path.name
        nav_mode = "map"
    with localization_lock:
        localization_source = "none"
        localization_seeded_at = 0.0
        localization_pose_updates = 0
        localization_restore_state = "pending"
        localization_restore_error = ""
    time.sleep(0.8)
    if proc.poll() is not None:
        return navigation_status_response(False, "navigation.launch 启动后立即退出，请查看日志")
    threading.Thread(
        target=restore_initial_pose_when_ready,
        args=(yaml_path.name,),
        name="amcl-auto-restore",
        daemon=True,
    ).start()
    return navigation_status_response(True)


def start_rtk_navigation_process() -> dict:
    global nav_process, nav_map_name, nav_mode
    global rtk_goal_active, rtk_safety_tripped, rtk_safety_reason, rtk_safety_tripped_at
    if mapping_process_running():
        raise RuntimeError("建图任务仍在运行，请先保存或放弃本次建图")
    require_heading()
    if not RTK_NAV_LAUNCH.is_file():
        raise RuntimeError(f"RTK launch 文件不存在: {RTK_NAV_LAUNCH}")
    with nav_lock:
        current = nav_process
    if current is not None and current.poll() is None:
        stop_navigation_process()
    if cmd_vel_pub is not None and cmd_vel_pub.get_num_connections() <= 0:
        raise RuntimeError("底盘 /cmd_vel 无订阅者，请先恢复 turn_on_wheeltec_robot.service")

    clear_navigation_goal_status()
    RTK_NAV_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(RTK_NAV_LOG_FILE, "ab", buffering=0)
    command = (
        f"source {sh_quote(ROS_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(LIDAR_SETUP)} 2>/dev/null || true; "
        f"source {sh_quote(WHEELTEC_SETUP)} 2>/dev/null || true; "
        "export ROS_MASTER_URI=${ROS_MASTER_URI:-http://localhost:11311}; "
        "export ROS_IP=${ROS_IP:-127.0.0.1}; unset ROS_HOSTNAME; "
        "trap 'kill 0' INT TERM EXIT; "
        f"roslaunch {sh_quote(str(SCAN_CONVERTER_LAUNCH))} scan_topic:={sh_quote(RTK_SCAN_TOPIC)} & "
        "converter_pid=$!; sleep 1; "
        f"roslaunch {sh_quote(str(RTK_NAV_LAUNCH))} "
        f"gps_topic:={sh_quote(RTK_GPS_TOPIC)} "
        f"imu_topic:={sh_quote(ALIGNED_TOPIC)} "
        f"odom_topic:={sh_quote(RTK_ODOM_TOPIC)} "
        f"scan_topic:={sh_quote(RTK_SCAN_TOPIC)} "
        f"base_frame:={sh_quote(RTK_BASE_FRAME)} "
        f"odom_frame:={sh_quote(RTK_ODOM_FRAME)} "
        f"gps_frame:={sh_quote(RTK_GPS_FRAME)} "
        f"gps_offset_x:={RTK_GPS_OFFSET_X:.6f} "
        f"gps_offset_y:={RTK_GPS_OFFSET_Y:.6f} "
        f"gps_offset_z:={RTK_GPS_OFFSET_Z:.6f} & "
        "navigation_pid=$!; wait $navigation_pid"
    )
    proc = subprocess.Popen(
        ["/bin/bash", "-lc", command],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,
        close_fds=True,
    )
    with nav_lock:
        nav_process = proc
        nav_map_name = None
        nav_mode = "rtk"
    with rtk_state_lock:
        rtk_goal_active = False
        rtk_safety_tripped = False
        rtk_safety_reason = ""
        rtk_safety_tripped_at = 0.0
    time.sleep(0.8)
    if proc.poll() is not None:
        return rtk_navigation_status_response(False, "RTK 导航启动后立即退出，请查看日志")
    return rtk_navigation_status_response(True)


def sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def publish_navigation_goal(x: float, y: float, yaw: float) -> int:
    global nav_goal_status, nav_goal_status_time, nav_goal_sent_time
    if simple_goal_pub is None:
        raise RuntimeError("ROS /move_base_simple/goal Publisher 尚未初始化")
    localization = localization_status()
    if not localization["valid"]:
        raise RuntimeError(
            "AMCL 定位未就绪: " + (localization["lastError"] or "请先完成定位")
        )
    if localization["globalLocalization"]["active"]:
        raise RuntimeError("AMCL 全局定位正在进行，请先确认收敛并结束定位")
    with nav_goal_lock:
        nav_goal_sent_time = time.time()
        nav_goal_status = None
        nav_goal_status_time = 0.0
    pose = PoseStamped()
    pose.header.frame_id = "map"
    pose.header.stamp = rospy.Time.now()
    pose.pose.position.x = x
    pose.pose.position.y = y
    pose.pose.position.z = 0.0
    pose.pose.orientation.z = math.sin(yaw / 2.0)
    pose.pose.orientation.w = math.cos(yaw / 2.0)
    with motion_lock:
        if not navigation_allowed or remote_motion_blocked():
            raise RuntimeError("手柄已接管或导航已取消，请重新下发导航指令")
        simple_goal_pub.publish(pose)
    subscribers = simple_goal_pub.get_num_connections()
    log.info(
        "发布 /move_base_simple/goal x=%.3f y=%.3f yaw=%.3f subscribers=%s",
        x,
        y,
        yaw,
        subscribers,
    )
    return subscribers


def wgs84_to_map(longitude: float, latitude: float, altitude: float = 0.0) -> Tuple[float, float]:
    if from_ll_client is None or FromLLRequest is None or GeoPoint is None:
        raise RuntimeError("robot_localization /fromLL 服务类型不可用，请安装 robot_localization 与 geographic_msgs")
    request = FromLLRequest()
    request.ll_point = GeoPoint(latitude=latitude, longitude=longitude, altitude=altitude)
    deadline = time.time() + max(1.0, RTK_FROM_LL_TIMEOUT_SEC)
    last_error = "服务尚未响应"
    while time.time() < deadline and not rospy.is_shutdown():
        remaining = max(0.1, deadline - time.time())
        try:
            rospy.wait_for_service("/fromLL", timeout=min(1.0, remaining))
            response = from_ll_client(request)
            map_x = float(response.map_point.x)
            map_y = float(response.map_point.y)
            if math.isfinite(map_x) and math.isfinite(map_y):
                return map_x, map_y
            last_error = "服务返回了非有限坐标"
        except (rospy.ROSException, rospy.ServiceException) as exc:
            last_error = str(exc).strip() or exc.__class__.__name__
        if time.time() < deadline:
            time.sleep(0.25)
    raise RuntimeError(
        "等待 robot_localization /fromLL 坐标转换就绪超时: " + last_error
    )


def publish_rtk_navigation_goal(longitude: float, latitude: float, yaw: float) -> dict:
    global last_cmd_time
    global nav_goal_status, nav_goal_status_time, nav_goal_sent_time
    global rtk_goal_active, rtk_safety_tripped, rtk_safety_reason, rtk_safety_tripped_at
    values = (float(longitude), float(latitude), float(yaw))
    if not all(math.isfinite(value) for value in values):
        raise ValueError("RTK 目标必须是有限数值")
    if not (-180.0 <= values[0] <= 180.0 and -90.0 <= values[1] <= 90.0):
        raise ValueError("RTK 目标经纬度超出合法范围")
    with nav_lock:
        running = nav_mode == "rtk" and nav_process is not None and nav_process.poll() is None
    if not running:
        raise RuntimeError("请先启动 RTK 导航模式")
    health = RTK_TRACKER.snapshot()
    if not health["valid"]:
        raise RuntimeError("RTK 定位未就绪: " + health["lastError"])
    if simple_goal_pub is None:
        raise RuntimeError("ROS /move_base_simple/goal Publisher 尚未初始化")

    map_x, map_y = wgs84_to_map(values[0], values[1])
    pose = PoseStamped()
    pose.header.frame_id = "map"
    pose.header.stamp = rospy.Time.now()
    pose.pose.position.x = map_x
    pose.pose.position.y = map_y
    pose.pose.orientation.z = math.sin(values[2] / 2.0)
    pose.pose.orientation.w = math.cos(values[2] / 2.0)
    with nav_goal_lock:
        nav_goal_sent_time = time.time()
        nav_goal_status = None
        nav_goal_status_time = 0.0
    with rtk_state_lock:
        rtk_goal_active = True
        rtk_safety_tripped = False
        rtk_safety_reason = ""
        rtk_safety_tripped_at = 0.0
    subscribers = simple_goal_pub.get_num_connections()
    if subscribers <= 0:
        with rtk_state_lock:
            rtk_goal_active = False
        raise RuntimeError("ROS /move_base_simple/goal 没有订阅者，请检查 RTK move_base")
    if rtk_velocity_guard is None:
        raise RuntimeError("RTK velocity guard is not initialized")
    # Clear an old manual watchdog before granting automatic control.
    with state_lock:
        last_cmd_time = 0.0
    rtk_velocity_guard.arm()
    try:
        with motion_lock:
            if not navigation_allowed or remote_motion_blocked():
                raise RuntimeError("手柄已接管或导航已取消，请重新下发导航指令")
            simple_goal_pub.publish(pose)
    except Exception:
        rtk_velocity_guard.stop()
        raise
    log.info(
        "发布 RTK 目标 WGS84=(%.8f, %.8f) map=(%.3f, %.3f) yaw=%.3f",
        values[0], values[1], map_x, map_y, values[2],
    )
    return {
        "longitude": values[0],
        "latitude": values[1],
        "yaw": values[2],
        "mapX": map_x,
        "mapY": map_y,
        "subscribers": subscribers,
    }


def wait_for_rtk_navigation_ready() -> None:
    deadline = time.time() + max(1.0, RTK_ROUTE_STARTUP_TIMEOUT_SEC)
    while time.time() < deadline and not rospy.is_shutdown():
        with nav_lock:
            running = nav_mode == "rtk" and nav_process is not None and nav_process.poll() is None
        subscribers = simple_goal_pub.get_num_connections() if simple_goal_pub is not None else 0
        if running and subscribers > 0:
            return
        time.sleep(0.25)
    raise RuntimeError("等待RTK move_base目标订阅者超时")


def wait_for_rtk_tf_ready() -> None:
    if tf_buffer is None:
        raise RuntimeError("ROS TF Buffer 尚未初始化")
    deadline = time.time() + max(1.0, RTK_TF_READY_TIMEOUT_SEC)
    consecutive = 0
    last_error = "TF 尚未发布"
    while time.time() < deadline and not rospy.is_shutdown():
        try:
            requested_at = rospy.Time.now()
            tf_buffer.lookup_transform(
                RTK_ODOM_FRAME, "map", requested_at, rospy.Duration(0.25)
            )
            tf_buffer.lookup_transform(
                "map", RTK_BASE_FRAME, requested_at, rospy.Duration(0.25)
            )
            consecutive += 1
            if consecutive >= 3:
                return
        except (
            tf2_ros.LookupException,
            tf2_ros.ConnectivityException,
            tf2_ros.ExtrapolationException,
        ) as exc:
            consecutive = 0
            last_error = str(exc).strip() or exc.__class__.__name__
        time.sleep(0.1)
    raise RuntimeError("等待 RTK map/odom TF 链就绪超时: " + last_error)


def start_rtk_route_execution(command: dict) -> dict:
    if rtk_route_executor is None:
        raise RuntimeError("RTK路线执行器尚未初始化")
    current_execution = rtk_route_executor.status()
    if current_execution.get("active"):
        raise RuntimeError("已有自动驾驶路线正在执行")
    health = RTK_TRACKER.snapshot()
    if not health.get("valid"):
        raise RuntimeError("RTK定位未就绪: " + str(health.get("lastError") or "等待Fixed"))
    with nav_lock:
        running = nav_mode == "rtk" and nav_process is not None and nav_process.poll() is None
    if not running:
        start_response = start_rtk_navigation_process()
        if not start_response.get("ok"):
            raise RuntimeError(str(start_response.get("error") or "RTK导航进程启动失败"))
    wait_for_rtk_navigation_ready()
    health = RTK_TRACKER.snapshot()
    if not health.get("valid"):
        raise RuntimeError("RTK定位在导航启动期间失效: " + str(health.get("lastError") or "等待Fixed"))
    position = health.get("position") or {}
    plan = RTK_ROAD_WORKSPACE.plan(
        str(command.get("networkId", "")),
        float(position.get("longitude")),
        float(position.get("latitude")),
        float(command.get("goalLongitude")),
        float(command.get("goalLatitude")),
        float(command.get("maxSnapM", 5.0)),
    )
    distance_m = float(plan.get("distanceM") or 0.0)
    if distance_m <= 0.0:
        raise RuntimeError("规划路线长度为0，无需启动自动驾驶")
    if math.isfinite(RTK_ROUTE_MAX_DISTANCE_M) and distance_m > RTK_ROUTE_MAX_DISTANCE_M:
        raise RuntimeError(
            "规划路线 %.1f 米，超过当前安全上限 %.1f 米，请重新选择较近目标"
            % (distance_m, RTK_ROUTE_MAX_DISTANCE_M)
        )
    current_map_x, current_map_y = wgs84_to_map(
        float(position.get("longitude")),
        float(position.get("latitude")),
        float(position.get("altitude") or 0.0),
    )
    log.info(
        "RTK /fromLL 已就绪，当前位置 map=(%.3f, %.3f)，开始执行 %.1f 米路线",
        current_map_x,
        current_map_y,
        distance_m,
    )
    wait_for_rtk_tf_ready()
    log.info("RTK TF 链 map -> %s -> %s 已就绪", RTK_ODOM_FRAME, RTK_BASE_FRAME)
    rtk_route_executor.start(plan)
    return rtk_navigation_status_response(True)


def rtk_safety_loop() -> None:
    global rtk_goal_active, rtk_safety_tripped, rtk_safety_reason, rtk_safety_tripped_at
    invalid_since = None
    while not rospy.is_shutdown():
        time.sleep(0.1)
        with nav_lock:
            running = nav_mode == "rtk" and nav_process is not None and nav_process.poll() is None
        with rtk_state_lock:
            goal_active = rtk_goal_active
        if not running or not goal_active:
            invalid_since = None
            continue
        health = RTK_TRACKER.snapshot()
        if health["valid"]:
            invalid_since = None
            continue
        if invalid_since is None:
            invalid_since = time.time()
            continue
        if time.time() - invalid_since < RTK_LOSS_GRACE_SEC:
            continue
        reason = health["lastError"] or "RTK 定位失效"
        log.error("RTK 安全停车: %s", reason)
        cancel_navigation_goals()
        hard_stop()
        with rtk_state_lock:
            rtk_goal_active = False
            rtk_safety_tripped = True
            rtk_safety_reason = reason
            rtk_safety_tripped_at = time.time()
        if rtk_route_executor is not None and rtk_route_executor.status().get("active"):
            rtk_route_executor.emergency_stop(reason)
        invalid_since = None


def watchdog_loop() -> None:
    global last_cmd_time
    while not rospy.is_shutdown():
        time.sleep(0.05)
        if joystick_service is not None:
            joystick_service.check_watchdog()
        if rtk_velocity_guard is not None:
            rtk_velocity_guard.check_timeout()
        should_stop = False
        with state_lock:
            if last_cmd_time > 0 and time.time() - last_cmd_time > CMD_TIMEOUT_SEC:
                last_cmd_time = 0.0
                should_stop = True
        if should_stop:
            log.warning("控制指令超时，执行停车")
            hard_stop()


def execute_command(command: dict) -> dict:
    global navigation_allowed
    kind = command.get("type")
    if kind == "joystick_status":
        return {"type": "joystick_status", "ok": True,
                "joystick": joystick_service.snapshot() if joystick_service is not None else None}
    if kind == "cmd_vel":
        with motion_lock:
            if remote_motion_blocked():
                return {"type": "ack", "ok": False, "error": "手柄正在控制或急停，远程驾驶暂不可用"}
            navigation_allowed = False
            return _execute_command(command)
    if kind in {"stop", "power_off", "nav_stop", "rtk_nav_stop", "rtk_route_stop"}:
        with motion_lock:
            navigation_allowed = False
            if joystick_service is not None:
                joystick_service.inhibit()
        return _execute_command(command)
    if kind in {"nav_start", "nav_goal", "rtk_nav_start", "rtk_nav_goal",
                "rtk_route_start", "rtk_route_resume", "nav_global_localization"}:
        with motion_lock:
            if remote_motion_blocked():
                return {"type": "ack", "ok": False, "error": "手柄正在控制或急停，导航暂不可用"}
            navigation_allowed = True
    return _execute_command(command)


def _execute_command(command: dict) -> dict:
    global current_v, current_w, last_cmd_time, mapping_paused, last_output_w, last_output_w_time
    command_type = command.get("type")
    now = int(time.time())
    if command_type == "camera_ptz":
        try:
            from camera_onvif import camera_from_config
            payload = camera_from_config().move(
                command.get("action", "status"), continuous=bool(command.get("continuous", False)),
                control_id=command.get("control_id"), sequence=int(command.get("sequence", 0)),
            )
            return {"type": "ack", "ok": True, **payload, "ts": now}
        except Exception as exc:
            return {"type": "ack", "ok": False, "error": str(exc), "ts": now}
    if command_type == "webrtc_depth_start":
        try:
            from camera_webrtc import start_depth_webrtc
            return start_depth_webrtc()
        except Exception as exc:
            return {"type": "webrtc_offer", "ok": False, "error": str(exc), "ts": now}
    if command_type == "webrtc_depth_answer":
        try:
            from camera_webrtc import submit_depth_webrtc_answer
            return submit_depth_webrtc_answer(str(command.get("sdp", "")))
        except Exception as exc:
            return {"type": "webrtc_answer_applied", "ok": False, "error": str(exc), "ts": now}
    if command_type == "webrtc_depth_stop":
        try:
            from camera_webrtc import stop_depth_webrtc
            return stop_depth_webrtc()
        except Exception as exc:
            return {"type": "webrtc_stopped", "ok": False, "error": str(exc), "ts": now}
    if command_type == "ping":
        return {
            "type": "pong",
            "ok": True,
            "subscribers": cmd_vel_pub.get_num_connections() if cmd_vel_pub is not None else 0,
            "ts": now,
        }
    if command_type == "recognition_status":
        try:
            return {"type": "recognition_status", "ok": True, **recognition_runtime_status(), "ts": now}
        except Exception as exc:
            return {"type": "recognition_status", "ok": False, "error": str(exc), "ts": now}
    if command_type == "recognition_control":
        try:
            payload = control_dai_inference(bool(command.get("enabled")))
            return {"type": "recognition_status", "ok": True, **payload, "ts": now}
        except Exception as exc:
            return {"type": "recognition_status", "ok": False, "error": str(exc), "ts": now}
    if command_type == "stop":
        with state_lock:
            last_cmd_time = 0.0
        hard_stop()
        return {
            "type": "ack",
            "ok": True,
            "subscribers": cmd_vel_pub.get_num_connections() if cmd_vel_pub is not None else 0,
            "ts": now,
        }
    if command_type == "power_off":
        if command.get("confirm") != "POWER_OFF":
            return {"type": "ack", "ok": False, "error": "关机指令缺少确认标记", "ts": now}
        with state_lock:
            last_cmd_time = 0.0
        hard_stop()
        try:
            stop_navigation_process()
        except Exception as exc:
            log.warning("关机前停止导航失败: %s", exc)
        try:
            result = subprocess.run(
                ["sudo", "-n", POWER_OFF_SCRIPT],
                capture_output=True, text=True, timeout=10,
            )
        except Exception as exc:
            return {"type": "ack", "ok": False, "error": f"关机脚本执行失败: {exc}", "ts": now}
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-300:]
            return {"type": "ack", "ok": False, "error": f"关机脚本执行失败: {detail or result.returncode}", "ts": now}
        log.warning("收到平台关机指令，%s 秒后关机", POWER_OFF_DELAY_SECONDS)
        return {"type": "ack", "ok": True, "power_off_in": POWER_OFF_DELAY_SECONDS, "ts": now}
    if command_type == "cmd_vel":
        if rtk_velocity_guard is not None:
            with rtk_velocity_guard.lock:
                if rtk_velocity_guard.enabled:
                    rtk_velocity_guard.stop()
        try:
            linear = clamp(float(command.get("v", 0.0)), MAX_LINEAR)
            angular = clamp(float(command.get("w", 0.0)), MAX_ANGULAR)
        except (TypeError, ValueError) as exc:
            return {"type": "ack", "ok": False, "error": str(exc), "ts": now}
        # Manual control can arrive with discrete left/right steps. Slew-limit
        # angular velocity so the Ackermann steering servo does not snap sides.
        if linear != 0.0 or angular != 0.0:
            now_mono = time.monotonic()
            elapsed = now_mono - last_output_w_time if last_output_w_time else 0.1
            max_delta = MANUAL_MAX_ANGULAR_RATE * max(0.01, min(elapsed, 0.25))
            angular = max(last_output_w - max_delta, min(last_output_w + max_delta, angular))
            last_output_w = angular
            last_output_w_time = now_mono
        subscriber_count = send_cmd_to_motor(linear, angular)
        with state_lock:
            last_cmd_time = time.time()
            current_v = linear
            current_w = angular
        if mapping_process_running() and (linear != 0.0 or angular != 0.0):
            with mapping_lock:
                mapping_paused = False
        return {
            "type": "ack",
            "ok": True,
            "v": linear,
            "w": angular,
            "subscribers": subscriber_count,
            "ts": now,
        }
    if command_type == "nav_maps":
        return {
            "type": "nav_maps",
            "ok": True,
            "mapDir": str(SLAM_MAP_DIR),
            "maps": list_navigation_maps(),
            "ts": now,
        }
    if command_type == "nav_map_preview":
        try:
            return navigation_map_preview(str(command.get("mapName", "")))
        except Exception as exc:
            return {"type": "nav_map_preview", "ok": False, "error": str(exc), "ts": now}
    if command_type == "nav_start":
        try:
            return start_navigation_process(str(command.get("mapName", "")))
        except Exception as exc:
            return navigation_status_response(False, str(exc))
    if command_type == "nav_stop":
        try:
            hard_stop()
            stop_navigation_process()
            return navigation_status_response(True)
        except Exception as exc:
            return navigation_status_response(False, str(exc))
    if command_type == "nav_status":
        return navigation_status_response(True)
    if command_type == "nav_initial_pose":
        try:
            result = publish_initial_pose(
                float(command.get("x")),
                float(command.get("y")),
                float(command.get("yaw", 0.0)),
                "manual",
            )
            return {"type": "localization_status", "ok": True, "result": result,
                    "localization": localization_status(), "ts": now}
        except Exception as exc:
            return {"type": "localization_status", "ok": False, "error": str(exc), "ts": now}
    if command_type == "nav_global_localization":
        try:
            return {"type": "localization_status", "ok": True,
                    "localization": start_global_localization(), "ts": now}
        except Exception as exc:
            return {"type": "localization_status", "ok": False, "error": str(exc), "ts": now}
    if command_type == "nav_global_localization_stop":
        try:
            return {"type": "localization_status", "ok": True,
                    "localization": finish_global_localization(), "ts": now}
        except Exception as exc:
            return {"type": "localization_status", "ok": False, "error": str(exc), "ts": now}
    if command_type == "nav_goal":
        try:
            x = float(command.get("x", 0.0))
            y = float(command.get("y", 0.0))
            yaw = float(command.get("yaw", 0.0))
        except (TypeError, ValueError) as exc:
            return {"type": "ack", "ok": False, "error": str(exc), "ts": now}
        try:
            subscriber_count = publish_navigation_goal(x, y, yaw)
        except Exception as exc:
            return {"type": "ack", "ok": False, "error": str(exc), "ts": now}
        if subscriber_count <= 0:
            return {
                "type": "ack",
                "ok": False,
                "error": "ROS /move_base_simple/goal 没有订阅者，请先启动 navigation.launch",
                "subscribers": subscriber_count,
                "ts": now,
            }
        return {
            "type": "ack",
            "ok": True,
            "topic": "/move_base_simple/goal",
            "frame_id": "map",
            "x": x,
            "y": y,
            "yaw": yaw,
            "subscribers": subscriber_count,
            "ts": now,
        }
    if command_type == "rtk_road_status":
        return rtk_road_status_response(True)
    if command_type == "rtk_road_start":
        try:
            return {
                "type": "rtk_road_status",
                "ok": True,
                "survey": RTK_ROAD_WORKSPACE.start(
                    str(command.get("name", "")), RTK_TRACKER.snapshot()
                ),
                "ts": now,
            }
        except Exception as exc:
            return rtk_road_status_response(False, str(exc))
    if command_type == "rtk_road_pause":
        try:
            return {
                "type": "rtk_road_status", "ok": True,
                "survey": RTK_ROAD_WORKSPACE.pause(), "ts": now,
            }
        except Exception as exc:
            return rtk_road_status_response(False, str(exc))
    if command_type == "rtk_road_resume":
        try:
            return {
                "type": "rtk_road_status", "ok": True,
                "survey": RTK_ROAD_WORKSPACE.resume(RTK_TRACKER.snapshot()), "ts": now,
            }
        except Exception as exc:
            return rtk_road_status_response(False, str(exc))
    if command_type == "rtk_road_stop":
        try:
            return {
                "type": "rtk_road_saved", "ok": True,
                "track": RTK_ROAD_WORKSPACE.stop(),
                "survey": RTK_ROAD_WORKSPACE.status(), "ts": now,
            }
        except Exception as exc:
            return {"type": "rtk_road_saved", "ok": False, "error": str(exc), "ts": now}
    if command_type == "rtk_road_discard":
        try:
            return {
                "type": "rtk_road_status", "ok": True,
                "survey": RTK_ROAD_WORKSPACE.discard(), "ts": now,
            }
        except Exception as exc:
            return rtk_road_status_response(False, str(exc))
    if command_type == "rtk_road_tracks":
        return {
            "type": "rtk_road_tracks", "ok": True,
            "tracks": RTK_ROAD_WORKSPACE.list_tracks(), "ts": now,
        }
    if command_type == "rtk_road_track":
        try:
            return {
                "type": "rtk_road_track", "ok": True,
                "track": RTK_ROAD_WORKSPACE.get_track(str(command.get("trackId", ""))),
                "ts": now,
            }
        except Exception as exc:
            return {"type": "rtk_road_track", "ok": False, "error": str(exc), "ts": now}
    if command_type == "rtk_road_network_build":
        try:
            return {
                "type": "rtk_road_network", "ok": True,
                "network": RTK_ROAD_WORKSPACE.build_network(
                    str(command.get("name", "")), list(command.get("trackIds") or [])
                ),
                "ts": now,
            }
        except Exception as exc:
            return {"type": "rtk_road_network", "ok": False, "error": str(exc), "ts": now}
    if command_type == "rtk_road_networks":
        return {
            "type": "rtk_road_networks", "ok": True,
            "networks": RTK_ROAD_WORKSPACE.list_networks(), "ts": now,
        }
    if command_type == "rtk_road_network":
        try:
            return {
                "type": "rtk_road_network", "ok": True,
                "network": RTK_ROAD_WORKSPACE.get_network(str(command.get("networkId", ""))),
                "ts": now,
            }
        except Exception as exc:
            return {"type": "rtk_road_network", "ok": False, "error": str(exc), "ts": now}
    if command_type == "rtk_road_plan":
        try:
            health = RTK_TRACKER.snapshot()
            if not health.get("valid"):
                raise RuntimeError("RTK 定位未就绪: " + str(health.get("lastError") or "等待 Fixed"))
            position = health.get("position") or {}
            return {
                "type": "rtk_road_plan", "ok": True,
                "plan": RTK_ROAD_WORKSPACE.plan(
                    str(command.get("networkId", "")),
                    float(position.get("longitude")),
                    float(position.get("latitude")),
                    float(command.get("goalLongitude")),
                    float(command.get("goalLatitude")),
                    float(command.get("maxSnapM", 5.0)),
                ),
                "ts": now,
            }
        except Exception as exc:
            return {"type": "rtk_road_plan", "ok": False, "error": str(exc), "ts": now}
    if command_type == "rtk_route_start":
        try:
            return start_rtk_route_execution(command)
        except Exception as exc:
            return rtk_navigation_status_response(False, str(exc))
    if command_type == "rtk_route_pause":
        try:
            rtk_route_executor.pause()
            return rtk_navigation_status_response(True)
        except Exception as exc:
            return rtk_navigation_status_response(False, str(exc))
    if command_type == "rtk_route_resume":
        try:
            health = RTK_TRACKER.snapshot()
            if not health.get("valid"):
                raise RuntimeError("RTK定位未就绪: " + str(health.get("lastError") or "等待Fixed"))
            rtk_route_executor.resume()
            return rtk_navigation_status_response(True)
        except Exception as exc:
            return rtk_navigation_status_response(False, str(exc))
    if command_type == "rtk_route_stop":
        try:
            rtk_route_executor.stop("人工紧急停车")
            return rtk_navigation_status_response(True)
        except Exception as exc:
            return rtk_navigation_status_response(False, str(exc))
    if command_type == "rtk_nav_start":
        try:
            return start_rtk_navigation_process()
        except Exception as exc:
            return rtk_navigation_status_response(False, str(exc))
    if command_type == "rtk_nav_stop":
        try:
            stop_navigation_process()
            return rtk_navigation_status_response(True)
        except Exception as exc:
            return rtk_navigation_status_response(False, str(exc))
    if command_type == "rtk_nav_status":
        return rtk_navigation_status_response(True)
    if command_type == "rtk_nav_goal":
        try:
            result = publish_rtk_navigation_goal(
                float(command.get("longitude")),
                float(command.get("latitude")),
                float(command.get("yaw", 0.0)),
            )
            return {"type": "rtk_nav_ack", "ok": True, "goal": result, "ts": now}
        except Exception as exc:
            return {"type": "rtk_nav_ack", "ok": False, "error": str(exc), "ts": now}
    if command_type == "map_status":
        return mapping_status_response(True)
    if command_type == "map_start":
        try:
            return start_mapping_process()
        except Exception as exc:
            return mapping_status_response(False, str(exc))
    if command_type == "map_pause":
        try:
            return pause_mapping()
        except Exception as exc:
            return mapping_status_response(False, str(exc))
    if command_type == "map_discard":
        try:
            stop_mapping_process()
            return mapping_status_response(True)
        except Exception as exc:
            return mapping_status_response(False, str(exc))
    if command_type == "map_live_preview":
        try:
            return live_mapping_preview()
        except Exception as exc:
            return {"type": "map_live_preview", "ok": False, "error": str(exc), "ts": now}
    if command_type == "map_save":
        try:
            saved_map = save_mapping_map(str(command.get("mapName", "")))
            return {"type": "map_saved", "ok": True, "map": saved_map, "ts": now}
        except Exception as exc:
            return {"type": "map_saved", "ok": False, "error": str(exc), "ts": now}
    if command_type == "map_delete":
        try:
            deleted_map = delete_navigation_map(str(command.get("mapName", "")))
            return {"type": "map_deleted", "ok": True, "map": deleted_map, "ts": now}
        except Exception as exc:
            return {"type": "map_deleted", "ok": False, "error": str(exc), "ts": now}
    return {"type": "ack", "ok": False, "error": "unknown_type", "ts": now}


def fetch_local_detections() -> dict:
    request = urllib.request.Request(
        LOCAL_DETECTIONS_URL,
        headers={"Accept": "application/json", "Connection": "close"},
    )
    with urllib.request.urlopen(request, timeout=1.5) as response:
        payload = json.loads(response.read().decode("utf-8") or "{}")
    if not isinstance(payload, dict):
        return {}
    return payload


def control_local_detections(enabled: bool) -> dict:
    body = json.dumps({"enabled": bool(enabled)}).encode("utf-8")
    request = urllib.request.Request(
        LOCAL_DETECTION_CONTROL_URL,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json", "Connection": "close"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=3.0) as response:
        payload = json.loads(response.read().decode("utf-8") or "{}")
    return payload if isinstance(payload, dict) else {}


def _dai_ssh_command(*remote_args, timeout=None) -> subprocess.CompletedProcess:
    if not DAI_SSH_HOST or not DAI_SSH_USER:
        raise RuntimeError("dai SSH 目标未配置")
    command = [
        "ssh",
        "-T",
        "-p",
        str(DAI_SSH_PORT),
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={max(2, int(DAI_SSH_TIMEOUT_SEC))}",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=1",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "LogLevel=ERROR",
    ]
    if DAI_SSH_IDENTITY_FILE:
        command.extend(["-i", DAI_SSH_IDENTITY_FILE, "-o", "IdentitiesOnly=yes"])
    command.append(f"{DAI_SSH_USER}@{DAI_SSH_HOST}")
    command.extend(remote_args)
    run_timeout = max(4.0, DAI_SSH_TIMEOUT_SEC + 2.0) if timeout is None else max(4.0, float(timeout))
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=run_timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("车端未安装 ssh 客户端") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("连接 dai SSH 超时") from exc


def _validate_dai_service_name() -> str:
    if not DAI_SERVICE_NAME or not all(
        char.isalnum() or char in "_.@:-" for char in DAI_SERVICE_NAME
    ):
        raise RuntimeError("dai systemd 服务名非法")
    return DAI_SERVICE_NAME


def _parse_systemctl_show(output: str) -> dict:
    return parse_systemctl_show(output)


def _dai_service_state() -> dict:
    service_name = _validate_dai_service_name()
    args = (
        "systemctl",
        "show",
        service_name,
        "--no-pager",
        "-p",
        "MainPID",
        "-p",
        "ActiveState",
        "-p",
        "SubState",
        "-p",
        "UnitFileState",
    )
    result = _dai_ssh_command(*args)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "systemctl show 失败").strip()
        raise RuntimeError(f"dai 服务状态读取失败: {detail}")
    return _parse_systemctl_show(result.stdout)


def _dai_systemctl(action: str) -> dict:
    if action not in {"start", "disable", "stop"}:
        raise RuntimeError(f"不允许的 dai systemctl 操作: {action}")
    service_name = _validate_dai_service_name()
    ssh_timeout = DAI_START_TIMEOUT_SEC + 8.0 if action in {"start", "stop", "disable"} else None
    result = _dai_ssh_command("sudo", "-n", "systemctl", action, service_name, timeout=ssh_timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "systemctl 操作失败").strip()
        raise RuntimeError(
            f"dai 服务 {action} 失败: {detail}; "
            "请在 dai 上为该服务配置车端 SSH key 与受限免密 sudo"
        )
    return _dai_service_state()


def _dai_http_status() -> dict:
    request = urllib.request.Request(
        DAI_HTTP_STATUS_URL,
        headers={"Accept": "application/json", "Connection": "close"},
    )
    with urllib.request.urlopen(request, timeout=3.0) as response:
        payload = json.loads(response.read().decode("utf-8") or "{}")
    return payload if isinstance(payload, dict) else {}


def _dai_runtime_status() -> dict:
    service = _dai_service_state()
    detector = {}
    detector_error = ""
    try:
        detector = _dai_http_status()
    except Exception as exc:
        detector_error = str(exc)
    active = service["active_state"] == "active"
    pid = service["main_pid"]
    gpu_ready = gpu_ready_from_payload(
        {"active": active, "main_pid": pid, "active_state": service["active_state"]},
        detector,
    )
    return {
        "service": {
            "name": DAI_SERVICE_NAME,
            "active": active,
            "active_state": service["active_state"],
            "sub_state": service["sub_state"],
            "unit_file_state": service["unit_file_state"],
            "main_pid": pid,
        },
        "detector": detector,
        "detector_error": detector_error,
        "online": bool(active and not detector_error),
        "gpu_ready": gpu_ready,
        "gpu_released": bool(not active and pid == 0),
        "ready": gpu_ready,
        "pid": pid,
        "state": service["active_state"],
        "boot_enabled": service["unit_file_state"] == "enabled",
    }


def _wait_dai_runtime(enabled: bool) -> dict:
    deadline = time.monotonic() + max(5.0, DAI_START_TIMEOUT_SEC if enabled else 12.0)
    last_status = None
    while time.monotonic() < deadline:
        try:
            last_status = _dai_runtime_status()
            service = last_status["service"]
            if enabled:
                if (
                    service["active"]
                    and service["main_pid"] > 0
                    and last_status["gpu_ready"]
                ):
                    return last_status
            elif last_status["gpu_released"]:
                return last_status
        except Exception as exc:
            last_status = {"error": str(exc)}
        time.sleep(0.8)
    if last_status:
        raise RuntimeError(f"dai 服务未达到预期状态: {json.dumps(last_status, ensure_ascii=False)}")
    raise RuntimeError("dai 服务状态检查超时")


def recognition_runtime_status() -> dict:
    local = fetch_local_detections()
    runtime = _dai_runtime_status()
    runtime["sender"] = local.get("detector") if isinstance(local.get("detector"), dict) else {}
    runtime["detections"] = local.get("detections") or []
    runtime["video_preserved"] = True
    return runtime


def control_dai_inference(enabled: bool) -> dict:
    with DAI_SERVICE_LOCK:
        if enabled:
            try:
                _dai_systemctl("start")
                runtime = _wait_dai_runtime(True)
            except Exception:
                try:
                    _dai_systemctl("disable")
                    _dai_systemctl("stop")
                except Exception:
                    pass
                raise
            try:
                sender = control_local_detections(True)
            except Exception:
                try:
                    control_local_detections(False)
                except Exception:
                    pass
                try:
                    _dai_systemctl("disable")
                    _dai_systemctl("stop")
                except Exception:
                    pass
                raise
            runtime["sender"] = sender
            runtime["enabled"] = True
            runtime["video_preserved"] = True
            return runtime

        sender_error = ""
        try:
            sender = control_local_detections(False)
        except Exception as exc:
            sender = {}
            sender_error = str(exc)
        _dai_systemctl("disable")
        _dai_systemctl("stop")
        runtime = _wait_dai_runtime(False)
        runtime["sender"] = sender
        runtime["enabled"] = False
        runtime["video_preserved"] = True
        if sender_error:
            runtime["sender_error"] = sender_error
        return runtime


async def control_session(url: str, token: str) -> None:
    headers = {"X-Device-Token": token}
    async with websockets.connect(
        url,
        extra_headers=headers,
        timeout=WEBSOCKET_OPEN_TIMEOUT_SEC,
        ping_interval=WEBSOCKET_PING_INTERVAL_SEC,
        ping_timeout=WEBSOCKET_PING_TIMEOUT_SEC,
        close_timeout=1,
        max_size=1024 * 1024,
    ) as websocket:
        log.info("控制通道已连接")
        loop = asyncio.get_running_loop()
        last_heartbeat_at = time.time()
        last_detections_at = 0.0
        last_detect_warn_at = 0.0
        try:
            while not rospy.is_shutdown():
                raw_message = None
                try:
                    raw_message = await asyncio.wait_for(websocket.recv(), timeout=1)
                except asyncio.TimeoutError:
                    pass
                now = time.time()
                if isinstance(raw_message, str):
                    message = json.loads(raw_message)
                    if message.get("type") == "command" and isinstance(message.get("id"), int):
                        command_id = message["id"]
                        command = message.get("command") or {}
                        try:
                            response = await loop.run_in_executor(None, execute_command, command)
                            result = {
                                "type": "result",
                                "id": command_id,
                                "ok": bool(response.get("ok")),
                                "response": response,
                            }
                            if not response.get("ok"):
                                result["error"] = response.get("error") or "command_failed"
                        except Exception as exc:
                            if command.get("type") not in {
                                "recognition_control", "recognition_status", "ping",
                                "webrtc_depth_start", "webrtc_depth_answer", "webrtc_depth_stop",
                            }:
                                hard_stop()
                            result = {
                                "type": "result",
                                "id": command_id,
                                "ok": False,
                                "error": str(exc),
                            }
                        await websocket.send(json.dumps(result, separators=(",", ":")))
                if now - last_detections_at >= 1.0:
                    try:
                        detections = await loop.run_in_executor(None, fetch_local_detections)
                        detections["type"] = "detections"
                        detections["ts"] = int(now)
                        await websocket.send(json.dumps(detections, separators=(",", ":")))
                    except Exception as exc:
                        if now - last_detect_warn_at >= 15:
                            log.warning("本地识别结果读取失败: %s", exc)
                            last_detect_warn_at = now
                    last_detections_at = now
                if now - last_heartbeat_at >= 10:
                    await websocket.send(json.dumps({"type": "heartbeat", "ts": int(now)}))
                    last_heartbeat_at = now
        finally:
            hard_stop()
            log.warning("控制通道已断开，车辆已停车")


async def control_loop(url: str, token: str) -> None:
    delay = 1
    while not rospy.is_shutdown():
        try:
            await control_session(url, token)
            delay = 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            hard_stop()
            log.error("控制通道连接失败: %s；%s 秒后重试", exc, delay)
            await asyncio.sleep(delay)
            delay = min(RECONNECT_DELAY_MAX_SEC, delay * 2)


async def send_media_frame(websocket, send_lock: asyncio.Lock, view: str, jpeg: bytes) -> None:
    payload = MEDIA_HEADER.pack(MEDIA_VIEW_CODES[view], int(time.time() * 1000)) + jpeg
    async with send_lock:
        try:
            await asyncio.wait_for(websocket.send(payload), timeout=MEDIA_SEND_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            await websocket.close(code=1011, reason="media send timeout")
            raise


def media_stream_worker(
    view: str,
    stop_event: threading.Event,
    loop: asyncio.AbstractEventLoop,
    websocket,
    send_lock: asyncio.Lock,
    send_gate: threading.Lock,
) -> None:
    while not stop_event.is_set():
        try:
            request = urllib.request.Request(
                LOCAL_CAMERA_URL.format(view=urllib.parse.quote(view)),
                headers={"Connection": "close"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                buffer = bytearray()
                while not stop_event.is_set():
                    chunk = response.read(8192)
                    if not chunk:
                        raise ConnectionError("本机摄像头流已结束")
                    buffer.extend(chunk)
                    while not stop_event.is_set():
                        start = buffer.find(b"\xff\xd8")
                        if start < 0:
                            if len(buffer) > 1:
                                del buffer[:-1]
                            break
                        end = buffer.find(b"\xff\xd9", start + 2)
                        if end < 0:
                            if start > 0:
                                del buffer[:start]
                            if len(buffer) > 5 * 1024 * 1024:
                                buffer.clear()
                            break
                        end += 2
                        jpeg = bytes(buffer[start:end])
                        del buffer[:end]
                        # 网络发送慢时丢弃当前帧，避免旧帧在事件循环里排队，
                        # 让恢复后的画面始终尽量接近实时。
                        if not send_gate.acquire(blocking=False):
                            continue
                        try:
                            future = asyncio.run_coroutine_threadsafe(
                                send_media_frame(websocket, send_lock, view, jpeg),
                                loop,
                            )
                        except Exception:
                            send_gate.release()
                            raise

                        def release_gate(_future) -> None:
                            send_gate.release()

                        future.add_done_callback(release_gate)
        except Exception as exc:
            if stop_event.is_set():
                break
            log.warning("%s 媒体流读取失败: %s；2 秒后重试", view, exc)
            stop_event.wait(2)


async def media_session(url: str, token: str) -> None:
    headers = {"X-Device-Token": token}
    workers: Dict[str, Tuple[threading.Thread, threading.Event]] = {}
    loop = asyncio.get_running_loop()
    send_lock = asyncio.Lock()
    send_gate = threading.Lock()

    async with websockets.connect(
        url,
        extra_headers=headers,
        timeout=WEBSOCKET_OPEN_TIMEOUT_SEC,
        ping_interval=WEBSOCKET_PING_INTERVAL_SEC,
        ping_timeout=WEBSOCKET_PING_TIMEOUT_SEC,
        close_timeout=1,
        max_size=1024 * 1024,
    ) as websocket:
        log.info("媒体通道已连接")
        try:
            async for raw_message in websocket:
                if not isinstance(raw_message, str):
                    continue
                message = json.loads(raw_message)
                view = message.get("view")
                if view not in MEDIA_VIEW_CODES:
                    continue
                if message.get("type") == "stream_start":
                    current = workers.get(view)
                    if current and current[0].is_alive():
                        continue
                    stop_event = threading.Event()
                    worker = threading.Thread(
                        target=media_stream_worker,
                        args=(view, stop_event, loop, websocket, send_lock, send_gate),
                        name=f"media-{view}",
                        daemon=True,
                    )
                    workers[view] = (worker, stop_event)
                    worker.start()
                    log.info("开始上传 %s 媒体流", view)
                elif message.get("type") == "stream_stop":
                    current = workers.pop(view, None)
                    if current:
                        current[1].set()
                        log.info("停止上传 %s 媒体流", view)
        finally:
            for _, stop_event in workers.values():
                stop_event.set()
            log.warning("媒体通道已断开")


async def media_loop(url: str, token: str) -> None:
    delay = 1
    while not rospy.is_shutdown():
        try:
            await media_session(url, token)
            delay = 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("媒体通道连接失败: %s；%s 秒后重试", exc, delay)
            await asyncio.sleep(delay)
            delay = min(RECONNECT_DELAY_MAX_SEC, delay * 2)


def init_ros() -> None:
    global cmd_vel_pub, simple_goal_pub, initial_pose_pub, cancel_goal_pub
    global rtk_velocity_guard, joystick_service
    global global_localization_client, nomotion_update_client, from_ll_client, tf_buffer, tf_listener
    global rtk_route_executor
    configure_local_ros_network()
    rospy.init_node("devices_web_control_agent", anonymous=False, disable_signals=True)
    install_heading(RTK_IMU_TOPIC)
    cmd_vel_pub = rospy.Publisher("/cmd_vel", Twist, queue_size=1)
    rtk_velocity_guard = RtkVelocityGuard(
        lambda v, w: send_cmd_to_motor(v, w, require_subscriber=False, source="navigation"),
        lock=motion_lock)
    rospy.Subscriber(RAW_TOPIC, Twist,
                     lambda msg: rtk_velocity_guard.command(msg.linear.x, msg.angular.z),
                     queue_size=1, tcp_nodelay=True)
    rospy.Subscriber("/dwc/map_cmd_vel", Twist,
                     lambda msg: send_cmd_to_motor(msg.linear.x, msg.angular.z,
                                                        require_subscriber=False, source="navigation"),
                     queue_size=1, tcp_nodelay=True)
    simple_goal_pub = rospy.Publisher("/move_base_simple/goal", PoseStamped, queue_size=1)
    initial_pose_pub = rospy.Publisher("/initialpose", PoseWithCovarianceStamped, queue_size=1)
    cancel_goal_pub = rospy.Publisher("/move_base/cancel", GoalID, queue_size=1)
    global_localization_client = rospy.ServiceProxy("/global_localization", Empty)
    nomotion_update_client = rospy.ServiceProxy("/request_nomotion_update", Empty)
    if FromLL is not None:
        from_ll_client = rospy.ServiceProxy("/fromLL", FromLL)
    else:
        log.warning("robot_localization.srv.FromLL 不可用，RTK 目标下发将被安全拒绝")
    tf_buffer = tf2_ros.Buffer(cache_time=rospy.Duration(10.0))
    tf_listener = tf2_ros.TransformListener(tf_buffer)
    rospy.Subscriber("/amcl_pose", PoseWithCovarianceStamped, on_amcl_pose, queue_size=1)
    rospy.Subscriber("/map", OccupancyGrid, on_live_map, queue_size=1)
    rospy.Subscriber("/odom", rospy.AnyMsg, remember_sensor("odom"), queue_size=1)
    rospy.Subscriber("/scan", rospy.AnyMsg, remember_sensor("scan"), queue_size=1)
    rospy.Subscriber("/scan_raw", rospy.AnyMsg, remember_sensor("scan_raw"), queue_size=1)
    rospy.Subscriber("/point_cloud_raw", rospy.AnyMsg, remember_sensor("point_cloud_raw"), queue_size=1)
    rospy.Subscriber(RTK_GPS_TOPIC, NavSatFix, on_rtk_fix, queue_size=1)
    rospy.Subscriber("/move_base/status", GoalStatusArray, on_move_base_status, queue_size=1)
    if MoveBaseActionResult is not None:
        rospy.Subscriber("/move_base/result", MoveBaseActionResult, on_move_base_result, queue_size=1)
    else:
        log.warning("move_base_msgs 不可用，将仅通过 /move_base/status 判断导航目标状态")
    rtk_route_executor = RtkRouteExecutor(
        send_goal=publish_rtk_navigation_goal,
        read_goal_status=current_navigation_goal_status,
        read_health=RTK_TRACKER.snapshot,
        cancel_goal=cancel_navigation_goals,
        hard_stop=stop_navigation_output,
        straight_spacing_m=RTK_ROUTE_STRAIGHT_SPACING_M,
        turn_spacing_m=RTK_ROUTE_TURN_SPACING_M,
        turn_threshold_deg=RTK_ROUTE_TURN_THRESHOLD_DEG,
        turn_window_m=RTK_ROUTE_TURN_WINDOW_M,
        max_cross_track_error_m=RTK_ROUTE_MAX_DEVIATION_M,
        deviation_grace_sec=RTK_ROUTE_DEVIATION_GRACE_SEC,
        start_skip_distance_m=RTK_ROUTE_START_SKIP_DISTANCE_M,
        waypoint_timeout_sec=RTK_ROUTE_WAYPOINT_TIMEOUT_SEC,
    )
    wait_started = time.time()
    while cmd_vel_pub.get_num_connections() == 0 and time.time() - wait_started < 5:
        if rospy.is_shutdown():
            return
        time.sleep(0.1)
    log.info("ROS /cmd_vel Publisher 已就绪，订阅者数量: %s", cmd_vel_pub.get_num_connections())
    if cmd_vel_pub.get_num_connections() == 0:
        try:
            cmd_topics = [
                f"{name} ({topic_type})"
                for name, topic_type in rospy.get_published_topics()
                if "cmd_vel" in name.lower()
            ]
            log.warning("ROS 图中可见的 cmd_vel 话题: %s", cmd_topics or "无")
        except Exception as exc:
            log.warning("读取 ROS 话题图失败: %s", exc)
    joystick_status_pub = rospy.Publisher("/dwc/joystick_status", String, queue_size=1, latch=True)
    joystick_service = JoystickService(
        JoystickSettings.from_file(SCRIPT_DIR / "joystick.conf"), output=joystick_output,
        status=lambda value: joystick_status_pub.publish(String(data=json.dumps(value))),
        lock=motion_lock)
    threading.Thread(target=joystick_cancel_loop, name="joystick-cancel-navigation", daemon=True).start()
    joystick_service.start()
    rospy.on_shutdown(joystick_service.close)
    threading.Thread(target=watchdog_loop, name="control-watchdog", daemon=True).start()
    threading.Thread(
        target=subscribe_rtk_gga_when_available,
        name="rtk-gga-discovery",
        daemon=True,
    ).start()
    threading.Thread(target=rtk_safety_loop, name="rtk-safety-watchdog", daemon=True).start()


async def run_agent(server: str, token: str) -> None:
    control_url = websocket_url(server, "control")
    media_url = websocket_url(server, "media")
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_shutdown() -> None:
        global motion_shutdown
        with motion_lock:
            motion_shutdown = True
        hard_stop()
        shutdown_event.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, request_shutdown)

    tasks = [
        asyncio.create_task(control_loop(control_url, token)),
        asyncio.create_task(media_loop(media_url, token)),
    ]
    await shutdown_event.wait()
    stop_navigation_process()
    rospy.signal_shutdown("process signal")
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="DevicesWebControl ROS1 outbound agent")
    parser.add_argument("--config", default=str(CONFIG_FILE))
    args = parser.parse_args()
    server, token = load_config(Path(args.config))
    init_ros()
    log.info("Agent 启动，公网入口: %s", server)
    try:
        asyncio.run(run_agent(server, token))
    finally:
        if joystick_service is not None:
            joystick_service.close()
        stop_navigation_process()
        hard_stop()


if __name__ == "__main__":
    main()

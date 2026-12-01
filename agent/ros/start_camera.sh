#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="/usr/bin/python3"

# Read INI configuration into shell-local variables; do not export business settings.
settings_output="$("$PYTHON_BIN" - "$SCRIPT_DIR/camera.conf" <<'PY'
from configparser import ConfigParser
from pathlib import Path
import sys

config_path = Path(sys.argv[1])
config = ConfigParser(interpolation=None)
with config_path.open(encoding='utf-8') as config_file:
    config.read_file(config_file)
defaults = (
    ('ros_setup', '/opt/ros/noetic/setup.bash'),
    ('wheeltec_setup', '/home/wheeltec/wheeltec_robot/devel/setup.bash'),
    ('lidar_setup', '/home/wheeltec/wheeltec_lidar/devel/setup.bash'),
    ('camera_device', '/dev/Astra_Gemini'),
    ('rosconsole_config', str(config_path.parent / 'rosconsole_camera.config')),
    ('lidar_topic', '/point_cloud_raw'),
    ('start_lidar_driver', 'auto'),
)
values = [config.get('camera', key, fallback=default).strip() for key, default in defaults]
if any('\n' in value or '\r' in value for value in values):
    raise ValueError('Camera startup settings must be single-line values')
if values[-1] not in ('auto', 'always', 'never'):
    raise ValueError('Invalid camera start_lidar_driver setting')
print('\n'.join(values))
PY
)"
mapfile -t camera_settings <<< "$settings_output"
if [ "${#camera_settings[@]}" -ne 7 ]; then
  echo "Invalid camera startup configuration" >&2
  exit 1
fi
ROS_SETUP="${camera_settings[0]}"
WHEELTEC_SETUP="${camera_settings[1]}"
LIDAR_SETUP="${camera_settings[2]}"
CAMERA_DEVICE="${camera_settings[3]}"
CAMERA_ROSCONSOLE_CONFIG="${camera_settings[4]}"
LIDAR_TOPIC="${camera_settings[5]}"
START_LIDAR_DRIVER="${camera_settings[6]}"

if [ ! -f "$ROS_SETUP" ] || [ ! -f "$WHEELTEC_SETUP" ]; then
  echo "ROS 环境未找到: $ROS_SETUP / $WHEELTEC_SETUP" >&2
  exit 1
fi
if [ ! -e "$CAMERA_DEVICE" ]; then
  echo "Gemini 未接入，继续启动网络摄像头和雷达: $CAMERA_DEVICE" >&2
fi
if [ ! -f "$CAMERA_ROSCONSOLE_CONFIG" ]; then
  echo "ROS 相机日志配置不存在: $CAMERA_ROSCONSOLE_CONFIG" >&2
  exit 1
fi

# ROS setup scripts read optional variables that are absent in a clean systemd environment.
set +u
source "$ROS_SETUP"
source "$WHEELTEC_SETUP"
if [ -f "$LIDAR_SETUP" ]; then
  source "$LIDAR_SETUP"
fi
set -u

wait_for_ros_master() {
  local waited=0
  local timeout_seconds=60

  until rosparam get /run_id >/dev/null 2>&1; do
    if [ "$waited" -ge "$timeout_seconds" ]; then
      echo "等待 ROS Master 就绪超时 (${timeout_seconds}s): ${ROS_MASTER_URI:-未设置}" >&2
      return 1
    fi
    if [ "$waited" -eq 0 ]; then
      echo "正在等待 ROS Master 就绪: ${ROS_MASTER_URI:-未设置}" >&2
    fi
    sleep 1
    waited=$((waited + 1))
  done
}

# systemd 的 After= 只保证底盘服务已开始启动，不保证 rosmaster 已可用。
# 先等待底盘 ROS Master，避免 roslaunch 临时拉起另一个 Master 导致订阅随后丢失。
wait_for_ros_master

children=()
cleanup() {
  local pid
  for pid in "${children[@]}"; do
    kill -TERM "$pid" 2>/dev/null || true
  done
  for pid in "${children[@]}"; do
    wait "$pid" 2>/dev/null || true
  done
}
trap cleanup EXIT
trap 'exit 0' INT TERM HUP

if [ -e "$CAMERA_DEVICE" ]; then
# Astra 节点只打开深度传感器，彩色 MJPEG 由 ros_camera_server.py 原样转发。
ROSCONSOLE_CONFIG_FILE="$CAMERA_ROSCONSOLE_CONFIG" \
  roslaunch astra_camera gemini.launch \
  enable_color:=false \
  use_uvc_camera:=false \
  enable_ir:=false \
  enable_point_cloud:=false \
  enable_point_cloud_xyzrgb:=false \
  depth_fps:=30 &
children+=("$!")
fi

lidar_has_publisher() {
  timeout 2 rostopic echo -n 1 "$LIDAR_TOPIC" >/dev/null 2>&1
}

lidar_watchdog() {
  local lidar_pid=""

  cleanup_lidar() {
    if [ -n "$lidar_pid" ]; then
      kill -TERM "$lidar_pid" 2>/dev/null || true
      wait "$lidar_pid" 2>/dev/null || true
    fi
  }
  trap cleanup_lidar EXIT
  trap 'exit 0' INT TERM HUP

  while true; do
    if [ -n "$lidar_pid" ] && kill -0 "$lidar_pid" 2>/dev/null; then
      sleep 3
      continue
    fi
    if [ -n "$lidar_pid" ]; then
      wait "$lidar_pid" 2>/dev/null || true
    fi
    lidar_pid=""

    if [ "$START_LIDAR_DRIVER" = "auto" ] && lidar_has_publisher; then
      sleep 3
      continue
    fi

    echo "C16 雷达未运行，正在启动雷达驱动..." >&2
    roslaunch lslidar_cx_driver lslidar_cx.launch &
    lidar_pid="$!"
    sleep 3
  done
}

if [ "$START_LIDAR_DRIVER" != "never" ]; then
  if [ ! -f "$LIDAR_SETUP" ]; then
    echo "C16 雷达 ROS 环境未找到: $LIDAR_SETUP" >&2
    exit 1
  fi
  lidar_watchdog &
  children+=("$!")
fi

"$PYTHON_BIN" "$SCRIPT_DIR/ros_camera_server.py" &
children+=("$!")

# 任一核心进程退出时，停止整组进程并交给 systemd 重启。
wait -n "${children[@]}"

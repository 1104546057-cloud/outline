"""
机器人 WebSocket 控制路由

通过车端主动连接提供无人车运动控制（cmd_vel / stop / send / ping）和配置查询接口。
"""

import os
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session

from database import get_db
from models import User
from schemas import RobotControlCmdVel, RobotControlStop, RobotControlSend, RobotControlPowerOff
from auth import get_current_user
from robot_tcp import (
    send_robot_control_message,
    normalize_control_value,
    require_device,
)
from config import ROBOT_CONTROL_MAX_LINEAR, ROBOT_CONTROL_MAX_ANGULAR

ROBOT_CONTROL_RTK_SURVEY_MAX_LINEAR = float(os.getenv("ROBOT_CONTROL_RTK_SURVEY_MAX_LINEAR", "1.0"))

import json

router = APIRouter(prefix="/api/robot-control", tags=["机器人控制"])


@router.get("/status")
async def robot_control_status(
    robotId: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    检测无人车控制服务是否可达（需登录）。
    向树莓派发送 ping 消息，等待 pong 响应。
    连接成功后自动将设备标记为在线并更新 last_seen。
    """
    if robotId is None:
        raise HTTPException(status_code=422, detail="请选择一个设备")
    
    print(f"[{datetime.now()}] [HTTP REQ] GET /api/robot-control/status?robotId={robotId}", flush=True)
    device = require_device(robotId, db)
    response = await send_robot_control_message(robotId, {"type": "ping"}, "pong")
    print(f"[{datetime.now()}] [HTTP RES] /api/robot-control/status -> {response}", flush=True)
    
    # TCP ping 成功 → 标记设备在线
    device.status = "online"
    device.last_seen = datetime.now()
    db.commit()
    
    return {"ok": True, "target": {"deviceId": robotId, "transport": "websocket"}, "response": response}


@router.post("/cmd_vel")
async def robot_control_cmd_vel(
    cmd: RobotControlCmdVel,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    发送线速度和角速度控制指令到树莓派（需登录）。
    速度值会被后端限幅，防止异常请求绕过前端限制。
    """
    if cmd.robotId is None:
        raise HTTPException(status_code=422, detail="请选择一个设备")
    
    print(f"[{datetime.now()}] [HTTP REQ] POST /api/robot-control/cmd_vel Body: {cmd.dict()}", flush=True)
    device = require_device(cmd.robotId, db)
    linear_limit = max(ROBOT_CONTROL_RTK_SURVEY_MAX_LINEAR, ROBOT_CONTROL_MAX_LINEAR, 1.0)
    linear = normalize_control_value(cmd.linear, linear_limit, "linear")
    angular = normalize_control_value(cmd.angular, ROBOT_CONTROL_MAX_ANGULAR, "angular")
    response = await send_robot_control_message(
        cmd.robotId,
        {"type": "cmd_vel", "v": linear, "w": angular},
        "ack"
    )
    print(f"[{datetime.now()}] [HTTP RES] /api/robot-control/cmd_vel -> {response}", flush=True)
    
    # TCP 指令成功 → 更新设备在线状态
    device.status = "online"
    device.last_seen = datetime.now()
    db.commit()
    
    return {
        "ok": bool(response.get("ok")),
        "target": {"deviceId": cmd.robotId, "transport": "websocket"},
        "profile": cmd.profile,
        "linear": linear,
        "angular": angular,
        "response": response,
    }


@router.post("/stop")
async def robot_control_stop(
    cmd: RobotControlStop,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    发送停车指令到树莓派（需登录）。
    松开按键、切换设备、离开页面时都应调用此接口。
    """
    if cmd.robotId is None:
        raise HTTPException(status_code=422, detail="请选择一个设备")
    
    print(f"[{datetime.now()}] [HTTP REQ] POST /api/robot-control/stop Body: {cmd.dict()}", flush=True)
    device = require_device(cmd.robotId, db)
    response = await send_robot_control_message(cmd.robotId, {"type": "stop"}, "ack")
    print(f"[{datetime.now()}] [HTTP RES] /api/robot-control/stop -> {response}", flush=True)
    
    # TCP 指令成功 → 更新设备在线状态
    device.status = "online"
    device.last_seen = datetime.now()
    db.commit()
    
    return {"ok": bool(response.get("ok")), "target": {"deviceId": cmd.robotId, "transport": "websocket"}, "response": response}


@router.post("/power_off")
async def robot_control_power_off(
    cmd: RobotControlPowerOff,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """远程关机（需登录）。关机后只能在现场手动开机。"""
    if cmd.robotId is None:
        raise HTTPException(status_code=422, detail="请选择一个设备")

    device = require_device(cmd.robotId, db)
    if cmd.confirmName.strip() != device.name:
        raise HTTPException(status_code=422, detail="确认名称与设备名称不一致，已取消关机")

    from routers.camera import _recording_sessions, _recording_starting
    if cmd.robotId in _recording_sessions or cmd.robotId in _recording_starting:
        raise HTTPException(status_code=409, detail="该设备正在录像，请先停止并保存录像再关机")

    print(f"[{datetime.now()}] [HTTP REQ] POST /api/robot-control/power_off robotId={cmd.robotId} user={current_user.username}", flush=True)
    response = await send_robot_control_message(cmd.robotId, {"type": "power_off", "confirm": "POWER_OFF"}, "ack")
    print(f"[{datetime.now()}] [HTTP RES] /api/robot-control/power_off -> {response}", flush=True)

    return {
        "ok": bool(response.get("ok")),
        "target": {"deviceId": cmd.robotId, "transport": "websocket"},
        "powerOffIn": response.get("power_off_in"),
    }


@router.post("/send")
async def robot_control_send(
    cmd: RobotControlSend,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    向设备发送自定义 JSON 指令（需登录）。
    前端直接传入完整的 JSON 字符串，后端通过 Agent WebSocket 转发。
    """
    if cmd.robotId is None:
        raise HTTPException(status_code=422, detail="请选择一个设备")
    
    print(f"[{datetime.now()}] [HTTP REQ] POST /api/robot-control/send Body: {cmd.dict()}", flush=True)
    
    # 解析用户输入的 JSON 指令
    try:
        payload = json.loads(cmd.command)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail=f"指令必须是合法的 JSON: {exc}") from exc
    
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="指令必须是 JSON 对象")
    
    # 根据 type 决定期望的响应类型
    msg_type = payload.get("type", "")
    if msg_type == "power_off":
        raise HTTPException(status_code=403, detail="关机请使用首页设备卡片上的关机按钮")
    expected = "pong" if msg_type == "ping" else "ack"
    
    device = require_device(cmd.robotId, db)
    response = await send_robot_control_message(cmd.robotId, payload, expected)
    print(f"[{datetime.now()}] [HTTP RES] /api/robot-control/send -> {response}", flush=True)
    
    # 成功发送指令 → 标记设备在线
    device.status = "online"
    device.last_seen = datetime.now()
    db.commit()
    
    return {
        "ok": True,
        "target": {"deviceId": cmd.robotId, "transport": "websocket"},
        "sent": payload,
        "response": response,
    }


@router.get("/config")
async def robot_control_config(
    current_user: User = Depends(get_current_user),
):
    """返回控制参数配置，供前端使用（需登录）"""
    return {
        "maxLinear": ROBOT_CONTROL_MAX_LINEAR,
        "maxAngular": ROBOT_CONTROL_MAX_ANGULAR,
        "rtkSurveyMaxLinear": ROBOT_CONTROL_RTK_SURVEY_MAX_LINEAR,
    }

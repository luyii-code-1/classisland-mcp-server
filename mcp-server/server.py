#!/usr/bin/env python3
"""
ClassIsland MCP Server (stdio JSON-RPC 2.0, zero third-party dependencies).

Combines:
1. Live IPC communication with running ClassIsland.Desktop via ipc_bridge.ps1
2. Direct read/write access to ClassIsland data files (Settings.json, Profiles/*.json, Config/*, Logs/*)
   with automatic .bak backups before any disk modification.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

# Force UTF-8 stdio with LF newlines on Windows
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", newline="\n")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")

SERVER_NAME = "classisland-mcp"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"

BASE_DIR = Path(os.environ.get("CLASSISLAND_DIR", r"d:\ClassIsland_app_windows_x64_full_folder")).resolve()
DATA_DIR = BASE_DIR / "data"
PROFILES_DIR = DATA_DIR / "Profiles"
SETTINGS_PATH = DATA_DIR / "Settings.json"
CONFIG_DIR = DATA_DIR / "Config"
PLUGINS_DIR = DATA_DIR / "Plugins"
LOGS_DIR = DATA_DIR / "Logs"
BRIDGE_SCRIPT = Path(__file__).resolve().parent / "ipc_bridge.ps1"

GLOBAL_GROUP_ID = "00000000-0000-0000-0000-000000000000"
ZERO_GUID = "00000000-0000-0000-0000-000000000000"

WEEKDAY_NAMES_ZH = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]
TIME_TYPE_NAMES = {0: "上课", 1: "课间休息", 2: "分割线/行动"}


def _find_app_dir() -> Path:
    if (BASE_DIR / "app-2.1.0.1-0").is_dir():
        return BASE_DIR / "app-2.1.0.1-0"
    for p in sorted(BASE_DIR.glob("app-*"), reverse=True):
        if p.is_dir() and (p / "ClassIsland.Shared.IPC.dll").exists():
            return p
    return BASE_DIR / "app-2.1.0.1-0"


class IpcBridge:
    """Lazy persistent pwsh subprocess talking to ClassIsland.Shared.IPC."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_proc(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        app_dir = _find_app_dir()
        cmd = [
            "pwsh",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(BRIDGE_SCRIPT),
            "-AppDir",
            str(app_dir),
        ]
        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=creationflags,
        )
        return self._proc

    def call(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            payload = json.dumps({"cmd": cmd, "args": args or {}}, ensure_ascii=False)
            for attempt in range(2):
                try:
                    proc = self._ensure_proc()
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(payload + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    if not line:
                        raise RuntimeError("IPC bridge EOF")
                    return json.loads(line)
                except Exception as exc:
                    self._close_proc()
                    if attempt == 1:
                        return {"ok": False, "running": False, "error": str(exc)}
            return {"ok": False, "running": False, "error": "IPC bridge failed"}

    def _close_proc(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
            except Exception:
                pass
            self._proc = None


IPC = IpcBridge()

PLUGIN_MCP_URL = os.environ.get("CLASSISLAND_PLUGIN_MCP_URL", "http://127.0.0.1:50987/mcp")


def _call_plugin_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Call the in-process ClassIsland MCP Plugin HTTP endpoint if reachable."""
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        PLUGIN_MCP_URL,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if "error" in body:
            return None
        res = body.get("result", {})
        if res.get("isError"):
            return None
        content = res.get("content", [])
        if content and isinstance(content, list):
            txt = content[0].get("text", "{}")
            return json.loads(txt)
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def _write_json_with_backup(path: Path, data: dict[str, Any]) -> Path | None:
    backup_path = None
    if path.exists():
        backup_path = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, backup_path)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, path)
    return backup_path


def _load_settings() -> dict[str, Any]:
    if not SETTINGS_PATH.exists():
        raise FileNotFoundError(f"Settings.json not found at {SETTINGS_PATH}")
    return _read_json(SETTINGS_PATH)


def _resolve_profile_path(profile_name: str | None = None) -> Path:
    if not profile_name:
        settings = _load_settings()
        profile_name = settings.get("SelectedProfile", "Default.json")
    if not profile_name.endswith(".json"):
        profile_name += ".json"
    p = PROFILES_DIR / profile_name
    if not p.exists():
        raise FileNotFoundError(f"Profile not found: {p}")
    return p


def _load_profile(profile_name: str | None = None) -> tuple[Path, dict[str, Any]]:
    path = _resolve_profile_path(profile_name)
    return path, _read_json(path)


def _ci_weekday(date_obj: dt.date) -> int:
    # Python: Monday=0..Sunday=6 -> ClassIsland/C# DayOfWeek: Sunday=0..Saturday=6
    return (date_obj.weekday() + 1) % 7


def _match_class_plan_for_date(
    profile: dict[str, Any],
    settings: dict[str, Any],
    target_date: dt.date,
) -> tuple[str | None, dict[str, Any] | None, str]:
    class_plans: dict[str, Any] = profile.get("ClassPlans", {})
    date_key = target_date.strftime("%Y-%m-%d")

    # 1. OrderedSchedules
    ordered = profile.get("OrderedSchedules", {})
    if isinstance(ordered, dict):
        for k, v in ordered.items():
            if k.startswith(date_key) and isinstance(v, dict):
                cp_id = v.get("ClassPlanId")
                if cp_id and cp_id in class_plans:
                    return cp_id, class_plans[cp_id], "OrderedSchedules"

    # 2. Overlay / Temp ClassPlan (only applies to today)
    today = dt.datetime.now().date()
    if target_date == today and profile.get("IsOverlayClassPlanEnabled"):
        ov_id = profile.get("OverlayClassPlanId") or profile.get("TempClassPlanId")
        if ov_id and ov_id in class_plans:
            return ov_id, class_plans[ov_id], "OverlayClassPlan"

    # 3. Normal ClassPlan matching WeekDay + WeekCountDiv + AssociatedGroup
    target_wd = _ci_weekday(target_date)
    selected_group = profile.get("SelectedClassPlanGroupId", GLOBAL_GROUP_ID)

    start_str = settings.get("SingleWeekStartTime")
    weeks_since_start = 0
    if start_str:
        try:
            start_dt = dt.datetime.fromisoformat(start_str[:19]).date()
            # Align to week boundary
            delta_days = (target_date - start_dt).days
            weeks_since_start = max(0, delta_days // 7)
        except Exception:
            weeks_since_start = 0

    rot_offsets = settings.get("MultiWeekRotationOffset", [0, 0, 0, 0, 0])

    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for cp_id, cp in class_plans.items():
        if not cp.get("IsEnabled", True) or cp.get("IsOverlay", False):
            continue
        group_id = cp.get("AssociatedGroup", GLOBAL_GROUP_ID)
        if group_id not in (selected_group, GLOBAL_GROUP_ID):
            continue
        rule = cp.get("TimeRule", {})
        if rule.get("WeekDay") != target_wd:
            continue
        div_total = int(rule.get("WeekCountDivTotal", 0) or 0)
        div_val = int(rule.get("WeekCountDiv", 0) or 0)
        if div_total > 1 and div_val > 0:
            offset = 0
            if isinstance(rot_offsets, list) and div_total < len(rot_offsets):
                offset = int(rot_offsets[div_total] or 0)
            current_cycle = ((weeks_since_start + offset) % div_total) + 1
            if current_cycle != div_val:
                continue
        priority = 0 if group_id == selected_group else 1
        candidates.append((priority, cp_id, cp))

    if candidates:
        candidates.sort(key=lambda x: x[0])
        _, cp_id, cp = candidates[0]
        return cp_id, cp, "TimeRule"

    return None, None, "None"


def _resolve_schedule(profile: dict[str, Any], settings: dict[str, Any], target_date: dt.date) -> dict[str, Any]:
    cp_id, cp, source = _match_class_plan_for_date(profile, settings, target_date)
    if not cp:
        return {
            "date": target_date.isoformat(),
            "weekday": WEEKDAY_NAMES_ZH[_ci_weekday(target_date)],
            "has_schedule": False,
            "source": source,
            "items": [],
        }

    time_layouts = profile.get("TimeLayouts", {})
    subjects = profile.get("Subjects", {})
    tl_id = cp.get("TimeLayoutId")
    tl = time_layouts.get(tl_id, {})
    layouts = tl.get("Layouts", [])
    classes = cp.get("Classes", [])

    items: list[dict[str, Any]] = []
    class_idx = 0
    for slot_idx, slot in enumerate(layouts):
        t_type = int(slot.get("TimeType", 0))
        entry: dict[str, Any] = {
            "slot_index": slot_idx,
            "start_time": slot.get("StartTime", ""),
            "end_time": slot.get("EndTime", ""),
            "time_type": t_type,
            "time_type_name": TIME_TYPE_NAMES.get(t_type, str(t_type)),
        }
        if t_type == 0:
            subj_id = None
            is_changed = False
            is_enabled = True
            if class_idx < len(classes):
                c = classes[class_idx]
                subj_id = c.get("SubjectId")
                is_changed = bool(c.get("IsChangedClass", False))
                is_enabled = bool(c.get("IsEnabled", True))
            subj = subjects.get(subj_id, {}) if subj_id else {}
            entry.update({
                "lesson_number": class_idx + 1,
                "subject_id": subj_id,
                "subject_name": subj.get("Name", "未定义" if subj_id else "无"),
                "subject_initial": subj.get("Initial", ""),
                "teacher_name": subj.get("TeacherName", ""),
                "is_outdoor": bool(subj.get("IsOutDoor", False)),
                "is_changed_class": is_changed,
                "is_enabled": is_enabled,
            })
            class_idx += 1
        elif t_type == 1:
            entry["break_name"] = slot.get("BreakName") or "课间休息"
        items.append(entry)

    return {
        "date": target_date.isoformat(),
        "weekday": WEEKDAY_NAMES_ZH[_ci_weekday(target_date)],
        "has_schedule": True,
        "source": source,
        "class_plan_id": cp_id,
        "class_plan_name": cp.get("Name", ""),
        "time_layout_id": tl_id,
        "time_layout_name": tl.get("Name", ""),
        "items": items,
    }


def _find_subject_id(profile: dict[str, Any], subject_ref: str) -> str | None:
    subjects = profile.get("Subjects", {})
    if subject_ref in subjects:
        return subject_ref
    for sid, s in subjects.items():
        if s.get("Name") == subject_ref or s.get("Initial") == subject_ref:
            return sid
    return None


def _find_time_layout_id(profile: dict[str, Any], tl_ref: str) -> str | None:
    tls = profile.get("TimeLayouts", {})
    if tl_ref in tls:
        return tl_ref
    for tid, tl in tls.items():
        if tl.get("Name") == tl_ref:
            return tid
    return None


def _find_class_plan_id(profile: dict[str, Any], cp_ref: str) -> str | None:
    cps = profile.get("ClassPlans", {})
    if cp_ref in cps:
        return cp_ref
    for cid, cp in cps.items():
        if cp.get("Name") == cp_ref:
            return cid
    return None


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

def tool_get_current_status(_args: dict[str, Any]) -> dict[str, Any]:
    settings = _load_settings()
    offset_sec = float(settings.get("TimeOffsetSeconds", 0) or 0)
    now_adj = dt.datetime.now() + dt.timedelta(seconds=offset_sec)
    ipc_status = IPC.call("get_live_status")
    _, profile = _load_profile()
    today_sched = _resolve_schedule(profile, settings, now_adj.date())

    # Local fallback state calculation
    now_time_str = now_adj.strftime("%H:%M:%S")
    local_current = None
    for item in today_sched.get("items", []):
        if item["start_time"] <= now_time_str < item["end_time"]:
            local_current = item
            break

    return {
        "selected_profile": settings.get("SelectedProfile"),
        "adjusted_local_time": now_adj.strftime("%Y-%m-%d %H:%M:%S"),
        "time_offset_seconds": offset_sec,
        "live_ipc": ipc_status,
        "local_current_slot": local_current,
        "today_class_plan_name": today_sched.get("class_plan_name"),
    }


def tool_get_schedule_by_date(args: dict[str, Any]) -> dict[str, Any]:
    date_str = args.get("date")
    if date_str:
        target_date = dt.date.fromisoformat(date_str)
    else:
        settings = _load_settings()
        offset_sec = float(settings.get("TimeOffsetSeconds", 0) or 0)
        target_date = (dt.datetime.now() + dt.timedelta(seconds=offset_sec)).date()
    settings = _load_settings()
    _, profile = _load_profile(args.get("profile"))
    return _resolve_schedule(profile, settings, target_date)


def tool_list_profiles(_args: dict[str, Any]) -> dict[str, Any]:
    settings = _load_settings()
    selected = settings.get("SelectedProfile")
    profiles = []
    for p in sorted(PROFILES_DIR.glob("*.json")):
        try:
            data = _read_json(p)
            profiles.append({
                "filename": p.name,
                "is_selected": p.name == selected,
                "subjects_count": len(data.get("Subjects", {})),
                "time_layouts_count": len(data.get("TimeLayouts", {})),
                "class_plans_count": len(data.get("ClassPlans", {})),
            })
        except Exception as exc:
            profiles.append({"filename": p.name, "error": str(exc)})
    return {"selected_profile": selected, "profiles": profiles}


def tool_list_subjects(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    subjects = []
    for sid, s in profile.get("Subjects", {}).items():
        subjects.append({
            "id": sid,
            "name": s.get("Name", ""),
            "initial": s.get("Initial", ""),
            "teacher_name": s.get("TeacherName", ""),
            "is_outdoor": bool(s.get("IsOutDoor", False)),
        })
    return {"profile": path.name, "count": len(subjects), "subjects": subjects}


def tool_list_time_layouts(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    include_slots = args.get("include_slots", True)
    layouts = []
    for tid, tl in profile.get("TimeLayouts", {}).items():
        entry: dict[str, Any] = {
            "id": tid,
            "name": tl.get("Name", ""),
            "is_overlay": bool(tl.get("IsOverlay", False)),
            "slots_count": len(tl.get("Layouts", [])),
        }
        if include_slots:
            entry["slots"] = [
                {
                    "index": idx,
                    "start_time": s.get("StartTime", ""),
                    "end_time": s.get("EndTime", ""),
                    "time_type": s.get("TimeType", 0),
                    "time_type_name": TIME_TYPE_NAMES.get(int(s.get("TimeType", 0)), ""),
                    "break_name": s.get("BreakName", ""),
                    "is_hide_default": bool(s.get("IsHideDefault", False)),
                }
                for idx, s in enumerate(tl.get("Layouts", []))
            ]
        layouts.append(entry)
    return {"profile": path.name, "count": len(layouts), "time_layouts": layouts}


def tool_list_class_plans(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    tls = profile.get("TimeLayouts", {})
    subjects = profile.get("Subjects", {})
    groups = profile.get("ClassPlanGroups", {})
    include_classes = args.get("include_classes", True)
    plans = []
    for cid, cp in profile.get("ClassPlans", {}).items():
        rule = cp.get("TimeRule", {})
        tl_id = cp.get("TimeLayoutId")
        grp_id = cp.get("AssociatedGroup", GLOBAL_GROUP_ID)
        entry: dict[str, Any] = {
            "id": cid,
            "name": cp.get("Name", ""),
            "is_enabled": bool(cp.get("IsEnabled", True)),
            "is_overlay": bool(cp.get("IsOverlay", False)),
            "time_layout_id": tl_id,
            "time_layout_name": tls.get(tl_id, {}).get("Name", ""),
            "weekday": rule.get("WeekDay"),
            "weekday_name": WEEKDAY_NAMES_ZH[rule["WeekDay"]] if isinstance(rule.get("WeekDay"), int) and 0 <= rule["WeekDay"] <= 6 else "",
            "week_count_div": rule.get("WeekCountDiv", 0),
            "week_count_div_total": rule.get("WeekCountDivTotal", 0),
            "group_id": grp_id,
            "group_name": groups.get(grp_id, {}).get("Name", ""),
            "classes_count": len(cp.get("Classes", [])),
        }
        if include_classes:
            entry["classes"] = [
                {
                    "lesson_number": idx + 1,
                    "subject_id": c.get("SubjectId"),
                    "subject_name": subjects.get(c.get("SubjectId"), {}).get("Name", "未定义"),
                    "is_changed_class": bool(c.get("IsChangedClass", False)),
                    "is_enabled": bool(c.get("IsEnabled", True)),
                }
                for idx, c in enumerate(cp.get("Classes", []))
            ]
        plans.append(entry)
    return {"profile": path.name, "count": len(plans), "class_plans": plans}


def tool_get_settings(args: dict[str, Any]) -> dict[str, Any]:
    settings = _load_settings()
    keys = args.get("keys")
    search = args.get("search")
    if keys:
        return {k: settings.get(k) for k in keys}
    if search:
        q = search.lower()
        return {k: v for k, v in settings.items() if q in k.lower()}
    # Return curated summary without huge nested blobs unless requested
    omit = {"LastWeatherInfo", "NotificationProvidersSettings", "NotificationProvidersNotifySettings", "NotificationChannelsNotifySettings", "ContributorsCache"}
    return {k: v for k, v in settings.items() if k not in omit}


def tool_update_settings(args: dict[str, Any]) -> dict[str, Any]:
    updates = args.get("updates")
    if not isinstance(updates, dict) or not updates:
        raise ValueError("'updates' must be a non-empty object of setting key/value pairs.")
    settings = _load_settings()
    changed = {}
    for k, v in updates.items():
        old = settings.get(k)
        settings[k] = v
        changed[k] = {"old": old, "new": v}
    backup = _write_json_with_backup(SETTINGS_PATH, settings)
    ping = IPC.call("ping")
    return {
        "ok": True,
        "changed": changed,
        "backup": str(backup) if backup else None,
        "classisland_running": bool(ping.get("running")),
        "note": "ClassIsland is currently running; settings written to Settings.json may require a restart to take effect in memory (and could be overwritten on exit if ClassIsland saves settings)." if ping.get("running") else "Settings.json updated.",
    }


def tool_upsert_subject(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    subjects = profile.setdefault("Subjects", {})
    subj_id = args.get("subject_id")
    name = args.get("name")
    if not subj_id and name:
        subj_id = _find_subject_id(profile, name)
    is_new = False
    if not subj_id or subj_id not in subjects:
        subj_id = subj_id or str(uuid.uuid4())
        is_new = True
        subjects[subj_id] = {
            "Name": name or "新科目",
            "Initial": args.get("initial") or ((name or "新")[:1]),
            "TeacherName": args.get("teacher_name", ""),
            "IsOutDoor": bool(args.get("is_outdoor", False)),
            "AttachedObjects": {},
            "IsActive": False,
        }
    else:
        s = subjects[subj_id]
        if name is not None:
            s["Name"] = name
        if "initial" in args and args["initial"] is not None:
            s["Initial"] = args["initial"]
        if "teacher_name" in args and args["teacher_name"] is not None:
            s["TeacherName"] = args["teacher_name"]
        if "is_outdoor" in args and args["is_outdoor"] is not None:
            s["IsOutDoor"] = bool(args["is_outdoor"])
    backup = _write_json_with_backup(path, profile)
    return {"ok": True, "is_new": is_new, "subject_id": subj_id, "subject": subjects[subj_id], "backup": str(backup)}


def tool_upsert_time_layout(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    tls = profile.setdefault("TimeLayouts", {})
    tl_ref = args.get("time_layout_id") or args.get("name")
    tl_id = _find_time_layout_id(profile, tl_ref) if tl_ref else None
    is_new = tl_id is None
    if is_new:
        tl_id = str(uuid.uuid4())
        tls[tl_id] = {
            "IsOverlay": False,
            "OverlaySourceId": None,
            "Name": args.get("name") or "新时间表",
            "Layouts": [],
            "AttachedObjects": {},
            "IsActive": False,
        }
    tl = tls[tl_id]
    if args.get("name"):
        tl["Name"] = args["name"]
    if "slots" in args and isinstance(args["slots"], list):
        new_layouts = []
        for s in args["slots"]:
            st = s["start_time"]
            et = s["end_time"]
            if len(st) == 5:
                st += ":00"
            if len(et) == 5:
                et += ":00"
            new_layouts.append({
                "StartSecond": "",
                "EndSecond": "",
                "StartTime": st,
                "EndTime": et,
                "TimeType": int(s.get("time_type", 0)),
                "IsHideDefault": bool(s.get("is_hide_default", False)),
                "DefaultClassId": ZERO_GUID,
                "BreakName": s.get("break_name", ""),
                "ActionSet": None,
                "AttachedObjects": {},
                "IsActive": False,
            })
        tl["Layouts"] = new_layouts
    backup = _write_json_with_backup(path, profile)
    return {"ok": True, "is_new": is_new, "time_layout_id": tl_id, "name": tl["Name"], "slots_count": len(tl["Layouts"]), "backup": str(backup)}


def tool_update_time_layout_slot(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    tl_ref = args.get("time_layout")
    if not tl_ref:
        raise ValueError("'time_layout' (name or ID) is required.")
    tl_id = _find_time_layout_id(profile, tl_ref)
    if not tl_id:
        raise ValueError(f"TimeLayout not found: {tl_ref}")
    tl = profile["TimeLayouts"][tl_id]
    layouts = tl.setdefault("Layouts", [])
    action = args.get("action", "update")
    idx = args.get("slot_index")

    def _norm_time(t: str) -> str:
        return t + ":00" if len(t) == 5 else t

    if action == "add":
        item = {
            "StartSecond": "",
            "EndSecond": "",
            "StartTime": _norm_time(args["start_time"]),
            "EndTime": _norm_time(args["end_time"]),
            "TimeType": int(args.get("time_type", 0)),
            "IsHideDefault": bool(args.get("is_hide_default", False)),
            "DefaultClassId": ZERO_GUID,
            "BreakName": args.get("break_name", ""),
            "ActionSet": None,
            "AttachedObjects": {},
            "IsActive": False,
        }
        if idx is None or idx >= len(layouts):
            layouts.append(item)
            idx = len(layouts) - 1
        else:
            layouts.insert(int(idx), item)
    elif action == "delete":
        if idx is None or not (0 <= int(idx) < len(layouts)):
            raise ValueError(f"Invalid slot_index: {idx}")
        layouts.pop(int(idx))
    elif action == "update":
        if idx is None or not (0 <= int(idx) < len(layouts)):
            raise ValueError(f"Invalid slot_index: {idx}")
        slot = layouts[int(idx)]
        if args.get("start_time"):
            slot["StartTime"] = _norm_time(args["start_time"])
        if args.get("end_time"):
            slot["EndTime"] = _norm_time(args["end_time"])
        if "time_type" in args and args["time_type"] is not None:
            slot["TimeType"] = int(args["time_type"])
        if "break_name" in args and args["break_name"] is not None:
            slot["BreakName"] = args["break_name"]
        if "is_hide_default" in args and args["is_hide_default"] is not None:
            slot["IsHideDefault"] = bool(args["is_hide_default"])
    else:
        raise ValueError(f"Unsupported action: {action}")

    backup = _write_json_with_backup(path, profile)
    return {"ok": True, "time_layout_id": tl_id, "name": tl["Name"], "slots_count": len(layouts), "backup": str(backup)}


def tool_upsert_class_plan(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    cps = profile.setdefault("ClassPlans", {})
    cp_ref = args.get("class_plan_id") or args.get("name")
    cp_id = _find_class_plan_id(profile, cp_ref) if cp_ref else None
    is_new = cp_id is None

    tl_id = None
    if args.get("time_layout"):
        tl_id = _find_time_layout_id(profile, args["time_layout"])
        if not tl_id:
            raise ValueError(f"TimeLayout not found: {args['time_layout']}")

    if is_new:
        if not tl_id:
            raise ValueError("'time_layout' is required when creating a new ClassPlan.")
        cp_id = str(uuid.uuid4())
        cps[cp_id] = {
            "TimeLayoutId": tl_id,
            "TimeRule": {
                "WeekDay": int(args.get("weekday", 1)),
                "WeekCountDiv": int(args.get("week_count_div", 0)),
                "WeekCountDivTotal": int(args.get("week_count_div_total", 0)),
                "IsActive": False,
            },
            "Classes": [],
            "Name": args.get("name") or "新课表",
            "IsOverlay": False,
            "OverlaySourceId": None,
            "OverlaySetupTime": dt.datetime.now().isoformat(),
            "IsEnabled": bool(args.get("is_enabled", True)),
            "AssociatedGroup": args.get("group_id") or profile.get("SelectedClassPlanGroupId", GLOBAL_GROUP_ID),
            "AttachedObjects": {},
            "IsActive": False,
        }

    cp = cps[cp_id]
    if args.get("name"):
        cp["Name"] = args["name"]
    if tl_id:
        cp["TimeLayoutId"] = tl_id
    if "is_enabled" in args and args["is_enabled"] is not None:
        cp["IsEnabled"] = bool(args["is_enabled"])
    rule = cp.setdefault("TimeRule", {})
    if "weekday" in args and args["weekday"] is not None:
        rule["WeekDay"] = int(args["weekday"])
    if "week_count_div" in args and args["week_count_div"] is not None:
        rule["WeekCountDiv"] = int(args["week_count_div"])
    if "week_count_div_total" in args and args["week_count_div_total"] is not None:
        rule["WeekCountDivTotal"] = int(args["week_count_div_total"])

    if "subjects" in args and isinstance(args["subjects"], list):
        new_classes = []
        for s_ref in args["subjects"]:
            sid = _find_subject_id(profile, s_ref) if s_ref else ZERO_GUID
            if s_ref and not sid:
                raise ValueError(f"Subject not found: {s_ref}")
            new_classes.append({
                "SubjectId": sid or ZERO_GUID,
                "IsChangedClass": False,
                "IsEnabled": True,
                "AttachedObjects": {},
                "IsActive": False,
            })
        cp["Classes"] = new_classes

    backup = _write_json_with_backup(path, profile)
    return {"ok": True, "is_new": is_new, "class_plan_id": cp_id, "name": cp["Name"], "classes_count": len(cp["Classes"]), "backup": str(backup)}


def tool_set_class_plan_lesson(args: dict[str, Any]) -> dict[str, Any]:
    path, profile = _load_profile(args.get("profile"))
    cp_ref = args.get("class_plan")
    if not cp_ref:
        raise ValueError("'class_plan' (name or ID) is required.")
    cp_id = _find_class_plan_id(profile, cp_ref)
    if not cp_id:
        raise ValueError(f"ClassPlan not found: {cp_ref}")
    cp = profile["ClassPlans"][cp_id]
    classes = cp.get("Classes", [])
    action = args.get("action", "set")

    if action == "swap":
        l1 = int(args["lesson_number"]) - 1
        l2 = int(args["swap_with_lesson_number"]) - 1
        if not (0 <= l1 < len(classes) and 0 <= l2 < len(classes)):
            raise ValueError(f"Lesson numbers out of range (1..{len(classes)}).")
        classes[l1], classes[l2] = classes[l2], classes[l1]
        classes[l1]["IsChangedClass"] = True
        classes[l2]["IsChangedClass"] = True
    elif action == "set":
        idx = int(args["lesson_number"]) - 1
        if not (0 <= idx < len(classes)):
            raise ValueError(f"lesson_number out of range (1..{len(classes)}).")
        subj_ref = args.get("subject")
        if subj_ref:
            sid = _find_subject_id(profile, subj_ref)
            if not sid:
                raise ValueError(f"Subject not found: {subj_ref}")
            classes[idx]["SubjectId"] = sid
            classes[idx]["IsChangedClass"] = bool(args.get("mark_changed", True))
        if "is_enabled" in args and args["is_enabled"] is not None:
            classes[idx]["IsEnabled"] = bool(args["is_enabled"])
    else:
        raise ValueError(f"Unsupported action: {action}")

    backup = _write_json_with_backup(path, profile)
    return {"ok": True, "class_plan_id": cp_id, "name": cp["Name"], "backup": str(backup)}


def tool_get_weather(_args: dict[str, Any]) -> dict[str, Any]:
    settings = _load_settings()
    return {
        "city_name": settings.get("CityName"),
        "city_id": settings.get("CityId"),
        "latitude": settings.get("WeatherLatitude"),
        "longitude": settings.get("WeatherLongitude"),
        "last_weather_info": settings.get("LastWeatherInfo"),
    }


def tool_list_plugins(_args: dict[str, Any]) -> dict[str, Any]:
    plugins = []
    if PLUGINS_DIR.is_dir():
        for d in sorted(PLUGINS_DIR.iterdir()):
            if not d.is_dir():
                continue
            manifest_yml = d / "manifest.yml"
            info: dict[str, Any] = {"folder": d.name}
            if manifest_yml.exists():
                for line in manifest_yml.read_text(encoding="utf-8", errors="replace").splitlines():
                    if ":" in line and not line.strip().startswith("#"):
                        k, v = line.split(":", 1)
                        info[k.strip()] = v.strip()
            plugins.append(info)
    return {"count": len(plugins), "plugins": plugins}


def tool_list_automations(_args: dict[str, Any]) -> dict[str, Any]:
    auto_dir = CONFIG_DIR / "Automations"
    items = []
    if auto_dir.is_dir():
        for f in sorted(auto_dir.glob("*.json")):
            try:
                data = _read_json(f)
                items.append({"filename": f.name, "data": data})
            except Exception as exc:
                items.append({"filename": f.name, "error": str(exc)})
    return {"count": len(items), "automations": items}


def tool_get_recent_logs(args: dict[str, Any]) -> dict[str, Any]:
    lines_count = int(args.get("lines", 50))
    if not LOGS_DIR.is_dir():
        return {"logs": [], "note": "Logs directory not found."}
    files = sorted(LOGS_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return {"logs": [], "note": "No log files found."}
    latest = files[0]
    all_lines = latest.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"file": latest.name, "total_lines": len(all_lines), "tail": all_lines[-lines_count:]}


def tool_create_temp_class_plan(args: dict[str, Any]) -> dict[str, Any]:
    # Prefer in-process plugin (runs on UI thread + saves profile, avoiding IPC race)
    plugin_res = _call_plugin_tool("create_temp_class_plan", args)
    if plugin_res is not None:
        plugin_res["via"] = "plugin"
        return plugin_res

    _, profile = _load_profile()
    cp_id = _find_class_plan_id(profile, args["class_plan"])
    if not cp_id:
        raise ValueError(f"ClassPlan not found: {args['class_plan']}")
    tl_id = None
    if args.get("time_layout"):
        tl_id = _find_time_layout_id(profile, args["time_layout"])
        if not tl_id:
            raise ValueError(f"TimeLayout not found: {args['time_layout']}")
    res = IPC.call("create_temp_class_plan", {
        "class_plan_id": cp_id,
        "time_layout_id": tl_id,
        "enable_datetime": args.get("enable_datetime"),
        "create_temp_time_layout": bool(args.get("create_temp_time_layout", False)),
    })
    if res.get("ok"):
        IPC.call("save_live_profile")
    res["via"] = "ipc"
    return res


def tool_clear_temp_class_plan(_args: dict[str, Any]) -> dict[str, Any]:
    plugin_res = _call_plugin_tool("clear_temp_class_plan", {})
    if plugin_res is not None:
        plugin_res["via"] = "plugin"
        return plugin_res
    res = IPC.call("clear_temp_class_plan")
    if res.get("ok"):
        IPC.call("save_live_profile")
    res["via"] = "ipc"
    return res


def tool_convert_temp_to_std(args: dict[str, Any]) -> dict[str, Any]:
    cp_id = None
    if args.get("class_plan"):
        _, profile = _load_profile()
        cp_id = _find_class_plan_id(profile, args["class_plan"])
    return IPC.call("convert_temp_to_std", {"class_plan_id": cp_id})


def tool_setup_temp_class_plan_group(args: dict[str, Any]) -> dict[str, Any]:
    _, profile = _load_profile()
    grp_ref = args["group"]
    groups = profile.get("ClassPlanGroups", {})
    grp_id = grp_ref if grp_ref in groups else next((gid for gid, g in groups.items() if g.get("Name") == grp_ref), None)
    if not grp_id:
        raise ValueError(f"ClassPlanGroup not found: {grp_ref}")
    return IPC.call("setup_temp_class_plan_group", {
        "group_id": grp_id,
        "expire_datetime": args.get("expire_datetime"),
    })


def tool_clear_temp_class_plan_group(_args: dict[str, Any]) -> dict[str, Any]:
    return IPC.call("clear_temp_class_plan_group")


def tool_navigate_uri(args: dict[str, Any]) -> dict[str, Any]:
    uri = args.get("uri", "")
    if not uri.startswith("classisland://"):
        raise ValueError("URI must start with 'classisland://'")
    return IPC.call("navigate_uri", {"uri": uri})


# ---------------------------------------------------------------------------
# Tool registry & MCP schemas
# ---------------------------------------------------------------------------

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_current_status",
        "description": "获取 ClassIsland 当前实时状态（正在上课/课间休息/放学、当前科目、剩余时间、下节课、当前启用档案等）。优先通过实时 IPC 获取，离线时自动回退到本地计算。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_get_current_status,
    },
    {
        "name": "get_schedule_by_date",
        "description": "查询指定日期（默认今天）的完整课表与时间表安排，包含每节课时间、科目、教师、课间休息等。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "日期 YYYY-MM-DD，默认今天"},
                "profile": {"type": "string", "description": "档案文件名（可选，默认使用当前启用档案）"},
            },
        },
        "handler": tool_get_schedule_by_date,
    },
    {
        "name": "list_profiles",
        "description": "列出 data/Profiles 下的所有课表档案，并显示当前选中的档案。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_list_profiles,
    },
    {
        "name": "list_subjects",
        "description": "列出指定档案（默认当前档案）中的所有科目及其简称、教师名、是否户外课。",
        "inputSchema": {
            "type": "object",
            "properties": {"profile": {"type": "string", "description": "档案文件名（可选）"}},
        },
        "handler": tool_list_subjects,
    },
    {
        "name": "list_time_layouts",
        "description": "列出指定档案中的所有时间表（TimeLayouts）及其时间段明细。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string", "description": "档案文件名（可选）"},
                "include_slots": {"type": "boolean", "description": "是否包含时间段列表，默认 true"},
            },
        },
        "handler": tool_list_time_layouts,
    },
    {
        "name": "list_class_plans",
        "description": "列出指定档案中的所有课表（ClassPlans），含关联时间表、星期规则、单双周轮换与课程列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string", "description": "档案文件名（可选）"},
                "include_classes": {"type": "boolean", "description": "是否包含课程列表，默认 true"},
            },
        },
        "handler": tool_list_class_plans,
    },
    {
        "name": "get_settings",
        "description": "读取 ClassIsland 全局设置（Settings.json），支持按关键字搜索或指定键名列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keys": {"type": "array", "items": {"type": "string"}, "description": "要读取的设置键名列表"},
                "search": {"type": "string", "description": "按关键字过滤设置键名（不区分大小写）"},
            },
        },
        "handler": tool_get_settings,
    },
    {
        "name": "update_settings",
        "description": "修改 ClassIsland 全局设置（Settings.json），写入前自动创建 .bak 备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "updates": {"type": "object", "description": "要更新的键值对，如 {\"TimeOffsetSeconds\": 0, \"Opacity\": 0.7}"},
            },
            "required": ["updates"],
        },
        "handler": tool_update_settings,
    },
    {
        "name": "upsert_subject",
        "description": "新增或修改档案中的科目（名称、简称、任课教师、是否户外课），写入前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string", "description": "档案文件名（可选）"},
                "subject_id": {"type": "string", "description": "科目 GUID（可选，不填则按 name 匹配或新建）"},
                "name": {"type": "string", "description": "科目名称"},
                "initial": {"type": "string", "description": "科目简称（1字）"},
                "teacher_name": {"type": "string", "description": "任课教师"},
                "is_outdoor": {"type": "boolean", "description": "是否户外课程"},
            },
            "required": ["name"],
        },
        "handler": tool_upsert_subject,
    },
    {
        "name": "upsert_time_layout",
        "description": "创建或整体更新一个时间表（TimeLayout），写入前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string", "description": "档案文件名（可选）"},
                "time_layout_id": {"type": "string", "description": "时间表 GUID（可选）"},
                "name": {"type": "string", "description": "时间表名称"},
                "slots": {
                    "type": "array",
                    "description": "时间段列表",
                    "items": {
                        "type": "object",
                        "properties": {
                            "start_time": {"type": "string", "description": "HH:MM 或 HH:MM:SS"},
                            "end_time": {"type": "string", "description": "HH:MM 或 HH:MM:SS"},
                            "time_type": {"type": "integer", "description": "0=上课, 1=课间休息, 2=分割线"},
                            "break_name": {"type": "string"},
                            "is_hide_default": {"type": "boolean"},
                        },
                        "required": ["start_time", "end_time", "time_type"],
                    },
                },
            },
            "required": ["name"],
        },
        "handler": tool_upsert_time_layout,
    },
    {
        "name": "update_time_layout_slot",
        "description": "对现有时间表（按名称或 ID）的单个时间段进行修改、添加或删除，写入前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "time_layout": {"type": "string", "description": "时间表名称或 GUID"},
                "action": {"type": "string", "enum": ["update", "add", "delete"], "description": "操作类型"},
                "slot_index": {"type": "integer", "description": "时间段索引（从 0 开始）"},
                "start_time": {"type": "string"},
                "end_time": {"type": "string"},
                "time_type": {"type": "integer"},
                "break_name": {"type": "string"},
                "is_hide_default": {"type": "boolean"},
            },
            "required": ["time_layout", "action"],
        },
        "handler": tool_update_time_layout_slot,
    },
    {
        "name": "upsert_class_plan",
        "description": "创建或更新一个课表（ClassPlan），支持直接用科目名称列表设置课程，写入前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "class_plan_id": {"type": "string"},
                "name": {"type": "string", "description": "课表名称"},
                "time_layout": {"type": "string", "description": "关联的时间表名称或 GUID"},
                "weekday": {"type": "integer", "description": "0=周日, 1=周一 ... 6=周六"},
                "week_count_div": {"type": "integer", "description": "轮换周序号（0=每周, 1=第1周, 2=第2周...）"},
                "week_count_div_total": {"type": "integer", "description": "总轮换周数（0=不轮换, 2=双周轮换...）"},
                "is_enabled": {"type": "boolean"},
                "subjects": {"type": "array", "items": {"type": "string"}, "description": "按节次顺序排列的科目名称或 GUID 列表"},
            },
            "required": ["name"],
        },
        "handler": tool_upsert_class_plan,
    },
    {
        "name": "set_class_plan_lesson",
        "description": "快速修改或调换课表中的某一节课（如把第3节改为数学，或调换第2节和第4节），写入前自动备份。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "class_plan": {"type": "string", "description": "课表名称或 GUID"},
                "action": {"type": "string", "enum": ["set", "swap"], "description": "set=修改单节, swap=调换两节"},
                "lesson_number": {"type": "integer", "description": "第几节课（从 1 开始）"},
                "subject": {"type": "string", "description": "新科目名称或 GUID（action=set 时）"},
                "swap_with_lesson_number": {"type": "integer", "description": "要调换的目标节次（action=swap 时）"},
                "mark_changed": {"type": "boolean", "description": "是否标记为已调课，默认 true"},
                "is_enabled": {"type": "boolean"},
            },
            "required": ["class_plan", "action", "lesson_number"],
        },
        "handler": tool_set_class_plan_lesson,
    },
    {
        "name": "create_temp_class_plan",
        "description": "通过实时 IPC 在正在运行的 ClassIsland 中创建临时层课表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "class_plan": {"type": "string", "description": "源课表名称或 GUID"},
                "time_layout": {"type": "string", "description": "要使用的时间表名称或 GUID（可选）"},
                "enable_datetime": {"type": "string", "description": "预定启用时间 ISO 格式（可选）"},
                "create_temp_time_layout": {"type": "boolean", "description": "是否同时创建临时时间表"},
            },
            "required": ["class_plan"],
        },
        "handler": tool_create_temp_class_plan,
    },
    {
        "name": "clear_temp_class_plan",
        "description": "通过实时 IPC 清空当前临时层课表。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_clear_temp_class_plan,
    },
    {
        "name": "convert_temp_to_std",
        "description": "通过实时 IPC 将当前或指定的临时层课表转换为普通课表。",
        "inputSchema": {
            "type": "object",
            "properties": {"class_plan": {"type": "string", "description": "课表名称或 GUID（可选）"}},
        },
        "handler": tool_convert_temp_to_std,
    },
    {
        "name": "setup_temp_class_plan_group",
        "description": "通过实时 IPC 启用临时课表组。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "group": {"type": "string", "description": "课表群名称或 GUID"},
                "expire_datetime": {"type": "string", "description": "过期时间 ISO 格式（可选）"},
            },
            "required": ["group"],
        },
        "handler": tool_setup_temp_class_plan_group,
    },
    {
        "name": "clear_temp_class_plan_group",
        "description": "通过实时 IPC 清除当前临时课表组。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_clear_temp_class_plan_group,
    },
    {
        "name": "navigate_uri",
        "description": "通过实时 IPC 调用 ClassIsland URI 导航（例如 classisland://app/settings/general）。",
        "inputSchema": {
            "type": "object",
            "properties": {"uri": {"type": "string", "description": "classisland:// 开头的 URI"}},
            "required": ["uri"],
        },
        "handler": tool_navigate_uri,
    },
    {
        "name": "get_weather",
        "description": "获取 ClassIsland 缓存的当前天气与未来 7 天预报。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_get_weather,
    },
    {
        "name": "list_plugins",
        "description": "列出已安装的 ClassIsland 插件及其 manifest 信息。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_list_plugins,
    },
    {
        "name": "list_automations",
        "description": "列出 data/Config/Automations 中的自动化配置。",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_list_automations,
    },
    {
        "name": "get_recent_logs",
        "description": "读取 ClassIsland 最新日志文件的末尾若干行。",
        "inputSchema": {
            "type": "object",
            "properties": {"lines": {"type": "integer", "description": "返回最后多少行，默认 50"}},
        },
        "handler": tool_get_recent_logs,
    },
]

TOOL_MAP = {t["name"]: t for t in TOOLS}

RESOURCES = [
    {"uri": "classisland://status", "name": "当前实时状态", "mimeType": "application/json", "description": "ClassIsland 当前上课/课间状态与时间信息"},
    {"uri": "classisland://schedule/today", "name": "今日课表", "mimeType": "application/json", "description": "今天解析后的完整课表与时间表"},
    {"uri": "classisland://settings", "name": "全局设置摘要", "mimeType": "application/json", "description": "Settings.json 主要配置"},
    {"uri": "classisland://profile/current", "name": "当前档案科目与课表列表", "mimeType": "application/json", "description": "当前启用档案的科目与课表概览"},
]


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 loop
# ---------------------------------------------------------------------------

def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    try:
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
                    for t in TOOLS
                ]
            }
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if name not in TOOL_MAP:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
            try:
                out = TOOL_MAP[name]["handler"](arguments)
                result = {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                    "isError": False,
                }
            except Exception as exc:
                result = {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                }
        elif method == "resources/list":
            result = {"resources": RESOURCES}
        elif method == "resources/read":
            uri = params.get("uri", "")
            if uri == "classisland://status":
                data = tool_get_current_status({})
            elif uri == "classisland://schedule/today":
                data = tool_get_schedule_by_date({})
            elif uri == "classisland://settings":
                data = tool_get_settings({})
            elif uri == "classisland://profile/current":
                data = {
                    "subjects": tool_list_subjects({}),
                    "class_plans": tool_list_class_plans({"include_classes": False}),
                }
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": f"Resource not found: {uri}"}}
            result = {
                "contents": [
                    {"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False, indent=2)}
                ]
            }
        else:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except Exception as exc:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}


def main() -> None:
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
                continue
            resp = _handle_request(req)
            if resp is not None:
                _send(resp)
    finally:
        IPC._close_proc()


if __name__ == "__main__":
    main()

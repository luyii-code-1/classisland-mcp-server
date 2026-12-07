# ClassIsland MCP Server

> [!WARNING]
> **Work in Progress (WIP)**: This project is under active development. APIs, tool schemas, and plugin endpoints may change before v2.0.

An MCP (Model Context Protocol) server and native plugin for **[ClassIsland 2](https://github.com/ClassIsland/ClassIsland)**, enabling AI assistants to query and manage class schedules, time layouts, subjects, temporary class plans, and application settings via natural language.

---

## Architecture

This repository provides two complementary implementations:

| Mode | Location | Transport | How It Works |
| --- | --- | --- | --- |
| **Stdio MCP Server** | `mcp-server/` | `stdio` (JSON-RPC 2.0) | Zero-dependency Python 3.11+ server. Connects to a running ClassIsland instance via `ipc_bridge.ps1` (`ClassIsland.Shared.IPC.dll`), and reads/writes `data/Settings.json` & `data/Profiles/*.json` with automatic `.bak` backups. |
| **ClassIsland Plugin** | `mcp-plugin/` | HTTP (`http://127.0.0.1:50987/mcp`) | Native ClassIsland 2.1.x plugin (`PluginBase` + `IHostedService`). Runs inside ClassIsland's process with direct in-memory access to `IProfileService`, `ILessonsService`, `IExactTimeService`, and `IUriNavigationService`. |

---

## Features & Tools

### Stdio MCP Server (`mcp-server/server.py`) — 23 Tools & 4 Resources

#### Status & Schedule Query
- `get_current_status` — Get live class/break/after-school state, current subject, remaining time, and active profile (IPC first, local calculation fallback).
- `get_schedule_by_date` — Resolve the full timetable for today or any `YYYY-MM-DD` date (handling `OrderedSchedules`, `OverlayClassPlan`, `ClassPlanGroups`, and multi-week rotation).
- `list_profiles` — List all profiles in `data/Profiles/` and show the active one.
- `list_subjects` — List subjects (name, initial, teacher, outdoor flag).
- `list_time_layouts` — List time layouts (`TimeLayouts`) and their slots.
- `list_class_plans` — List class plans (`ClassPlans`), rules, and lessons.

#### TimeLayout, ClassPlan & Subject Management (Auto `.bak` Backup)
- `upsert_subject` — Create or update a subject.
- `upsert_time_layout` — Create or replace a `TimeLayout`.
- `update_time_layout_slot` — Add, update, or delete an individual slot in a `TimeLayout`.
- `upsert_class_plan` — Create or update a `ClassPlan` using subject names or GUIDs.
- `set_class_plan_lesson` — Quickly change or swap lessons in a `ClassPlan` by 1-based lesson number.

#### Live IPC Operations (via `ClassIsland.Shared.IPC.dll`)
- `create_temp_class_plan` — Create a temporary overlay class plan.
- `clear_temp_class_plan` — Clear the active temporary overlay class plan.
- `convert_temp_to_std` — Convert a temporary class plan to a standard class plan.
- `setup_temp_class_plan_group` — Enable a temporary class plan group.
- `clear_temp_class_plan_group` — Clear the active temporary class plan group.
- `navigate_uri` — Navigate ClassIsland using `classisland://` URIs.

#### Settings & System Info
- `get_settings` / `update_settings` — Read or update `data/Settings.json`.
- `get_weather` — Read cached weather & 7-day forecast.
- `list_plugins` — List installed plugins and their `manifest.yml`.
- `list_automations` — List automation configurations in `data/Config/Automations/`.
- `get_recent_logs` — Tail the latest log file in `data/Logs/`.

#### MCP Resources
- `classisland://status`
- `classisland://schedule/today`
- `classisland://settings`
- `classisland://profile/current`

---

## Quick Start

### 1. Stdio MCP Server (Python + PowerShell)

**Requirements:**
- Windows with ClassIsland 2.x
- Python 3.10+ (no third-party `pip` packages required)
- PowerShell 7 (`pwsh`) for live IPC bridge

Add to your MCP client configuration (see `mcp-server/mcp_config.example.json`):

```json
{
  "mcpServers": {
    "classisland": {
      "command": "python",
      "args": [
        "C:\\path\\to\\classisland-mcp-server\\mcp-server\\server.py"
      ],
      "env": {
        "CLASSISLAND_DIR": "C:\\path\\to\\ClassIsland"
      }
    }
  }
}
```

### 2. ClassIsland Native Plugin (`mcp-plugin/`)

The plugin runs an embedded HTTP MCP endpoint inside ClassIsland:
- Health check: `GET http://127.0.0.1:50987/health`
- JSON-RPC MCP endpoint: `POST http://127.0.0.1:50987/mcp`

**Build & Install:**
```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\mcp-plugin\build.ps1 -ClassIslandDir "C:\path\to\ClassIsland"
```
This compiles `ClassIsland.McpPlugin.dll` against ClassIsland's assemblies and deploys `ClassIsland.McpPlugin.dll` + `manifest.yml` into `<ClassIslandDir>\data\Plugins\classisland.mcp.plugin\`. Restart ClassIsland to load the plugin.

---

## License

[MIT](LICENSE)

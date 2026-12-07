using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Threading;
using ClassIsland.Core.Abstractions;
using ClassIsland.Core.Abstractions.Services;
using ClassIsland.Core.Attributes;
using ClassIsland.Shared.Models.Profile;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;

namespace ClassIsland.McpPlugin;

[PluginEntrance]
public class Plugin : PluginBase
{
    public override void Initialize(HostBuilderContext context, IServiceCollection services)
    {
        services.AddHostedService<McpHttpHostedService>();
    }
}

public sealed class McpHttpHostedService : IHostedService, IDisposable
{
    private const string Prefix = "http://127.0.0.1:50987/";
    private readonly IProfileService _profileService;
    private readonly ILessonsService _lessonsService;
    private readonly IExactTimeService _exactTimeService;
    private readonly IUriNavigationService _uriNavService;

    private HttpListener? _listener;
    private CancellationTokenSource? _cts;
    private Task? _listenTask;

    public McpHttpHostedService(
        IProfileService profileService,
        ILessonsService lessonsService,
        IExactTimeService exactTimeService,
        IUriNavigationService uriNavService)
    {
        _profileService = profileService;
        _lessonsService = lessonsService;
        _exactTimeService = exactTimeService;
        _uriNavService = uriNavService;
    }

    public Task StartAsync(CancellationToken cancellationToken)
    {
        try
        {
            _cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            _listener = new HttpListener();
            _listener.Prefixes.Add(Prefix);
            _listener.Start();
            _listenTask = Task.Run(() => ListenLoopAsync(_cts.Token), _cts.Token);
        }
        catch (Exception)
        {
            // Ignore port binding errors so ClassIsland startup is never blocked
        }
        return Task.CompletedTask;
    }

    public async Task StopAsync(CancellationToken cancellationToken)
    {
        try
        {
            _cts?.Cancel();
            _listener?.Stop();
            if (_listenTask != null)
            {
                await Task.WhenAny(_listenTask, Task.Delay(1000, cancellationToken));
            }
        }
        catch (Exception)
        {
        }
    }

    public void Dispose()
    {
        _cts?.Dispose();
        _listener?.Close();
    }

    private async Task ListenLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested && _listener != null && _listener.IsListening)
        {
            HttpListenerContext? ctx = null;
            try
            {
                ctx = await _listener.GetContextAsync();
                _ = Task.Run(() => HandleRequestAsync(ctx), ct);
            }
            catch (HttpListenerException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception)
            {
                // Continue listening
            }
        }
    }

    private async Task HandleRequestAsync(HttpListenerContext ctx)
    {
        var req = ctx.Request;
        var resp = ctx.Response;
        resp.ContentEncoding = Encoding.UTF8;

        try
        {
            if (req.HttpMethod == "GET" && req.Url?.AbsolutePath == "/health")
            {
                await WriteJsonAsync(resp, 200, new { ok = true, plugin = "classisland.mcp.plugin", version = "1.0.0" });
                return;
            }

            if (req.HttpMethod == "POST" && req.Url?.AbsolutePath == "/mcp")
            {
                using var reader = new StreamReader(req.InputStream, Encoding.UTF8);
                var body = await reader.ReadToEndAsync();
                var node = JsonNode.Parse(body);
                if (node == null)
                {
                    await WriteJsonAsync(resp, 400, new { jsonrpc = "2.0", error = new { code = -32700, message = "Parse error" } });
                    return;
                }

                var rpcResp = await HandleRpcAsync(node);
                if (rpcResp == null)
                {
                    resp.StatusCode = 204;
                    resp.Close();
                    return;
                }

                await WriteJsonAsync(resp, 200, rpcResp);
                return;
            }

            resp.StatusCode = 404;
            resp.Close();
        }
        catch (Exception ex)
        {
            try
            {
                await WriteJsonAsync(resp, 500, new { ok = false, error = ex.Message });
            }
            catch (Exception)
            {
                resp.Close();
            }
        }
    }

    private static async Task WriteJsonAsync(HttpListenerResponse resp, int statusCode, object obj)
    {
        resp.StatusCode = statusCode;
        resp.ContentType = "application/json; charset=utf-8";
        var json = JsonSerializer.Serialize(obj);
        var bytes = Encoding.UTF8.GetBytes(json);
        resp.ContentLength64 = bytes.Length;
        await resp.OutputStream.WriteAsync(bytes, 0, bytes.Length);
        resp.Close();
    }

    private async Task<object?> HandleRpcAsync(JsonNode node)
    {
        var idNode = node["id"];
        var method = node["method"]?.GetValue<string>() ?? "";
        var p = node["params"]?.AsObject();

        if (idNode == null || method == "notifications/initialized")
        {
            return null;
        }

        object? idVal = idNode is JsonValue v && v.TryGetValue<long>(out var l) ? l : idNode.ToString();

        try
        {
            object result = method switch
            {
                "initialize" => new
                {
                    protocolVersion = "2024-11-05",
                    capabilities = new { tools = new { } },
                    serverInfo = new { name = "classisland-mcp-plugin", version = "1.0.0" }
                },
                "ping" => new { },
                "tools/list" => new { tools = GetToolDefinitions() },
                "tools/call" => await CallToolAsync(
                    p?["name"]?.GetValue<string>() ?? "",
                    p?["arguments"]?.AsObject() ?? new JsonObject()),
                _ => throw new KeyNotFoundException($"Method not found: {method}")
            };

            return new { jsonrpc = "2.0", id = idVal, result };
        }
        catch (KeyNotFoundException ex)
        {
            return new { jsonrpc = "2.0", id = idVal, error = new { code = -32601, message = ex.Message } };
        }
        catch (Exception ex)
        {
            return new { jsonrpc = "2.0", id = idVal, error = new { code = -32603, message = ex.Message } };
        }
    }

    private static object[] GetToolDefinitions() => new object[]
    {
        new
        {
            name = "get_current_status",
            description = "获取 ClassIsland 内存中的实时上课状态、当前科目、剩余时间与下节课。",
            inputSchema = new { type = "object", properties = new { } }
        },
        new
        {
            name = "list_subjects",
            description = "列出当前档案中的所有科目。",
            inputSchema = new { type = "object", properties = new { } }
        },
        new
        {
            name = "upsert_subject",
            description = "在内存中新增或修改科目并保存档案。",
            inputSchema = new
            {
                type = "object",
                properties = new
                {
                    name = new { type = "string" },
                    initial = new { type = "string" },
                    teacher_name = new { type = "string" },
                    is_outdoor = new { type = "boolean" }
                },
                required = new[] { "name" }
            }
        },
        new
        {
            name = "set_class_plan_lesson",
            description = "在内存中直接修改或调换课表中的某一节课并保存（立即生效）。",
            inputSchema = new
            {
                type = "object",
                properties = new
                {
                    class_plan = new { type = "string" },
                    action = new { type = "string" },
                    lesson_number = new { type = "integer" },
                    subject = new { type = "string" },
                    swap_with_lesson_number = new { type = "integer" }
                },
                required = new[] { "class_plan", "action", "lesson_number" }
            }
        },
        new
        {
            name = "update_time_layout_slot",
            description = "在内存中修改时间表的某个时间段并保存（立即生效）。",
            inputSchema = new
            {
                type = "object",
                properties = new
                {
                    time_layout = new { type = "string" },
                    slot_index = new { type = "integer" },
                    start_time = new { type = "string" },
                    end_time = new { type = "string" }
                },
                required = new[] { "time_layout", "slot_index" }
            }
        },
        new
        {
            name = "create_temp_class_plan",
            description = "在 UI 线程安全创建临时层课表（可指定时间表、启用日期与是否创建临时时间表）并保存档案。",
            inputSchema = new
            {
                type = "object",
                properties = new
                {
                    class_plan = new { type = "string" },
                    time_layout = new { type = "string" },
                    enable_datetime = new { type = "string" },
                    create_temp_time_layout = new { type = "boolean" }
                },
                required = new[] { "class_plan" }
            }
        },
        new
        {
            name = "clear_temp_class_plan",
            description = "清空临时层课表并保存档案。",
            inputSchema = new { type = "object", properties = new { } }
        },
        new
        {
            name = "navigate_uri",
            description = "通过 classisland:// URI 导航。",
            inputSchema = new
            {
                type = "object",
                properties = new { uri = new { type = "string" } },
                required = new[] { "uri" }
            }
        }
    };

    private async Task<object> CallToolAsync(string name, JsonObject args)
    {
        try
        {
            object data = name switch
            {
                "get_current_status" => await Dispatcher.UIThread.InvokeAsync(() => new
                {
                    profile_path = _profileService.CurrentProfilePath,
                    local_time = _exactTimeService.GetCurrentLocalDateTime().ToString("yyyy-MM-dd HH:mm:ss"),
                    is_class_plan_loaded = _lessonsService.IsClassPlanLoaded,
                    is_class_plan_enabled = _lessonsService.IsClassPlanEnabled,
                    current_state = _lessonsService.CurrentState.ToString(),
                    current_selected_index = _lessonsService.CurrentSelectedIndex,
                    current_subject = _lessonsService.CurrentSubject?.Name,
                    next_class_subject = _lessonsService.NextClassSubject?.Name,
                    on_class_left_time = _lessonsService.OnClassLeftTime.ToString(),
                    on_breaking_left_time = _lessonsService.OnBreakingTimeLeftTime.ToString(),
                    current_class_plan = _lessonsService.CurrentClassPlan?.Name
                }),
                "list_subjects" => await Dispatcher.UIThread.InvokeAsync(() =>
                    _profileService.Profile.Subjects.Select(kv => new
                    {
                        id = kv.Key.ToString(),
                        name = kv.Value.Name,
                        initial = kv.Value.Initial,
                        teacher_name = kv.Value.TeacherName,
                        is_outdoor = kv.Value.IsOutDoor
                    }).ToList()),
                "upsert_subject" => await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    var sName = args["name"]!.GetValue<string>();
                    var existing = _profileService.Profile.Subjects.FirstOrDefault(kv => kv.Value.Name == sName);
                    var subj = existing.Value ?? new Subject { Name = sName, Initial = sName.Length > 0 ? sName[..1] : "新" };
                    if (args["initial"] != null) subj.Initial = args["initial"]!.GetValue<string>();
                    if (args["teacher_name"] != null) subj.TeacherName = args["teacher_name"]!.GetValue<string>();
                    if (args["is_outdoor"] != null) subj.IsOutDoor = args["is_outdoor"]!.GetValue<bool>();
                    var sid = existing.Value != null ? existing.Key : Guid.NewGuid();
                    if (existing.Value == null) _profileService.Profile.Subjects[sid] = subj;
                    _profileService.SaveProfile();
                    return new { ok = true, subject_id = sid.ToString(), name = subj.Name };
                }),
                "set_class_plan_lesson" => await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    var cpRef = args["class_plan"]!.GetValue<string>();
                    var cpEntry = FindClassPlan(cpRef);
                    var action = args["action"]!.GetValue<string>();
                    var idx = args["lesson_number"]!.GetValue<int>() - 1;
                    var classes = cpEntry.Value.Classes;
                    if (idx < 0 || idx >= classes.Count) throw new ArgumentOutOfRangeException(nameof(idx));
                    if (action == "swap")
                    {
                        var idx2 = args["swap_with_lesson_number"]!.GetValue<int>() - 1;
                        if (idx2 < 0 || idx2 >= classes.Count) throw new ArgumentOutOfRangeException(nameof(idx2));
                        (classes[idx], classes[idx2]) = (classes[idx2], classes[idx]);
                        classes[idx].IsChangedClass = true;
                        classes[idx2].IsChangedClass = true;
                    }
                    else
                    {
                        var subjRef = args["subject"]!.GetValue<string>();
                        var sid = FindSubjectId(subjRef);
                        classes[idx].SubjectId = sid;
                        classes[idx].IsChangedClass = true;
                    }
                    _profileService.SaveProfile();
                    return new { ok = true, class_plan = cpEntry.Value.Name };
                }),
                "update_time_layout_slot" => await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    var tlRef = args["time_layout"]!.GetValue<string>();
                    var tlEntry = _profileService.Profile.TimeLayouts.FirstOrDefault(
                        kv => kv.Key.ToString() == tlRef || kv.Value.Name == tlRef);
                    if (tlEntry.Value == null) throw new KeyNotFoundException($"TimeLayout not found: {tlRef}");
                    var idx = args["slot_index"]!.GetValue<int>();
                    var slot = tlEntry.Value.Layouts[idx];
                    if (args["start_time"] != null) slot.StartTime = TimeSpan.Parse(args["start_time"]!.GetValue<string>());
                    if (args["end_time"] != null) slot.EndTime = TimeSpan.Parse(args["end_time"]!.GetValue<string>());
                    _profileService.SaveProfile();
                    return new { ok = true, time_layout = tlEntry.Value.Name, slot_index = idx };
                }),
                "create_temp_class_plan" => await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    var cpEntry = FindClassPlan(args["class_plan"]!.GetValue<string>());
                    Guid? tlId = null;
                    if (args["time_layout"] != null && !string.IsNullOrWhiteSpace(args["time_layout"]!.GetValue<string>()))
                    {
                        var tlRef = args["time_layout"]!.GetValue<string>();
                        var tlEntry = _profileService.Profile.TimeLayouts.FirstOrDefault(
                            kv => kv.Key.ToString() == tlRef || kv.Value.Name == tlRef);
                        if (tlEntry.Value == null) throw new KeyNotFoundException($"TimeLayout not found: {tlRef}");
                        tlId = tlEntry.Key;
                    }
                    DateTime? enableDt = null;
                    if (args["enable_datetime"] != null && !string.IsNullOrWhiteSpace(args["enable_datetime"]!.GetValue<string>()))
                    {
                        enableDt = DateTime.Parse(args["enable_datetime"]!.GetValue<string>()).Date;
                    }
                    var createTl = args["create_temp_time_layout"]?.GetValue<bool>() ?? false;
                    var res = _profileService.CreateTempClassPlan(cpEntry.Key, tlId, enableDt, createTl);
                    _profileService.SaveProfile();
                    return new { ok = res != null, temp_class_plan_id = res?.ToString() };
                }),
                "clear_temp_class_plan" => await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    _profileService.ClearTempClassPlan();
                    _profileService.SaveProfile();
                    return new { ok = true };
                }),
                "navigate_uri" => await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    var uri = new Uri(args["uri"]!.GetValue<string>());
                    _uriNavService.NavigateWrapped(uri);
                    return new { ok = true, uri = uri.ToString() };
                }),
                _ => throw new KeyNotFoundException($"Unknown tool: {name}")
            };

            return new
            {
                content = new[] { new { type = "text", text = JsonSerializer.Serialize(data) } },
                isError = false
            };
        }
        catch (Exception ex)
        {
            return new
            {
                content = new[] { new { type = "text", text = $"Error: {ex.Message}" } },
                isError = true
            };
        }
    }

    private KeyValuePair<Guid, ClassPlan> FindClassPlan(string cpRef)
    {
        var entry = _profileService.Profile.ClassPlans.FirstOrDefault(
            kv => kv.Key.ToString() == cpRef || kv.Value.Name == cpRef);
        if (entry.Value == null) throw new KeyNotFoundException($"ClassPlan not found: {cpRef}");
        return entry;
    }

    private Guid FindSubjectId(string subjRef)
    {
        var entry = _profileService.Profile.Subjects.FirstOrDefault(
            kv => kv.Key.ToString() == subjRef || kv.Value.Name == subjRef || kv.Value.Initial == subjRef);
        if (entry.Value == null) throw new KeyNotFoundException($"Subject not found: {subjRef}");
        return entry.Key;
    }
}

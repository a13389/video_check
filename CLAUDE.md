# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概述

这是一个 Python + Vue 视频行为检测项目，同时提供 FastAPI 在线服务、Vue 3 网页界面和命令行工具：使用 `ffprobe` 读取视频时长、用 `ffmpeg` 抽取并缩放 JPEG 帧，再通过 OpenAI 兼容的视觉模型接口检测用户指定的行为，最后生成 JSON 报告。支持 DashScope（默认）和 Gemini。除单行为检测外，还提供多行为家庭时间线，以及结合预定义行为、开放描述兜底和自适应采样的全天活动摘要。

程序分析的是离散抽帧图片，不处理音频，也不直接分析连续视频；模型结果用于辅助审核。

历史设计文档与实施计划分别保存在 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`，修改相关子系统前可先查阅既有决策。

## 常用命令

以下命令在项目根目录执行。当前发布基线为 Python 3.13、Node.js 22。若使用现有虚拟环境，可将 `python` 和 `uvicorn` 分别替换为 `.venv/bin/python` 和 `.venv/bin/uvicorn`。当前目录未初始化 Git；不要自行执行 `git init`、提交或推送。开源发布前必须阅读 `RELEASE.md` 中的已验证范围、未验证事项和 GitHub 待办；贡献与安全规则分别见 `CONTRIBUTING.md`、`SECURITY.md`。

安装锁定的运行依赖，并确保系统 `PATH` 中同时存在 `ffmpeg` 和 `ffprobe`：

```bash
python -m pip install -r requirements.lock
```

`requirements.txt` 和 `requirements-dev.txt` 声明直接依赖，`.lock` 文件用于可复现安装；修改依赖时必须同步更新锁文件并重新验证，不能只改其中一个文件。

CLI 需要在 `.env` 中配置 `DASHSCOPE_API_KEY` 或 `GEMINI_API_KEY`，终端中已有的同名环境变量优先于 `.env`。网页端也可在启动后通过“模型配置”页面保存服务商、模型和 API Key，无需依赖 `.env`。SQLite 中的密钥未加密；配置接口没有登录认证，绑定 `0.0.0.0` 时只能部署在可信网络，不应直接暴露到公网。

安装前端依赖并构建，随后 FastAPI 会在 8000 端口同时提供网页和 API：

```bash
npm --prefix frontend ci
npm --prefix frontend run build
uvicorn app:app --host 127.0.0.1 --port 8000
```

前后端分离开发时，保持 FastAPI 运行，再执行 `npm --prefix frontend run dev`，访问 `http://127.0.0.1:5173/`。Vite 将 `/detect`、`/health`、`/settings`、`/behaviors`、`/timeline` 和 `/evidence` 代理到 8000，无需 CORS。前端源码位于 `frontend/src`；`frontend/src/api/timeline.js` 是各页面共用的 API 客户端（行为、会话、任务、历史、导出），页面组件不应直接 `fetch`。组件测试位于 `frontend/tests`，API 客户端测试位于 `frontend/tests/api`。

开发时可在 FastAPI 启动命令后追加 `--reload`。交互式文档为 `/docs`，健康检查为 `GET /health`，视频检测为 `POST /detect`。模型配置通过 `GET /settings` 读取，通过 `POST /settings/configurations` 新增，通过 `PUT /settings/configurations/{id}` 编辑，通过 `PUT /settings/configurations/{id}/activate` 启用，连通性测试通过 `POST /settings/configurations/{id}/test` 触发（用该行已保存密钥发一次最小文本请求，只返回 `ok` 与 `message`，请求发出后无论成败都是 200，配置不存在 404、无已保存密钥 422）；`PUT /settings` 是保留给旧调用方的兼容接口。

调用在线检测接口：

```bash
curl -X POST "http://127.0.0.1:8000/detect" \
  -F "video=@视频.mp4" \
  -F "behavior=有人摔倒" \
  -F "segment=15" \
  -F "fps=1" \
  -F "workers=4"
```

运行原命令行工具：

```bash
python video_check.py 视频.mp4 --behavior "有人摔倒"
python video_check.py 视频.mp4 --behavior "有人翻越围栏" \
  --provider gemini --segment 10 --fps 1
```

CLI 常用参数：`--model` 覆盖默认模型，`--segment` 设置分段秒数（默认 15），`--fps` 设置抽帧频率（默认 1），`--workers` 设置并发请求数（默认 4），`-o/--output` 设置报告路径（默认 `result.json`）。

安装锁定的测试依赖并运行后端、前端测试：

```bash
python -m pip install -r requirements-dev.lock
python -m unittest discover -s tests -v
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
```

GitHub Actions 配置位于 `.github/workflows/ci.yml`，依赖更新配置位于 `.github/dependabot.yml`。托管 CI 是否实际通过不能由本地静态检查推断，发布状态以 `RELEASE.md` 和实际 GitHub 运行结果为准。

运行单个测试文件或单个测试方法：

```bash
python -m unittest discover -s tests -p 'test_api.py' -v
python -m unittest tests.test_api.ApiTests.test_health -v
npm --prefix frontend test -- tests/App.spec.js
npm --prefix frontend test -- tests/App.spec.js -t '上传视频和参数并渲染返回报告'
```

后端测试通过 mock 替代模型请求和外部进程，不访问真实 API，也不消耗 API 额度；前端使用 Vitest + jsdom。后端测试将 `video_checker.settings.DATABASE_PATH` 替换为临时数据库、`video_checker.evidence_store.EVIDENCE_ROOT` 指向临时目录，新增后端测试必须保持这种隔离，不能读写开发者的真实 `video_check.db` 或 `data/event_evidence/`。前端通过 `npm --prefix frontend run build` 构建，项目当前未配置统一的 lint 或格式化命令。

六个页面及全局导航的视觉改动除运行 Vitest 和生产构建外，还应以 1440×1100 与 390×844 视口做真实浏览器检查，覆盖页面、详情和弹窗；检查根级横纵溢出、内部滚动可达性、操作按钮、控制台错误及键盘焦点。修改共享响应式规则时补查 761–1100px 中间宽度。
真实浏览器验收必须 mock API 与摄像头，不访问真实模型或数据库；同时检查 `documentElement` 和 `body` 的根溢出，并实际滚动内部容器到末尾，不能只凭 `overflow: hidden` 或元素可见判断内容可达。

jsdom 不提供完整的原生 Tab 导航；组件测试只验证首尾 Tab/Shift+Tab 圈定、焦点恢复和折叠字段不渲染，`details/summary` 的中间 Tab 顺序必须通过真实 Chrome 检查，不要在 `handleKeydown` 中模拟完整浏览器导航。
`frontend/tests/testUtils.js` 的 `mount()` 返回最外层 `data-v-app` 挂载容器，不是组件根节点；断言组件父子结构时先查询页面根类，不要直接用 `wrapper.element` 比较组件内部的 `parentElement`。

## 核心架构与数据流

1. **后端入口**：CLI 实现在 `video_checker/cli.py`（`main()`/`create_parser()`），`video_check.py` 只是加载 `.env` 并重导出公共函数的入口包装（兼容 `from video_check import ...`）；`app.py` 提供 FastAPI ASGI 应用。两个入口都加载与各自同目录的 `.env`。
2. **Vue 网页**：`frontend/src/App.vue` 通过 `currentPage` 条件切换原检测页、模型配置、行为管理、家庭时间线、全天时间线和历史页（未使用 Vue Router）。桌面端使用约 240px 固定左侧栏，760px 以下使用移动抽屉；`App.vue` 统一维护抽屉状态、焦点和背景滚动，并通过 `setModalOpen` 接收页面弹窗状态以隔离背景导航。原 `CameraDetection.vue`、`TimelineDetectionPage.vue` 与 `DailyActivityPage.vue` 共用 `composables/useCameraCapture.js`，保持权限、抽帧、有界并发和资源释放一致；家庭时间线与全天时间线还可选择服务端 RTSP 拉流，并通过共用的 `RtspSourceModal.vue` 管理脱敏源配置，RTSP 会话不经过浏览器采帧 composable。`BehaviorManagementPage.vue` 管理自定义行为，`TimelineView.vue` 用统一紧凑审核表格合并事件、候选和未知区间，`EventDetail.vue` 展示截图与证据，`TimelineHistoryPage.vue` 管理历史、当日汇总、保留设置与导出。开发环境通过 Vite 代理请求后端；生产构建后，`api.py` 仅在 `frontend/dist` 存在时将 `StaticFiles(html=True)` 挂载到根路径。挂载位于 API 路由之后，因此 `/detect`、`/health`、`/settings`、`/behaviors`、`/timeline`、`/evidence` 和文档路由优先；`/timeline/rtsp/*` 已属 `/timeline` 前缀，无需另加代理或挂载项。前端修改必须重新构建才能更新 8000 端口的页面；如果服务启动时 `dist` 尚不存在，首次构建后还需重启 ASGI 进程才会完成挂载。
3. **在线接口**：`video_checker/api.py` 定义 `POST /detect`、摄像头分段 `POST /detect/camera/segment`、`GET/PUT /settings`，以及模型配置的新增、编辑和启用路由 `/settings/configurations...`。视频检测接口接收 multipart 视频及检测参数，上传内容写入随机临时目录，不将用户文件名用作服务端路径；摄像头接口直接接收浏览器有序 JPEG 和会话时间窗口，不运行 ffprobe/ffmpeg。摄像头上传的共享校验与临时文件写入在 `video_checker/camera_uploads.py`（256 帧/单帧 5 MiB/总计 50 MiB 上限常量）。检测结束后直接返回报告，报告中的 `video` 保留原始文件名或“本机摄像头”。同步 `def` 端点由 FastAPI 在线程池中运行，避免阻塞事件循环。配置接口用 Pydantic 响应模型限制返回字段，避免密钥原文泄露。`video_checker/timeline_api.py` 另提供 `GET/PUT /timeline/rtsp/source` 与 `POST /timeline/rtsp/source/test`；连通性测试对流探测成败均返回 200 `{ok,message}`，未配置返回 404，ffmpeg 不可用返回 503。
4. **共用检测流程**：`video_checker/detector.py` 串起视频预处理、并发分析和报告组装。CLI 通过状态和进度回调打印信息并保存 JSON；在线服务不写结果文件，也不打印逐段进度。
5. **服务商解析**：`video_checker/config.py` 中的 `resolve_provider` 为 CLI 解析环境变量配置；在线服务使用 `resolve_online_provider`，优先读取 `video_checker/settings.py` 管理的本地 SQLite 当前配置，未保存密钥时才回退到环境变量。`provider_settings` 使用独立整数 ID，允许同一服务商保存多个模型；旧版按服务商设主键的数据表会自动迁移。`GET /settings` 的 `configurations` 返回全部已保存项，旧 `providers` 字段和 `PUT /settings` 保持兼容。响应只包含 `has_api_key` 和 `api_key_masked` 脱敏摘要，不得返回 `api_key` 原文。默认数据库为项目根目录的 `video_check.db`，可用 `VIDEO_CHECK_SETTINGS_DB` 覆盖。错误通过 `ProviderConfigError` 抛出，CLI 将其转换为退出提示，API 将其转换为 503，避免 Web 请求被 `sys.exit` 中断。
6. **视频预处理**：`video_checker/media.py` 调用 `ffprobe` 和 `ffmpeg`。帧文件名序号决定顺序，时间戳按 `帧序号 / fps` 估算，并非读取原始 PTS。帧按 `[start, end)` 的半开时间窗口分段，只保留含帧的段。
7. **模型分析**：`video_checker/analysis.py` 将每段均匀抽样到最多 16 帧，编码为 Base64 data URL，通过 OpenAI Chat Completions 兼容协议发送。各段由 `ThreadPoolExecutor` 并发处理，结果按请求完成顺序返回。
8. **报告生成**：`video_checker/report.py` 将乱序结果按 `start` 排序，区分命中段与全部分段，再以 UTF-8、保留中文的格式化 JSON 写出。
9. **家庭时间线**：`behaviors.py` 负责行为校验、`DEFAULT_TEMPLATES` 与历史快照，`behavior_store.py` 负责 SQLite 持久化与版本化；时间线 HTTP 接口的 Pydantic 输入模型集中在 `timeline_schemas.py`（`POST /timeline/daily/detect` 的 multipart 字段说明见该模块 docstring）；`multi_analysis.py` 对一个窗口的 1～8 个行为只发起一次模型请求，严格校验完整 UUID 集合，并要求每项 `behavior_name` 与该 UUID 对应的行为名称完全一致，防止多行为证据错配。`timeline_service.py` 管理会话快照、幂等窗口、30 秒 running 心跳过期、400 秒 stopping 宽限和事件同步；`timeline_events.py` 是确定性纯函数，区分正式事件、待确认候选和未知区间。`evidence_store.py` 只保存实际送检帧，持续事件最多 6 张、短时事件最多 3 张、候选 1 张，默认目录 `data/event_evidence/`、上限 2 GiB。`timeline_export.py` 导出无绝对路径的 JSON/CSV/ZIP；`timeline_api.py` 承载新路由。家庭 RTSP 会话通过 `POST /timeline/sessions/rtsp` 创建并启动（201，返回以 `id` 标识的完整会话 dict），`GET /timeline/sessions?source=` 可按来源筛选会话。保留期为 7/30/90 天，应用启动和创建会话时执行有节流的维护，物理删除失败保留在 `pending_file_deletions` 中重试。
10. **全天活动摘要**：`daily_windowing.py` 根据连续、短时和开放兜底命中建议下一窗口，并保持 `segment × fps <= 256`；`daily_job.py` 用持久化 `daily_detection_jobs`、FastAPI 后台任务和线程池执行离线视频检测，复用会话、观察和证据存储。`POST /timeline/daily/detect` 创建任务，`GET /timeline/daily/jobs/{id}` 查询进度，`GET .../result` 读取完成结果，`POST /timeline/daily/camera/segment` 与 `GET /timeline/daily/sessions/{id}` 返回统一摄像头摘要；`POST /timeline/daily/rtsp` 创建并启动全天 RTSP 会话（201），返回初始全天摘要及 `session_id`。`DailyActivityPage.vue` 负责上传、摄像头、任务轮询和候选操作。全天检测的行为集合为行为管理中全部启用行为（内置 + 自定义，`behavior_store.get_enabled_behavior_ids()`，前端 `listBehaviors()`），不再使用固定 daily 模板，`timeline.js` 的 daily UUID 硬编码已移除；每日汇总仍按行为快照 `include_daily_summary` 过滤。启用行为超过 8 个时不得启动检测：后端 `submit_daily_detection` 抛 `ValueError`（422），前端提示“启用中的行为超过 8 个（N 个），请到行为管理精简后再检测”并禁用开始按钮；零启用前端提示“暂无启用中的行为，请到行为管理启用后再检测”（后端保留“没有启用的全天行为，请先在行为管理中启用后再检测”）。摄像头 `beforeCapture` 启动会话前必须复查最新启用行为列表，0 个或超过 8 个时抛错不创建会话。全天页面顶部以 chips 展示本次检测包含的行为名称，开始前标签为“将要检测的行为”，开始后为“检测的行为”（含进行中、失败与已出结果）。
11. **RTSP 子系统**：`rtsp_source.py` 在同一 SQLite 的 `rtsp_source` 单行表保存归一化地址与独立用户名、密码，URL 内嵌 userinfo 会拆出并剥离，显式字段与内嵌凭据冲突返回 422；`password=None` 保留原密码、`password=""` 清除密码，`username`/`note` 为整体替换。`get_rtsp_source_public` 只返回脱敏摘要，绝不返回明文密码或带 userinfo 的 URL；可能复述 userinfo 的 URL 解析 `ValueError` 必须转成不链出原文的 `RtspSourceError("RTSP 地址格式无效")`。配置弹窗提供“清除已保存凭据”勾选，显式提交 `username=null`、`password=""`（地址不得再含 userinfo），与密码留空保留区分。`rtsp_capture.py` 提供 `build_input_url`、`probe_rtsp_stream`、`RtspStream`、`ReconnectingFrameSource`、`start_rtsp_session`、`stop_rtsp_session` 和 `get_rtsp_status`；ffmpeg 以 `-rtsp_transport tcp` 拉流，鉴权 URL 仅在内存中拼入 userinfo 供子进程 argv 使用，不写 SQLite、日志或响应。断流按 1 秒起、60 秒封顶的指数退避重连，缺口窗口记录 `error_detail`；短读超时本身不立即断流，但无帧 watchdog 默认按 FPS 取约 10 个名义帧间隔并限制在 5～60 秒（`no_frame_timeout` 可注入），持续无帧即使没有 EOF 也必须转为重连。待分析队列上限为 `2*workers`，窗口在 `record_segment` 返回后删除原始帧。服务端心跳 keeper 维持会话并在停止时有界 join，全天分支消费 `record_segment` 返回的 `next_window` 推进自适应窗口；所需结果未返回时分配必须回退 base，错误/跳过重置以代际优先于乱序旧成功结果。`StopPayload` 的两个 offset 均改为可选，RTSP 停止由一次 `/stop` 调用完成停止分配、等待在途分析、`stop_session → finish_session` 和清理并忽略 offset；停止/收尾失败保留 runner 注册供同一路由重试（已 stopping 时只重试 finish），完整成功后才注销和清理。`/finish` 对 RTSP 会话返回 409，浏览器路径仍要求两个 offset。启动维护 `startup_rtsp_maintenance` 将无本进程 runner 的 running/stopping RTSP 行标 `interrupted` 并清理遗留 `rtsp-session-*` 目录，保留已注册 runner，不自动续跑；同源启动的 create→替代/排空→注册→start 在探测后整体串行，spawn/start 失败立即中断新会话。

上传视频和抽帧图片都位于临时目录中。同步 `/detect` 的所有模型帧读取必须在 `detector.detect_video` 的临时目录上下文退出前完成，API 返回后清理上传文件；全天离线任务的上传文件由 `daily_job.py` 在任务完成、失败或启动时清理孤儿任务后删除，不能在后台线程仍读取时提前清理。

## 需要保持的行为约定

- 原 CLI 参数和 `result.json` 报告结构保持兼容，在线接口复用相同报告结构。报告包含 `video`、`behavior`、`provider`、`model`、`total_segments`、`hits`、`hit_time_ranges` 和 `all_segments`；修改结构时同步检查 CLI 与 API 测试。
- 模型回复必须在 `analysis.py` 中按白名单规范化：`start`、`end` 始终采用程序计算的分段值，不能通过展开模型字典覆盖；只有布尔值 `True` 才算命中，`report.py` 也保持严格判断；`evidence` 和 `confidence` 需转换为可安全展示的文本，非法 `found` 类型按分段解析失败处理。
- 网页检测不传 `provider` 和 `model`，而是使用 SQLite 中按配置 ID 启用的记录；这两个表单字段仅作为旧 API 调用方的可选覆盖保留。新增和编辑配置的接口会同时启用目标记录，启用接口只切换当前项；同一服务商的密钥字段留空表示保留该记录原值，更换服务商时留空会返回 422，除非提供新密钥或明确设置 `clear_api_key=true`；清除标志优先于同时提交的密钥。
- 单次请求超时为 120 秒，每段最多尝试 3 次。最终失败的段不会中断整个视频，而是返回 `found=False`、`confidence="error"` 的记录；这不代表已确认没有目标行为，失败详情保留在 `all_segments` 中。CLI 与 `DetectionResult.vue` 的结论必须区分全部失败、部分失败和真正未检出，不能仅根据 `hits` 为空就断言未检出。
- 超帧上限时必须从整个分段均匀抽样，不能只截取开头；抽帧缩放、估算时间戳和半开窗口的边界行为已有测试覆盖。
- 在线接口要求 `segment`、`fps` 为大于 0 的有限数值，`workers` 大于等于 1。缺少密钥返回 503，参数校验、零可分析帧或其他视频处理失败返回 422，分段预处理或模型调用失败则仍以 200 报告记录。
- `POST /detect` 由 `upload_limits.py` 在 multipart 解析前限制整个请求体为 `MAX_VIDEO_UPLOAD_BYTES`（1 GiB）；同时覆盖 `Content-Length` 预检和无该头时的实际分块累计，413 detail 固定为“上传视频请求超过 1 GiB 上限”。
- 摄像头仅在用户主动启动后通过浏览器 `getUserMedia({video:true,audio:false})` 获取，停止或卸载时必须停止媒体轨道并清理计时器。`CameraDetection.vue` 使用单调时钟生成会话时间，按 `workers` 限制在途窗口，禁止无限排队；失败或跳过的窗口必须记录为 `confidence="error"`，不能当成未检出，旧会话响应不得污染新会话。摄像头上传每段最多 256 帧、单帧 5 MiB、总计 50 MiB，临时文件由服务端按顺序命名并在请求后清理。
- `useCameraCapture` 的 `stopping` 必须覆盖 `stopSession → 等待在途请求 → finishSession` 全过程；期间禁止修改行为或重新开始，`start()` 自身也必须拒绝重启。相关测试需覆盖无在途窗口和在途请求已结束但 finish 尚未完成两种时序。`stop()` 对每个会话共享单一 stop Promise；受管会话即使 stop 响应丢失，也须等待在途请求后尝试 finish。只有 finish 成功才返回 true；finish 失败返回 false 并保持 stopping 锁。无 finish 回调的旧 CameraDetection 路径保持原行为。
- 家庭时间线的分段、FPS 和并发数是会话级共享参数，默认 15 秒、1 FPS、1 并发，只影响新会话；开始权限申请前校验 `segment >= 0.1`、`fps > 0`、`segment × fps <= 256` 和 `workers` 为 1～32 的整数，创建、运行及收尾期间锁定。两个 RTSP 创建路由必须在凭据解析和网络探测前独立强制同样的最小分段与帧乘积限制，不能只靠前端校验。
- RTSP 来源为 `rtsp_camera` / `daily_rtsp_camera`，新会话只替代同 source 的 running/stopping 会话，不替代浏览器摄像头或离线任务；前端自动挂接 RTSP 会话时不得抢占正在进行或恢复中的浏览器摄像头、上传检测，也不得让迟到的挂载列表覆盖 RTSP starting/stopping 或刚创建的新会话（显式 start 响应除外）。前端 RTSP 轮询必须使用代际与卸载守卫，旧响应不能覆盖新会话。RTSP 状态以 `serverManaged` 告知全局导航：普通离开页面只卸载视图，不触发浏览器采集的导航停止守卫，未决 start 响应晚于卸载时也只能放弃本地更新、不得兜底停止新会话，返回后自动挂接原运行会话；浏览器摄像头语义不变。历史列表对两种 RTSP 来源都标注“RTSP 摄像头”。RTSP 源凭据在 SQLite 中明文保存，沿用单用户、可信网络假设；接口响应只能返回脱敏摘要，明文 userinfo URL 只能短暂存在于 ffmpeg 子进程调用的内存中。
- `timeline_store.py` 当前为 schema v4，v4 新增单行 `rtsp_source` 表；迁移必须使用 `BEGIN IMMEDIATE`、锁内版本复查和单语句 `execute()`，不能使用会隐式提交的 `executescript()`。`record_segment` 通过 `segment_request_claims` 预留窗口，模型调用不持有写事务；观察、证据元数据、事件和 claim 删除须原子提交。重复 skipped 的 `get_session()` 必须在写事务退出后执行。
- running/stopping 会话删除事件返回 409；只有 completed/interrupted 会话允许删除，状态检查与删除必须位于同一写事务。
- 时间线行为编辑只影响新会话；引用历史的行为不能删除，只能停用或重新启用。重新启用不增加版本、不恢复默认选中，也不修改历史会话。写作业/看电视/吃饭 由家庭时间线与全天摘要共用同一定义（`DEFAULT_TEMPLATES`，含全天采样参数与展示标签），不要为全天摘要复制同名行为模板；历史遗留的重复模板行（`daily_reading`/`daily_watching_tv`/`daily_eating`）由 `initialize_default_behaviors` 迁移——被历史引用的停用保留并从行为列表隐藏，未引用的删除。持续行为须由两个相邻 high/medium 候选激活，激活后才允许默认 30 秒桥接；low 是独立待确认候选，不能激活事件或计入正式有效时长。短时事件默认单 high 或 60 秒内两个 medium 成事件。失败、跳过和未运行时间都不得描述为确认未发生。
- `BehaviorForm.vue` 按“基本定义、模型判断、事件规则（高级）、使用与汇总”分组；高级规则默认折叠，任一已保存规则偏离 30/60/120 秒时编辑自动展开，折叠内容不渲染。类型切换只改变可见字段，提交 payload 仍包含全部三项规则；持续行为显示桥接和最大分段，短时事件显示成对/归并规则，开放兜底只显示相同描述合并规则且隐藏展示标签与最大分段。短时和开放兜底的 `max_segment_seconds` 必须随基础分段提交，列表规则摘要保持只读，不在表格内直接编辑。
- 每日汇总必须查询目标日全部相关会话，按行为快照的 `include_daily_summary` 过滤；本地自然日转换为 UTC 半开边界，跨午夜记录按实际交集裁剪，未知和有效时长使用实际经过秒数以兼容 DST。持续与开放兜底正式事件按命中窗口计入有效时长，短时事件不累计持续时长；开放兜底活动名从规范化描述、非空证据、展示标签和行为名称依次回退。
- 时间线截图只能来自 `used_frame_indices` 对应的实际送检帧，真实 offset 与估算 offset 必须分别标记。并发分段完成后，证据同步必须在串行写事务中读取数据库最新事件，不能使用模型请求前或观察提交前的旧事件草稿。截图写盘失败或配额满时保留文字观察并展示告警；删除响应按 `pending_file_deletions` 如实报告物理文件待清理状态。证据配额从 `app_state.evidence_limit_gib` 动态读取，默认 2 GiB；配额检查与元数据插入须串行化。`persist_candidate_frame(..., connection=...)` 收到外部连接时不得开启、提交或回滚嵌套事务。
- JSON、CSV、ZIP 必须共用深复制后的递归脱敏报告，将证据根目录和系统临时目录替换为“[服务端路径已移除]”；不得修改数据库记录或原始 `get_session` 数据。导出文本和 ZIP 不得包含服务端临时目录或证据根目录绝对路径，CSV 对 `= + - @` 开头的文本做公式注入转义。
- 时间线测试继续 patch 临时 `DATABASE_PATH` 和 `EVIDENCE_ROOT`，模型请求全部 mock。RTSP 运行器测试还必须 mock `analyze_multi_segment`，使用假帧源或注入 stream factory，不调用真实 ffmpeg、网络或 RTSP 流。第一阶段仅单用户、单路 RTSP、可信网络；RTSP（单路、服务端拉流）已实现，多摄像头、公网访问、自动通知和人工纠错仍未实现，真实家庭样本准确率仍需独立验收。
- 时间线未知观察包括 `error`、`skipped` 和会话收尾补出的 `missing`；未知区间的具体原因字段为 `error_detail`，不是 `reason`。实时详情、历史未知比例和警告必须识别同一状态集合，不能漏掉未返回窗口或误报未知比例为 0。
- 全天自适应采样只有稳定连续行为可延长窗口；同一并发轮次中任一短时/开放兜底命中（不限置信度）或错误都要让下一轮恢复基础参数，不能被该轮后续稳定结果掩盖。预定义行为命中后抑制冲突的开放兜底命中；分析成功但全窗无命中的结果进入 `unrecognized` 未知区间，不能无声消失或描述为确认未发生。
- 全天离线任务失败或启动时发现 queued/running 孤儿任务，必须在同一事务中把任务标为失败并将关联的 running/stopping 会话标为 `interrupted`，不得覆盖终态或无关键会话。上传视频不持久化、不自动续跑；前端重试必须重新选择仍可用的文件并创建新任务/会话，离线证据时间标为 `estimated`，全天未知区间同时保留 offset、绝对时间和会话时区的 `start`/`end` 时钟文本。
- `DailyActivityPage.vue` 的任务轮询使用代际与卸载检查，旧恢复/状态/结果响应不能覆盖新任务，临时查询失败使用有界退避而不是永久续订或立即停止。候选采纳/忽略只在对应任务或摄像头会话内保留，新任务或新会话成功创建后清空，不能串入其他时间线；摄像头运行期间每 10 秒发送心跳，收尾和卸载时清理。
- `style.css` 的紧凑布局按 `min-width: 761px` 共享密度规则、`min-width: 1101px` 固定 `100dvh` 根框架分层；固定框架必须保持完整的 `min-height: 0` flex 链，长内容只在面板主体或 `.history-page-content` 内滚动，760px 以下保持自然页面滚动。
- 不得用 `line-clamp` 隐藏长行为名称、规则或证据；桌面长文本增加的高度由内部滚动区域吸收。
- 时间线审核行按 `start_offset` 再按行为名称稳定排序；已打开详情必须按事件 ID 从最新 `report.events` 解析，同 ID 更新时刷新，ID 消失时关闭。家庭时间线、历史和行为管理桌面端使用语义表格，窄屏通过 `data-label` 转为卡片；状态同时使用文字与图标/纹理，长名称和长证据必须可断行且不能裁切操作按钮。
- 家庭时间线、历史时间线和行为管理的按钮与状态徽章复用 `style.css` 中的 `.ui-button*` 和 `.status-pill`；新增操作优先扩展现有变体，不在页面末端另建一套近似样式。
- 移动抽屉必须支持遮罩、关闭按钮、导航和 Escape 关闭，并保持 Tab/Shift+Tab 焦点圈定、触发按钮焦点恢复和 body 滚动锁；切换桌面宽度及组件卸载时清理状态。行为与模型配置弹窗复用 `.modal-backdrop` 与 `.configuration-modal`，保持初始聚焦、Escape 关闭、焦点恢复和 Tab/Shift+Tab 焦点圈定；打开时通过 `setModalOpen` 将侧栏与移动顶栏设为 `inert`，保存失败保留输入，保存成功关闭弹窗。家庭时间线将 `report.timezone` 传给审核视图，历史日期及当日汇总使用查询时区。
- 历史会话开始时间按查询时区显示，`<time>` 的 `datetime` 保留原始值；未知区间 offset 最多显示两位小数。展示层格式化不得修改原始报告、请求或导出数据。
- 服务商地址、默认模型、密钥环境变量名及请求常量集中在 `config.py`。公共处理顺序属于 `detector.py`，HTTP 参数与错误转换属于 `api.py`，不要只修改 CLI 而遗漏在线路径。

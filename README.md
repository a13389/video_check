# 视频行为检测

使用 Vue 3 + Vite 和 FastAPI 构建的视频行为辅助审核工具。通过 ffmpeg 抽帧，将离散 JPEG 图片发送给 OpenAI 兼容的视觉模型接口，检测用户指定的行为并生成 JSON 报告。

## 功能

- 上传视频或继续使用命令行，自定义行为、分段、FPS 和并发数。
- 主动启动浏览器摄像头，按时间窗口分析，不采集音频。
- 管理 1～8 个启用行为，生成家庭时间线、候选事件、未知区间和证据截图。
- 生成全天活动摘要，支持离线视频任务、浏览器摄像头和服务端 RTSP 拉流。
- 查询历史、按日汇总，并导出脱敏 JSON、CSV 或 ZIP。
- 支持 DashScope 和 Gemini；网页端可保存多组模型配置。

**程序分析的是离散抽帧图片，不处理音频，也不直接分析连续视频。模型结果可能错误或遗漏，仅供辅助审核，不应作为紧急救援、医疗或其他高风险决策的唯一依据。**

## 隐私与安全

视频帧和摄像头截图会发送给你配置的第三方模型服务商，可能包含人脸、家庭内部画面等敏感信息。使用前请确认你具有相应授权，并阅读服务商的数据处理政策。

当前版本仅面向**单用户、单路摄像头、可信网络**：

- 模型配置、历史记录、行为管理和 RTSP 配置等接口没有登录认证。
- SQLite 中的模型密钥和 RTSP 凭据未加密；请保护 `video_check.db` 及其备份。
- 默认仅监听 `127.0.0.1`，不要直接暴露到公网或不受信任的网络。公网部署前必须另行实现认证、授权、HTTPS、访问限制和请求限额。
- 上传文件和临时抽帧按生命周期清理；时间线证据会根据保留期和容量设置保存，不是立即全部删除。
- 多摄像头、公网访问、自动通知和人工纠错尚未实现；真实家庭样本准确率仍需独立验收。

漏洞请按照 [SECURITY.md](SECURITY.md) 私密报告，不要在公开 Issue 中附密钥、数据库或私人监控素材。

## 环境要求与快速开始

当前发布基线为 **Python 3.13、Node.js 22**，并需要系统 `PATH` 中同时存在 `ffmpeg` 和 `ffprobe`。以下命令适用于 macOS/Linux：

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.lock
npm --prefix frontend ci
npm --prefix frontend run build
uvicorn app:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000/`。仅开发源码或运行测试时，可改用 `requirements.txt` / `requirements-dev.txt` 安装未锁定的直接依赖；可复现安装和 CI 使用 `.lock` 文件。

## 模型配置

网页端可在“模型配置”页面选择服务商、填写模型名称和 API Key，配置会保存到项目根目录的本地 SQLite 文件 `video_check.db`。点击“保存并启用”后，下一次网页检测即使用新配置，无需重启服务。

命令行使用 `.env` 中的 `DASHSCOPE_API_KEY` 或 `GEMINI_API_KEY`，已有终端环境变量优先于 `.env`。可复制空模板后自行填写：

```bash
cp .env.example .env
```

在线检测优先使用 SQLite 中保存的密钥，未保存时才使用对应环境变量作为后备。可通过环境变量 `VIDEO_CHECK_SETTINGS_DB` 指定其他数据库路径。

## Web 界面

### 单端口运行（推荐）

安装并构建前端，然后启动 FastAPI：

```bash
npm --prefix frontend ci
npm --prefix frontend run build
uvicorn app:app --host 127.0.0.1 --port 8000
```

FastAPI 会自动托管 `frontend/dist`，打开 `http://127.0.0.1:8000/` 即可使用网页。修改前端后需要重新构建；修改后端后需要重启未开启 `--reload` 的服务。

### 前后端分离开发

先启动 8000 端口的 FastAPI，再在另一个终端运行：

```bash
npm --prefix frontend run dev
```

打开 `http://127.0.0.1:5173/`。Vite 会将 `/detect`、`/health`、`/settings`、`/behaviors`、`/timeline` 和 `/evidence` 代理到 `127.0.0.1:8000`，无需额外配置 CORS。

网页功能包括：独立模型配置页、按服务商保存模型与 API Key、点击或拖拽选择视频、本地预览、行为描述、分段/FPS/并发参数、检测等待状态、命中时间段、逐段证据、原始 JSON 查看和报告下载。检测请求为同步请求，等待期间不会显示虚构的百分比进度。

### 本机摄像头检测

在检测页将画面来源切换为“本机摄像头”，填写目标行为和分析参数，然后点击“开始摄像头检测”。浏览器只在主动开始后申请摄像头权限，并使用 `audio: false`，不会采集或上传音频。摄像头画面在浏览器中通过 Canvas 缩放并抽取 JPEG，每个时间窗口完成后调用模型，报告会持续合并更新。

摄像头检测属于近实时离散抽帧分析，不是连续视频审核。并发数表示最多同时分析的时间窗口数；当模型处理速度慢于采集速度时，为避免图片无限积压，超额窗口会跳过并在报告中明确标为未分析，不能视为未检出。停止检测会立即关闭媒体轨道并释放摄像头，已提交窗口会继续完成；最后一个已有图片的不完整窗口也会按实际结束时间提交。

浏览器摄像头需要安全上下文：本机开发使用 `http://127.0.0.1` 或 `http://localhost`，部署到其他机器访问时必须使用 HTTPS。上传的摄像头帧仅写入服务端随机临时目录，并在请求结束后清理。

### 自定义行为与家庭时间线

“行为管理”页面提供写作业、吃饭、看电视、疑似物品送达、睡觉、取外卖、打电话和其他等内置模板（写作业/看电视/吃饭 与全天活动摘要共用同一定义），也可以新增、编辑、复制、停用或删除自定义行为。新增/编辑弹窗按“基本定义”“模型判断”“事件规则（高级）”“使用与汇总”分组；高级事件规则默认折叠，编辑非默认规则时自动展开，行为列表在判断依据下显示只读规则摘要。每次会话保存行为规则快照，之后编辑行为不会改变历史报告；已经被历史引用的行为只能停用。持续行为与短时事件使用不同的合并参数，单个窗口会一次分析本次选择的 1～8 个行为。

“家庭时间线”页面复用同一摄像头采集器：主动开始后创建服务端会话，浏览器记录每张实际抽帧的会话偏移，按固定窗口上传并每 10 秒发送心跳。实时检测区可设置分段时长（默认 15 秒，最低 0.1 秒）、抽帧 FPS（默认 1）和并发数（默认 1，范围 1～32），本次选择的全部行为共用这组参数；为避免超过摄像头接口上限，分段时长 × FPS 不得超过 256 帧。参数只影响新会话，在创建、运行和收尾期间锁定。并发已满时通过 `/skipped` 明确记录未分析窗口；停止时先释放摄像头，再等待在途请求并完成会话。页面以统一审核表格合并展示正式事件、待确认候选和结果未知区间，截图详情显示模型原始证据及真实/估算时间标记。截图只从实际提交给模型的帧中选取，不使用未送检画面。

“历史时间线”支持按日期查询、分页、查看异常中断和未知比例、删除单个事件（仅限已结束或中断的会话）或会话，以及下载 JSON、CSV 和包含截图的 ZIP。CSV 使用 UTF-8 BOM，并转义电子表格公式前缀；ZIP 内含 `report.json`、`events.csv` 和 `evidence/manifest.json`；导出不会清空数据库，也不包含服务器绝对路径。清空全部历史需要显式确认。

会话、行为快照、事件和截图元数据与模型配置保存在同一个 `video_check.db`。证据 JPEG 默认位于 `data/event_evidence/`，随机 UUID 命名，不暴露原始上传路径。默认文字和截图保留 30 天，可在历史页改为 7、30 或 90 天；截图默认总上限为 2 GiB，达到上限时保留旧图、拒绝新图并显示告警，文字分析结果仍保留。服务启动时执行一次清理，创建会话时最多每小时再执行一次；文件删除失败会进入持久队列重试，接口会报告待清理数量而不会假报物理删除成功。

### 全天活动摘要与 RTSP

“全天时间线”使用行为管理中全部启用的内置和自定义行为，数量必须为 1～8 个。它结合预定义行为、开放描述兜底和自适应窗口生成活动摘要；只有稳定连续行为可以延长窗口，错误、跳过及未分析时间会进入未知区间，不能视为确认未发生。上传视频通过后台任务检测，页面可查询进度和结果；离线视频不持久化，失败后需要重新选择文件并创建任务。

家庭时间线与全天时间线均可通过 RTSP 配置弹窗保存脱敏源摘要，并由服务端使用 ffmpeg 拉流。RTSP 地址中的内嵌凭据会被拆出，响应不会返回明文密码或带 userinfo 的 URL。断流按有上限的指数退避重连，缺口记录为未知；服务重启后遗留会话标记为中断，不会自动续跑。

相关接口：

- `GET/PUT /timeline/rtsp/source` 与 `POST /timeline/rtsp/source/test`：读取、保存和测试脱敏 RTSP 源配置。
- `POST /timeline/sessions/rtsp`：创建并启动家庭 RTSP 会话。
- `POST /timeline/daily/detect`、`GET /timeline/daily/jobs/{id}` 和 `GET .../result`：创建离线全天任务并查询进度或结果。
- `POST /timeline/daily/rtsp`：创建并启动全天 RTSP 会话。
- `POST /timeline/daily/camera/segment` 与 `GET /timeline/daily/sessions/{id}`：提交浏览器摄像头窗口并读取统一摘要。

当前仍是单用户、单路摄像头版本。RTSP 凭据与模型密钥一样在 SQLite 中明文保存，只能部署在可信网络。

## 在线 API

开发时可在启动命令后追加 `--reload`。服务启动后，交互式接口文档位于 `http://127.0.0.1:8000/docs`，健康检查接口为 `GET /health`。

通过 `POST /detect` 以 `multipart/form-data` 上传视频并同步获取检测报告：

```bash
curl -X POST "http://127.0.0.1:8000/detect" \
  -F "video=@视频.mp4" \
  -F "behavior=有人摔倒" \
  -F "segment=15" \
  -F "fps=1" \
  -F "workers=4"
```

表单字段：

- `video`：必填，视频文件。
- `behavior`：必填，要检测的行为描述。
- `provider`：可选，供已有 API 调用方覆盖配置页中的当前服务商，可取 `dashscope` 或 `gemini`；省略时使用 SQLite 中启用的服务商。
- `model`：可选，覆盖当前服务商在配置页中保存的模型。
- `segment`：可选，分段秒数，必须为大于 0 的有限数值，默认 15。
- `fps`：可选，抽帧频率，必须为大于 0 的有限数值，默认 1。
- `workers`：可选，模型请求并发数，必须大于等于 1，默认 4。

`POST /detect` 的整个 multipart 请求体上限为 1 GiB，超限时返回 413，响应为 `{"detail":"上传视频请求超过 1 GiB 上限"}`。上限按实际请求体字节数计算，包含表单字段、表单边界和各部分头部等 multipart 开销，因此不等同于可上传的视频文件恰好为 1 GiB。

接口直接返回与命令行相同结构的 JSON 报告，其中 `video` 是上传时的原始文件名。上传文件和抽帧图片均在请求结束后删除。密钥未配置时返回 503；参数或视频无法处理（包括无法抽取任何帧）时返回 422。单个分段的预处理或模型请求最终失败不会中断整个检测，错误详情保存在 `all_segments` 中；全部分段失败时，CLI 和网页会明确提示无法判断，而不是将其报告为“未检出”。

### 摄像头分段 API

`POST /detect/camera/segment` 接收一个摄像头时间窗口的多张有序 JPEG，并返回与视频检测相同结构的单分段报告。multipart 字段为 `frames`（同名多文件）、`behavior`、`start` 和 `end`；时间必须有限且满足 `0 <= start < end`。接口使用 SQLite 当前启用的配置，不接收网页表单中的服务商或模型覆盖。

每段最多 256 帧，单帧最多 5 MiB，图片合计最多 50 MiB；无帧、非法时间、非 JPEG 或超限请求返回 422，缺少密钥返回 503。模型最终失败仍以 200 返回 `confidence="error"` 的分段记录。该接口直接使用浏览器抽取的图片，不运行 ffprobe 或 ffmpeg。

### 模型配置 API

- `GET /settings`：返回当前配置、旧版 `providers` 摘要和完整 `configurations` 列表。每条列表项包含 `id`、服务商、模型名称、启用状态、`has_api_key` 和仅含首尾部分字符的 `api_key_masked`，不返回密钥原文。
- `POST /settings/configurations`：通过弹窗新增一条独立配置并启用，同一服务商可保存多个模型。JSON 字段为 `provider`、必填的 `model`、可选的 `api_key` 和 `clear_api_key`；`clear_api_key: true` 优先于同时提交的密钥，最终保存为无密钥配置。
- `PUT /settings/configurations/{id}`：编辑并启用指定配置。同一服务商下省略 `api_key` 或传 `null` 会保留原密钥；更换服务商时必须提供新密钥，或明确使用 `clear_api_key: true` 清除旧密钥，否则返回 422 且不修改原配置。
- `PUT /settings/configurations/{id}/activate`：启用一条已保存配置，网页检测会使用对应的服务商、模型和密钥。
- `PUT /settings`：保留给旧调用方，保存并启用指定服务商的当前配置；字段为 `provider`、`model`、可选的 `api_key` 和 `clear_api_key`。

```bash
curl -X POST "http://127.0.0.1:8000/settings/configurations" \
  -H "Content-Type: application/json" \
  -d '{"provider":"dashscope","model":"qwen3-vl-plus","api_key":"你的 API Key"}'
```

旧版以服务商为唯一键的 SQLite 数据表会在首次读取时自动迁移，已有模型和 API Key 会保留。

### 行为与时间线 API

- 行为管理：`GET/POST /behaviors`、`PUT /behaviors/{id}`、`POST /behaviors/{id}/copy`、`POST /behaviors/{id}/disable`、`DELETE /behaviors/{id}`。
- 会话：`POST/GET /timeline/sessions`、`GET /timeline/sessions/{id}`；窗口通过 `POST .../{id}/segments` 上传，失败或无帧窗口通过 `POST .../{id}/skipped` 记录，另有 `heartbeat`、`stop` 和 `finish` 子路由。
- 分段 multipart 字段为 `window_id`、`start`、`end`、同名多文件 `frames` 和可选 JSON 数组 `frame_offsets`。偏移必须有限、严格递增且位于 `[start,end)`；省略时按 `start + index/fps` 估算并在证据中标记。已完成窗口的相同内容重试直接返回已有结果，不重复调用模型；相同窗口仍在处理时，无论内容相同或不同都返回 409。调用 `finish` 前必须等待调用方在途请求归零，否则返回 409。
- 历史与维护：`GET /timeline/daily?date=YYYY-MM-DD&timezone=Asia/Shanghai`、`GET/PUT /timeline/preferences`、`DELETE /timeline/events/{id}`、`DELETE /timeline/sessions/{id}`；清空全部使用 `DELETE /timeline/sessions?confirm=delete_all`。
- 导出：`GET /timeline/sessions/{id}/export?format=json|csv|zip`；证据图片：`GET /evidence/{uuid}`，响应为 JPEG，并带 `Cache-Control: private, no-store` 和 `X-Content-Type-Options: nosniff`。

时间线接口没有登录认证，与配置接口一样只能部署在可信网络。保留期只接受 7/30/90 天，截图容量设置至少 1 GiB。

## 命令行

```bash
python video_check.py 视频.mp4 --behavior "有人摔倒"
python video_check.py 视频.mp4 --behavior "有人翻越围栏" \
  --provider gemini --segment 10 --fps 1
```

原命令行参数和 `result.json` 报告结构保持不变。

## 代码结构

```text
app.py                       FastAPI ASGI 入口，加载 .env
video_check.py               命令行入口；保留原公共函数导出
video_checker/
  api.py                     上传接口、模型配置接口、参数校验和错误转换
  settings.py                SQLite 模型配置持久化（不返回密钥原文）
  detector.py                CLI 与在线服务共用的检测流程
  config.py                  服务商、默认模型、在线/CLI 密钥解析和请求常量
  media.py                   ffprobe、ffmpeg 抽帧与时间分段
  analysis.py                提示词、图片编码、模型调用和并发调度
  report.py                  原报告组装与 JSON 保存
  behaviors.py               行为模板与输入约束
  behavior_store.py          行为版本、复制、停用和历史快照
  timeline_store.py          时间线 SQLite 表和索引
  multi_analysis.py          单窗口多行为严格解析与重试
  timeline_events.py         确定性事件合并和日汇总纯函数
  evidence_store.py          截图、配额、删除队列和孤儿清理
  timeline_service.py        会话生命周期、幂等、维护与删除
  timeline_export.py         JSON/CSV/ZIP 导出
  timeline_api.py            行为、时间线、全天任务、RTSP 配置和证据路由
  timeline_schemas.py        时间线 HTTP 输入模型
  daily_windowing.py         全天自适应窗口建议
  daily_job.py               持久化离线任务与后台执行
  rtsp_source.py             RTSP 源归一化、凭据和脱敏摘要
  rtsp_capture.py            ffmpeg 拉流、重连和会话运行器
  camera_uploads.py          摄像头帧的共享校验和临时写入
  upload_limits.py           上传请求体大小限制
  cli.py                     参数解析、进度显示和报告保存
frontend/
  src/App.vue                页面导航、视频选择、检测参数和检测状态
  src/composables/           新旧摄像头页面共用的采集与有界并发
  src/components/            模型配置、行为管理、时间线、详情和历史页面
  src/api/timeline.js        时间线 HTTP 请求和统一错误解析
  tests/                     Vue 组件与上传交互测试
  vite.config.js             开发服务器及后端代理
tests/                       不访问真实 API 的单元、流程与接口测试
```

后续扩展建议：

- 新增服务商：在 `config.py` 的 `PROVIDERS` 中添加配置，并同步更新 `api.py` 的 `provider` 允许值。
- 调整公共检测流程：修改 `detector.py`，CLI 和在线服务会共同生效。
- 调整抽帧或时间戳策略：修改 `media.py`。
- 更换模型协议或重试策略：修改 `analysis.py`。
- 增加报告字段或输出格式：修改 `report.py`。
- 增加在线接口：修改 `api.py`。

## 验证

接口测试使用 FastAPI TestClient。使用锁定依赖和前端 lockfile 的完整验证命令为：

```bash
python -m pip install -r requirements-dev.lock
python -m unittest discover -s tests -v
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
```

后端测试使用 mock 替代模型请求和外部进程，前端使用 Vitest + jsdom 验证组件和上传交互，均不消耗 API 额度，也不需要真实模型密钥。新增后端测试必须将 `video_checker.settings.DATABASE_PATH` 指向临时数据库，并将 `video_checker.evidence_store.EVIDENCE_ROOT` 指向临时证据目录；不得读写开发者的 `video_check.db` 或正式 `data/event_evidence/`。完整 mock 链路测试位于 `tests/test_timeline_e2e.py`，覆盖自定义行为、双行为成事件、截图读取、历史、三种导出和物理删除。

六个页面及弹窗的视觉改动还应按照 [CONTRIBUTING.md](CONTRIBUTING.md) 和 `CLAUDE.md` 进行真实浏览器 mock 验收；单元测试和生产构建不能替代这项检查。

## 贡献与安全

- 开发环境、修改原则和提交前检查见 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 漏洞私密报告和安全边界见 [SECURITY.md](SECURITY.md)。
- 已执行的发布验证、未验证范围和 GitHub 待办见 [RELEASE.md](RELEASE.md)。
- 历史设计文档与实施计划位于 `docs/superpowers/specs/` 和 `docs/superpowers/plans/`。

## 许可证

本项目使用 [MIT License](LICENSE)。ffmpeg 和 ffprobe 是需要另行安装的外部程序，并未包含在本项目中；如果重新分发它们，还需遵守其各自许可证。示例或演示素材只有在确认版权及被拍摄者授权后才能添加。

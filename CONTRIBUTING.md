# 贡献指南

感谢你改进视频行为检测项目。开始前请先阅读 `README.md` 的功能边界和 `SECURITY.md` 的漏洞报告方式。

## 开发环境

项目使用 Python、FastAPI、Vue 3 和 Vite，并要求系统 `PATH` 中存在 `ffmpeg` 与 `ffprobe`。当前发布基线为 Python 3.13 和 Node.js 22。

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.lock
npm --prefix frontend ci
```

命令行需要服务商密钥时，从 `.env.example` 复制 `.env` 并自行填写。`.env`、SQLite、证据图片和本地视频均不得提交。

## 修改原则

- 保持原 CLI 参数及 JSON 报告结构兼容；结构变化必须同时检查 CLI、API 和测试。
- 公共检测流程属于 `video_checker/detector.py`，HTTP 参数与错误转换属于 `video_checker/api.py`，不要只修改一个入口。
- 模型请求、外部进程、摄像头和 RTSP 流在自动化测试中必须 mock，不消耗真实 API 额度。
- 后端测试必须把 `video_checker.settings.DATABASE_PATH` 替换为临时数据库，并把 `video_checker.evidence_store.EVIDENCE_ROOT` 指向临时目录；不得读写开发者的真实数据。
- 不在模型回复中信任分段起止时间；只有布尔值 `True` 才算命中。失败、跳过、缺失窗口不得描述为确认未发生。
- 新增接口响应不得返回密钥、RTSP 密码、带 userinfo 的 URL 或服务端绝对路径。
- 前端 API 调用统一通过 `frontend/src/api/timeline.js` 等现有客户端，不在页面组件中直接 `fetch`。
- 视觉改动除组件测试与构建外，还应按 `CLAUDE.md` 的视口和交互要求进行 mock 浏览器检查。

## 提交前验证

```bash
python -m unittest discover -s tests -v
npm --prefix frontend test
npm --prefix frontend run build
```

测试不需要真实模型密钥。请同时检查变更中不包含：

- `.env`、真实密钥或 RTSP 凭据；
- `video_check.db` 或其他真实 SQLite 数据库；
- `data/event_evidence/`、私人视频或授权不明的素材；
- `.venv`、`node_modules`、构建产物、本机工具配置和 `.DS_Store`。

依赖变化应同步更新相应的 `.lock` 文件，并在说明中记录原因。文档中的支持版本、网络绑定和功能状态必须与实现及 CI 保持一致。

## Bug 与功能建议

公开 Issue 中请使用虚构配置和最小复现，不上传密钥、数据库或私人监控素材。安全漏洞请按照 `SECURITY.md` 私密报告，不要创建公开 Issue。

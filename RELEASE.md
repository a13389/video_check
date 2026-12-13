# 开源发布检查清单

当前状态：**本地源码发布候选已整理，尚未创建 Git 历史或公开仓库。** 本文件区分已执行的检查与未验证事项，避免把 mock 测试或依赖安装成功等同于完整发布验收。

## 已执行

- 后端：主目录和干净临时副本各运行 258 项 `unittest`，全部通过。
- 前端：主目录和干净临时副本各运行 180 项 Vitest 测试，全部通过。
- 前端生产构建：主目录和干净临时副本均成功。
- 干净副本后端安装：从 `requirements-dev.lock` 在全新 Python 3.13 虚拟环境中安装成功。
- 干净副本前端安装：`npm ci --offline` 从 `frontend/package-lock.json` 安装成功。
- 发布候选隔离：安装前检查 111 个文件，未包含 `.env`、SQLite、证据图片、本地视频、虚拟环境、依赖目录、构建产物、本机工具配置或 `.DS_Store`。
- 常见秘密模式与个人路径扫描通过；这不是完整 Gitleaks 扫描。
- `.github/workflows/ci.yml` 和 `.github/dependabot.yml` 已通过 YAML 语法解析。
- 在线 `npm audit` 返回 `found 0 vulnerabilities`。
- 测试结束后，干净副本未生成根级 `video_check.db` 或持久证据文件。

## 未验证或未完成

- **真实模型与准确率：** 自动化测试全部 mock，不访问 DashScope、Gemini 或真实家庭样本，不证明识别准确率。
- **真实媒体处理：** 未执行真实 ffmpeg/ffprobe 视频转码、长视频处理或大文件上传验收。
- **真实浏览器：** 未运行摄像头权限、移动布局、键盘焦点等浏览器验收；本次没有视觉代码变更。
- **RTSP：** 未连接真实摄像头，不证明网络重连、鉴权或具体摄像头兼容性。
- **Python 漏洞审计：** `pip-audit` 因工具依赖下载超时未运行完成，不能据此声称 Python 依赖无已知漏洞。
- **完整秘密扫描：** 本机没有 Gitleaks；目前只完成了排除规则、文件类型和常见秘密模式检查。
- **托管 CI：** GitHub Actions 只做了静态语法检查，尚未在 GitHub 上实际运行。
- **锁文件哈希：** PyPI 解析超时，Python 锁文件目前是精确版本固定，不含包哈希。网络可用后应重新生成并复验。

临时验收目录在测试后会包含 `.venv`、`node_modules`、`dist` 和 Python 缓存，**不要直接打包该临时目录**。发布应从源码仓库中受 `.gitignore` 约束的文件创建，或使用重新生成的干净副本。

## 公开前的 GitHub 待办

1. 创建仓库并首次提交前，检查暂存文件及完整 diff，确认没有本地敏感文件。
2. 启用 **Secret Scanning** 和 **Push Protection**；如曾公开密钥，立即吊销并轮换。
3. 启用 **Private Vulnerability Reporting**，与 `SECURITY.md` 的报告方式保持一致。
4. 启用 Dependabot 警报和安全更新，确认 `.github/dependabot.yml` 被识别。
5. 运行 GitHub Actions，确认后端、前端测试及构建在托管环境通过。
6. 在默认分支保护中要求 CI 通过；需要接受社区贡献时再完善 Issue/PR 模板。
7. 网络可用后重新生成带哈希的 Python 锁文件，运行 `pip-audit -r requirements.lock` 和 `npm --prefix frontend audit`，分别记录结果。
8. 首次发布前再确认 LICENSE 版权行、README 功能状态、示例素材授权和真实版本号；未实际创建 GitHub Release 或版本标签。

只有完成适用的待办并如实保留已知限制后，才应将仓库设为公开。

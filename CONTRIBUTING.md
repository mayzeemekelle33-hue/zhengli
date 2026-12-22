# 参与贡献 (Contributing to Zhengli)

感谢你参与 **Zhengli (整理)** 的开源共创！无论是提交 Bug 报告、完善文档、扩展分类预设，还是贡献核心代码，都非常欢迎。

## 核心安全与离线原则（PR 必守）

1. **严格离线、隐私优先**：默认仅监听本机回环地址 `127.0.0.1`；不要在核心流程引入外部云端 API 依赖或遥测上报，访问本地服务时请设置 `trust_env=False` 以防系统代理劫持。
2. **绝不静默永久删除用户文件**：所有清理/整理操作必须支持预览、隔离区（`.zhengli-quarantine`）、回收站（`send2trash`）或一键撤销（`undo`）。
3. **保留文件时间与元数据**：移动/重命名文件时尽可能保持 `mtime` 与 Windows `ctime`。
4. **不扫描自身目录**：扫描器与索引器必须跳过 `.zhengli`、`.zhengli-disk`、`.zhengli-quarantine`。
5. **不要提交本地隐私或大文件**：切勿提交模型权重（`*.onnx` / `*.gguf`）、数据库（`*.db*`）、`.env`、缩略图缓存或测试临时目录。

## 本地开发环境

### 环境要求
- Python 3.12+ 与 [`uv`](https://docs.astral.sh/uv/)
- Node.js 20+ 与 npm
- 可选：`ffmpeg` 与 `ffprobe`（用于视频多帧打标、预览与相关测试）

### 安装与启动

```powershell
# 1. 安装后端依赖
uv sync

# 2. 安装并构建前端
Push-Location web
npm install
npm run build
Pop-Location

# 3. 运行开发检查与本地服务
uv run zhengli doctor
uv run zhengli serve
```

## 提交前验证

提交 Pull Request 前，请确保以下三项检查全部通过：

```powershell
# 后端代码风格检查
uv run ruff check src tests

# 自动化测试套件
uv run pytest -v

# 前端类型检查与构建
Push-Location web; npm run build; Pop-Location
```

## Pull Request 流程

1. Fork 本仓库并从 `main` 创建特性分支（如 `feat/video-asr-tags`、`fix/preview-edge-case`）。
2. 保持改动聚焦，为新功能或缺陷修复补充对应的 `pytest` 测试用例。
3. 使用清晰的提交信息（推荐 Conventional Commits：`feat:`、`fix:`、`docs:`、`refactor:`、`test:`）。
4. 发起 PR 时注明改动动机、验证命令与结果；涉及 UI 改动请尽量附带截图。

## 共创方向

请查看 [ROADMAP.md](./ROADMAP.md) 与置顶的社区共创计划 Issue。

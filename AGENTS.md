# Repository Guidelines

## 项目结构与模块组织

- `src/agentscope/`：核心 Python 包；保持公共 API 稳定，并让可选集成保持模块化。
- `tests/`：pytest 测试套件，包含框架测试和端到端测试。
- `examples/`：可运行示例，包括 `agent_service/` 和 `web_ui/`。
- `docs/`：仓库本地文档；用户侧文档位于独立的 `agentscope-ai/docs` 仓库。
- `assets/`、`scripts/` 和 `.github/`：支撑资源、工具脚本和 CI workflow。

## 构建、测试与开发命令

AgentScope 要求 Python 3.11+。

```bash
uv venv
source .venv/bin/activate
uv pip install -e ".[dev]"
pre-commit install
```

常用检查：

```bash
pre-commit run --all-files  # 格式化、lint 和静态检查
pytest tests                # 完整测试套件
pytest tests/test_example.py # 定向测试
```

运行示例服务：

```bash
python examples/agent_service/main.py
```

Web UI 位于 `examples/web_ui/`。

## 代码风格与命名约定

- 使用 Black 格式化 Python 代码，行长不超过 79 个字符。
- 使用 4 空格缩进和现代 Python 类型注解。
- 遵循 pre-commit 强制执行的 PEP 8、Pylint 和 Flake8 规则。
- 函数和变量使用 `snake_case`，类使用 `PascalCase`，模块名应具有描述性。
- 可选 extra 的依赖应在使用点懒加载。
- 使用 `feat/<short-description>`、`fix/<short-description>` 这类主题分支。

## 测试指南

- 测试位于 `tests/`，使用 pytest。
- 测试文件命名为 `test_*.py`，测试函数命名为 `test_*`。
- 每个行为变更都应补充聚焦的单元测试或集成测试。
- 依赖可选 extra 或外部服务的测试，在依赖不可用时必须干净地 skip。
- 提交 Pull Request 前运行 `pytest tests` 和对应的定向测试模块。

## 二次开发指南

### `docs/meerkat/` 目录说明

历代二次开发的版本记录，从需求到设计再到执行，都需要记录在这里面。详细说明见 [README](docs/meerkat/README.md)

### 重要开发守则与行为规范

1. **不要对 `main` 分支进行任何操作**，`main` 分支唯一的作用是随主仓升级。
2. **`meerkat` 分支作为我们自己的生产环境发布分支，不允许在这个分支进行开发、提交代码等操作**。
3. 自己的开发全部在其他分支上（比如 feature/meerkat-dev）。
4. 为保证项目与 Octop 的连续性，开发过程中尽量不要触碰到 Octop 内核，做到可插拔的模块化开发，**如果必须要改动内核，或触及到架构层面的修改，无论改动大小，都必须记录到对应版本的 ADR 中**。
5. 发现的 bug / 问题先建 GitHub issue 做好记录（现象、日志、定位结论），修复的 commit message 带 `(#N)` 引用，形成「issue → commit → ADR（如涉及内核）」的追溯链。
6. 对于大/难的需求，必须**走重流程开发**。大致步骤如下：
   1. 先描述需求，记录到对应版本的 `需求描述.md` 中。
   2. 对需求进行需求调研，记录到对应版本的 `需求调研.md` 中。
   3. 开展 `Brainstorming` 澄清需求（比如使用 superpowers）。
   4. 开始设计需求，经过讨论定稿，最终记录到 `设计文档.md` 中。
   5. 开始规划执行计划，经过讨论定稿，最终记录到 `执行计划.md` 中。
   6. 开始按照执行计划进行 TDD 开发。
7. 对于小/简单的需求，可以走敏捷方式，不需要使用 `superpowers`，使用 `andrej-karpathy-skills` 即可。

## Commit 与 Pull Request 指南

提交历史和 CI 使用 Conventional Commits：

```text
<type>(<scope>): <subject>
```

示例：

```text
fix(agent): resolve context restoration failure
```

Pull Request 标题使用相同格式；如有 scope，scope 应为小写。提交时包含：

- 简明描述变更内容和动机；
- 关联 issue；
- 实现和测试说明；
- UI 变更附截图；
- 公共行为变更时同步文档更新。

## 安全与配置提示

不要提交 API key、token 或任何凭证。通过环境变量或框架提供的凭证接口读取敏感信息；新增配置应有合理默认值，并在配置错误时给出清晰提示。

# 贡献指南

## 反馈数据问题

漏报、误报、城市或食材有误时，请使用“数据纠错”模板，并附上新闻原文链接。没有公开出处的信息无法收录。

## 本地开发

需要 [uv](https://docs.astral.sh/uv/) 和 Node.js 22 以上。

```sh
cd pipeline
uv sync --locked

cd ../web
npm ci
npx playwright install chromium-headless-shell
npm run data
npm run dev
```

`npm run data` 使用虚构案例生成数据，不需要密钥，会覆盖 `web/public/data/`。

## 提交前检查

```sh
cd pipeline
uv run ruff check && uv run ruff format --check
uv run mypy && uv run lint-imports
uv run pytest -q

cd ../web
npm run lint && npm test && npm run build && npm run e2e
```

## 代码约定

- 后端各阶段互不引用，只共享 `contracts/`；`model/` 不访问网络。由 import-linter 检查。
- 前端 `src/features/` 下各目录互不引用，只依赖 `src/shared/`。由 ESLint 检查。
- 修改 `contracts/output.py` 时同步修改 `web/src/shared/contract/risk.ts`，`npm test` 会核对两端。
- 新的约束优先写成类型、Lint 规则或测试，不写成注释。
- 修改模型或参数时，在 Pull Request 中附上回测对比，方法见[风险模型文档](docs/model.md)。
- 提交信息采用 [Conventional Commits](https://www.conventionalcommits.org/zh-hans/)，例如 `fix(web): keep the map inside narrow screens`。

不要提交密钥、`.env` 文件或 `.recordings/` 中的新闻原文。

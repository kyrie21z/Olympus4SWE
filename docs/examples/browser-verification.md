# 独立浏览器业务测试与交付证据复核

这项检查在执行阶段的交付验收中运行，沿用两次本地启动和交付修复流程。浏览器访问本次交付快照启动的 Web 产品。测试入口由运行方指定，产品仓库中的脚本无法直接声明业务验收通过。

## 在工作台选择模板

打开「架构规格」中的 GoalSpec，展开「浏览器测试模板」。如果实机验收显示未配置业务用例，可点「查看推荐模板」直达。只有 `web_app` 会加载独立套件。工作台按需求描述和验收条件中的中英文关键词给出建议，优先推荐写入、其次查询、再到详情，未匹配时建议核对页面内容。可按实际操作切换场景。

| 场景 | 验收动作 |
| --- | --- |
| 保存后刷新 | 输入测试值，点击保存，确认结果元素可见，刷新后再次核对 |
| 搜索结果 | 输入关键词，点击查询，确认匹配的条目可见 |
| 列表到详情 | 点击指定条目，确认对应详情可见 |
| 页面内容 | 打开首页，确认关键内容可见 |

需求批准后，填写被测应用的 CSS 选择器和测试数据。结果选择器应能区分成功与失败，例如搜索前隐藏、匹配后才出现的 `[data-testid=matching-note]`。预期说明写入报告，执行器只断言选中元素可见。请勿填写真实账号、口令或私人数据。

核对并勾选确认后下载 JSON，再按下节配置。切换场景、运行或需求版本时重新填写。下载和推荐均不会改动正在运行的任务。工作台还会按需列出[重试幂等](browser-idempotency.md)、[多标签页并发](browser-concurrency.md)和[双端完整流程](dual-device.md)的独立复验指南。这些专项检查需单独运行。

## 通用配置

在 Olympus4SWE 仓库根目录准备 Chromium。目标应用应位于另一个工作区。将环境变量指向与该项目需求版本匹配的用例。

```bash
uv sync --group browser
uv run --no-sync playwright install chromium
export OLYMPUS_BROWSER_SUITE="/path/to/approved-suite.json"
```

从这个终端使用原来的启动命令运行负责执行的 Olympus 进程，保留 browser 依赖组。已启动的服务需要重新加载环境。变量按进程生效。若本次不运行独立浏览器测试，请在启动前运行 `unset OLYMPUS_BROWSER_SUITE`。没有配置用例时，工作台会将业务测试标为未执行，原有启动检查仍可单独通过。

## 通用用例格式

将 JSON 用例保存在被测工作区之外。使用已批准 GoalSpec 的 `content_hash` 作为 `spec_hash`。验收人在运行前核对可见结果和选择器。用例只放测试数据，截图和预期结果会进入验收记录。

- `before_restart` 至少一步。每一步用 `expected` 说明预期结果，按 `actions` 的顺序执行，末尾必须以 `visible` 或 `count` 断言页面状态。
- `after_restart` 可选。第二次用全新浏览器上下文访问重启的服务，服务继续使用本轮临时数据目录。
- `click` 和 `fill` 使用 CSS 选择器。`click` 可用 `response_path` 等待指定路径成功响应。`navigation` 按导航栏中的按钮名称定位，`reload` 刷新页面。浏览器限制为本地被测服务，关闭 Service Worker 和 WebSocket。
- 每个阶段最多 24 步，每步最多 16 个动作。修复后会从头复测，沿用首轮用例摘要。需求版本、用例或测试环境有问题时，请先核实再重新验收。

## 日常集 R02 示例

[日常集用例](daily-notes.browser.json) 绑定 R02 的需求版本和页面控件。重启前保存草稿并检查搜索结果，重启后读取、发布、搜索，再创建收藏夹并刷新检查。复验该版本时，在启动执行进程前指定用例。

```bash
export OLYMPUS_BROWSER_SUITE="$PWD/docs/examples/daily-notes.browser.json"
```

## 如何读结果

在 Ariadne 打开运行，点「验收」。失败时查看第一个失败步骤、预期结果和现场截图。后续未执行步骤单列。成功时保留最后执行步骤的截图。浏览器断言失败进入已有的交付修复流程，仍受原有修复次数限制。

每条已计划的交付检查必须有唯一对应的回执结果。系统核对需求、计划和交付版本，并按顺序验证命令、退出码和完整日志摘要。证据缺失或不一致时暂停交付，先恢复证据或重跑验收。浏览器通过不能抵消缺失的交付证据。工作台读取新记录时还会复核报告、启动日志和已记录的截图。

带业务用例的轮次保存在运行目录下的 `artifacts/verify_product/rounds/<报告摘要>/`。相同报告再次归档时，系统会核对整套文件及其摘要。文件缺失或不符时保留原归档并暂停验收。验收事件记录用例和证据摘要。校验以运行事件库为可信来源，不能证明操作方没有同时修改事件和文件。

## 离线回归

```bash
OLYMPUS_REQUIRE_BROWSER_TESTS=1 uv run --no-sync pytest -q \
  tests/unit/test_verify_product.py tests/unit/test_web_product_journey_browser.py \
  tests/unit/test_web_v01_projection_and_contracts.py \
  tests/unit/test_web_run_progress_browser.py::test_browser_step_failure_and_missing_evidence_in_ariadne
```

测试使用真实 Chromium、本地服务和脚本化的执行驱动。无需模型密钥。

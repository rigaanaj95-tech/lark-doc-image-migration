---
name: lark-doc-image-migration
description: 将飞书或 Lark 源文档的图片、视频和附件迁移到结构相同的飞书文档，支持表格、分栏、断点续跑和核验。适用于 Docx 和指向 Docx 的 Wiki 链接。
---

# 飞书文档媒体迁移

需要源文档读取权限、目标文档编辑权限，以及已登录的 `lark-cli`。源文档全程只读。先补齐目标文档的标题、正文、表格和分栏结构，再迁移媒体。正常流程会把目标的超链接、@人员和 @文档转成显示文字，并按源文档调整表格和分栏内媒体周围的空段落。

## 一次跑完

```bash
python3 scripts/run_migration.py \
  --src-url "<源链接>" --tgt-url "<目标链接>" \
  --src-brand lark --workdir /tmp/mig-example --delay 4
```

源文档在飞书时使用 `--src-brand feishu`。每次新迁移使用独立工作目录。脚本会稳定抓取源和目标，核对结构，分批写入并刷新目标，最后重新抓取并核验。看到 `MIGRATION VERIFIED` 后，可汇报媒体数量、清理结果和目标链接。工作目录内的计划、批量日志和结果用于排查进度。

## 分步查看或执行

用同一个编排器指定 `--stages`，依次运行 `fetch`、`special`、`media`、`cleanup`、`verify`。从第二次调用起加 `--resume`，保持源目标参数和跳过选项一致。只想预检时，先运行 `--stages fetch`，再用以下命令从工作目录的快照离线查看计划。

```bash
python3 scripts/plan_media_inserts.py \
  --src /tmp/mig-example/src.json --tgt /tmp/mig-example/tgt.json \
  --out /tmp/mig-example/preview.json
```

预检计划只用于检查。特殊标签清理后，编排器会根据新快照重新规划。遇到结构不一致、`skipped` 或清理问题先检查输出中的位置。只有可人工确认的 `warnings` 可以用 `--allow-warnings` 放行。若任务明确要求保留特殊标签或空段落，从首次运行起分别使用 `--skip-special` 或 `--skip-cleanup`。

## 中断恢复

恢复时用原命令加 `--resume`。已确认成功的任务会跳过，限流由脚本退避。出现 `in_flight` 时，先按计划中的块 ID 和内容检查目标，判明这次请求是否完整生效，再按参考文档记录结果。恢复使用原计划和结果文件。

## 已知边界

- 目标为空文档（或结构不一致）时，编排器会在 fetch 阶段直接报 structure mismatch。先按参考文档「空目标整篇重建文字骨架」做一次无图 `overwrite`（去 id、媒体与特殊标签，`a`/`cite` 转纯文字），结构预检通过后再跑迁移。
- 标题块内嵌分栏（`h1`-`h9 > grid > column`）、列表项内嵌分栏（`li > grid > column`）与 `li > img` 不在自动计划内（`containers()` 只映射顶层 grid 与表格内 grid），预检会记为 unsupported container 并使整份计划 bail。按参考文档「嵌套分栏手工迁移」处理：先无图重建文字，再用本地 `path=` 图片 `block_replace` 整个父标题块或父 `li`（跨租户 token 直传会导致整篇 overwrite 报 4000030）。
- 本地 `path=` 上传后，图片 `name` 会变成上传文件名（如 `<源token>.png`），与源的 `image.png` 不一致并导致严格核验报 media name differs。可用目标侧 token 对图片块做一次 `block_replace` 对齐 `name`（分栏列内的图片块同样可直替），详见参考文档「图片名元数据对齐」；每次替换后块 token 会变，后续操作前须重新抓取。
- 跨租户下载优先 `LARKSUITE_CLI_BRAND=lark docs +media-preview`；白板只能静态化，ISV `readonly-block` 卡片无法迁移，汇报时需说明。

[结构、核验边界和恢复命令](references/workflow-details.md)

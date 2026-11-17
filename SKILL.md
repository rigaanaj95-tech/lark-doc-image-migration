---
name: lark-doc-image-migration
description: Migrate images and video/file attachments aligned across matching Lark docs and remove empty paragraphs. Use when given source and target doc links to sync text and media. Not for bitable.
---

# Lark Doc Media Migration

把源飞书文档里的媒体（图片 `<img>`、视频/附件 `<figure><source/></figure>`）按位置完整迁移到结构相同的目标文档，并清理媒体周围多余空段落。用户通常会给两个链接：源文档、目标文档。

依赖：已安装并登录 lark 插件（`lark-cli docs`、`lark-cli drive` 可用），身份用 `--as user`。

## 总流程

复制/核对文字 → 检测并清理特殊标签 → 生成媒体插入计划 → 先单测再批量 → 清理媒体周围空段落 → 核验。每一步都要先确认结果再进入下一步，不要跳步。

## 快速路径（优先使用）

结构已对齐的常规迁移，直接用编排器一条命令跑完六个阶段，避免分步往返等待：

```bash
python3 scripts/run_migration.py \
  --src-url "<SRC_URL>" --tgt-url "<TGT_URL>" \
  --workdir /tmp/mig --src-brand lark --delay 4 --resume
```

编排器内置：校验式抓取（截断自动重试）、特殊标签清理、媒体计划与插入、空段落清理、最终核验，并写 `checkpoint.json` 支持断点续跑；计划出现 `warnings` 时会停下等人确认，确认后加 `--allow-warnings` 续跑。

提速规则（手工分步时同样适用）：

- 抓取一律走 `scripts/fetch_doc.py --stable`，双次抓取一致性校验，杜绝截断快照导致的错位返工。
- `--detail full` 的 `<p>` 块已带 block id，计划脚本直接可用，**不需要再单独抓 with-ids**，每个写入阶段少一次请求。
- 单测只做 1 个代表性任务（含一种边缘结构即可），通过后立刻批量，不必每类媒体都测。
- 限流 `99991400` 由 `run_batch.py` 自动长退避（15→120s），**不要人工 sleep 轮询**；中断后用 `--resume` 从断点继续。
- 写入串行即可，不要并行：飞书文档有 revision 乐观锁，并发写必然冲突，只会更慢。

## 0. 接收链接与权限

1. 从用户消息区分源文档 URL 与目标文档 URL；wiki 链接也直接传给 lark-cli，返回体里的 `data.document.document_id` 才是后续写入用的 doc id。
2. 用校验式抓取分别拉取两份文档（源是 lark 租户时加 `--brand lark`，对应 `LARKSUITE_CLI_BRAND=lark`）：

```bash
python3 scripts/fetch_doc.py --doc "<SRC_URL>" --out /tmp/mig_src.json --brand lark --stable
python3 scripts/fetch_doc.py --doc "<TGT_URL>" --out /tmp/mig_tgt.json --stable
```

3. 若返回权限错误（`4030004` / `No permission`）：源文档需要可读、目标文档需要可编辑。停止并让用户在目标文档「分享」里授予可编辑权限，用户确认后重新抓取，不要自行尝试绕过。
4. 先盘点媒体构成：统计源文档 `img` 与 `figure` 数量及落点（表格单元格、分栏列、顶层），让用户知道规模。

## 1. 先复制 / 核对文字

1. 对比两文档的标题序列、纯文本、表格数量与行列数。结构一致才能按路径对齐媒体。
2. 若目标文档文字已与源一致（常见情况：目标是源的纯文字副本），本步无需改动，直接进入第 2 步。
3. 若目标缺文字或结构不全，先同步文字再迁移：
   - 优先用 block 级 `docs +update` 增量补齐，保留目标已有资源与评论。
   - 只有在目标是空白文档、用户明确同意重建时，才考虑 `docs +create` / 导入重建。
   - 不要对已有内容的文档用整篇 overwrite，会丢失媒体、评论等资源。
4. 文字结构对齐后重新抓取目标文档，刷新 `/tmp/mig_tgt.json`。
5. **自动检测特殊标签**：跑完下面这条命令，若三类标签总数 > 0，直接进入第 2 步清理；若为 0，跳过第 2 步：

```bash
python3 -c "
import json, re
c=json.load(open('/tmp/mig_tgt.json'))['data']['document']['content']
a=len(re.findall(r'<a\b',c)); u=len(re.findall(r'type=\"user\"',c)); d=len(re.findall(r'type=\"doc\"',c))
print(f'<a>={a} cite_user={u} cite_doc={d} total={a+u+d}')
"
```

## 2. 去除目标文档里的特殊标签（超链接、@人员、@文档）

**固定步骤**：文字对齐后自动检测，只要三类标签总数 > 0 就执行清理。目标文档作为源的纯文字副本时，经常携带源文档里的 `<a href>`（超链接）、`<cite type="user">`（@人员）、`<cite type="doc">`（@文档引用）。迁移媒体前必须把这些特殊标签剥掉，只保留文字。

**必须在媒体计划前执行**：`block_replace` 会让受影响的 block ID 刷新，媒体插入计划必须基于清理后的最新 ID 才能正确定位锚点。

### 盘点（确认规模）

```bash
python3 -c "
import json, re
c=json.load(open('/tmp/mig_tgt.json'))['data']['document']['content']
print('超链接 <a>:', len(re.findall(r'<a\b',c)))
print('@人员 cite user:', len(re.findall(r'type=\"user\"',c)))
print('@文档 cite doc:', len(re.findall(r'type=\"doc\"',c)))
"
```

### 生成清理计划

`full` 快照里的 `<p>` 块已带 block id，直接用，无需再抓 with-ids：

```bash
python3 scripts/plan_special_cleanup.py --tgt /tmp/mig_tgt.json --out /tmp/mig_special_cleanup.json
```

清理规则：

| 原标签 | 处理方式 |
|--------|---------|
| `<a href="...">频道营销<b>表达</b>强化</a>` | 剥掉 `<a>` 外壳，保留内层 `<b>` 格式和文字 → `频道营销<b>表达</b>强化` |
| `<cite type="user" user-id="ou_xxx" user-name="张三">` | 保留 `user-name` 属性值 → `张三` |
| `<cite type="doc" doc-id="..." title="AB实验报告">` | 保留 `title` 属性值 → `AB实验报告` |

脚本会处理 `p / td / th / li` 四种容器，表格内嵌套 `<ul><li>` 里的标签也能覆盖；输出 `leftover` 字段必须为 0，否则有嵌套漏掉需手动检查。

### 单测 + 批量执行

从计划里挑一个典型任务（含 `<li>` 的那个最能检验嵌套是否干净）手动单测：

```bash
lark-cli docs +update --doc "<TARGET_DOC_ID>" --command block_replace \
  --block-id "<BLOCK_ID>" --content "<new_xml>" --as user
```

单测成功后，直接用批量脚本的原生 `replace` 模式（自动限流退避、增量进度、可 `--resume`）：

```bash
python3 scripts/run_batch.py --doc "<TARGET_DOC_ID>" --plan /tmp/mig_special_cleanup.json \
  --mode replace --log /tmp/mig_special.log --result /tmp/mig_special_result.json \
  --delay 4 --resume
```

执行完成后，**必须用 `fetch_doc.py` 重新抓取目标文档**（block IDs 已全变），再进入下一步生成媒体插入计划。

## 3. 生成媒体插入计划

运行计划脚本，它会对比叶子容器（表格单元格、分栏列）和顶层块，同时识别图片与视频/附件，输出待插入项与跳过项：

```bash
python3 scripts/plan_media_inserts.py \
  --src /tmp/mig_src.json --tgt /tmp/mig_tgt.json --out /tmp/mig_insert_plan.json
```

两种媒体的 token 直传写法（飞书会在目标文档生成独立副本，无需下载上传）：

- 图片：`<img src="<token>" width=".." height=".."/>`
- 视频/附件：`<figure view-type="Preview"><source token="<token>" name="<文件名>"/></figure>`

要点：

- 目标容器里的空 `<p>` 作为锚点；同一容器内多个媒体块合并进一次插入以保证顺序。
- 跨文档复制后文件 token 会变化，幂等判断基于位置与媒体块数量，可安全重复运行。
- 覆盖范围包括表格单元格、**顶层分栏列（`topg*col*`）**、顶层块；同名标题（如多个「货架」）按所属 h1 章节 + 出现序号消歧，不会再锚到第一个同名块。
- `warnings` 非空时先人工核对再批量（编排器会自动中断，确认后 `--allow-warnings` 续跑）。
- `manual_replaces` 是无 `<p>` 锚点（只有 `<ul><li>`）的容器：对首个 `li` 做 `block_replace`，把媒体 XML 拼在原 li 内容前面，用 `run_batch.py --mode replace` 执行，完成后重抓再跑一次计划。
- `skipped` 必须为空；出现 `target container missing` / `no paragraph or li anchor` 说明两文档结构没对齐，回到第 1 步处理，不要带着异常继续。

### token 直传失败时的兜底（下载再上传）

若某个媒体 token 直传报错（权限或文件类型限制），对该块改用本地文件方式，不要反复重试直传：

```bash
# 1. 用 source 标签上的文件 token 下载到本地（文件名保留扩展名）
lark-cli drive +download --file-token "<SOURCE_FILE_TOKEN>" --output /tmp/mig_media/<name> --as user
# 2a. 图片本地上传
#   <img path="@/tmp/mig_media/photo.png"/>
# 2b. 视频/附件本地上传
#   <figure view-type="Preview"><source path="@/tmp/mig_media/video.mp4" name="video.mp4"/></figure>
```

`path=` 指向本地文件时 CLI 会自动完成上传；内部网络资源须先下载到本地，不能直接用 `href`。

## 4. 先单测，再批量插入

1. 只挑 **1 个代表性任务**手动单测即可（优先选媒体数最多或含分栏/边缘结构的容器），确认 `result=success` 就批量，不必每种媒体都测。图片模板：

```bash
lark-cli docs +update --doc "<TARGET_DOC_ID>" --command block_insert_after \
  --block-id "<ANCHOR_P_ID>" --content '<img src="..." width=".." height=".."/>' --as user
```

视频模板：

```bash
lark-cli docs +update --doc "<TARGET_DOC_ID>" --command block_insert_after \
  --block-id "<ANCHOR_P_ID>" \
  --content '<figure view-type="Preview"><source token="..." name="x.mp4"/></figure>' --as user
```

2. 单测通过后直接后台批量（已手动插入的项靠幂等跳过，不用手工删计划）：

```bash
python3 scripts/run_batch.py --doc "<TARGET_DOC_ID>" --plan /tmp/mig_insert_plan.json \
  --mode insert --log /tmp/mig_insert.log --result /tmp/mig_insert_result.json \
  --delay 4 --resume
```

3. 脚本对限流 `99991400` 自动长退避（15→120s），result.json 每完成一条就落盘。结束后确认 `failed` 为空；中断或失败后原命令加 `--resume` 重跑即可，成功项自动跳过。

## 5. 清理媒体周围空段落

插入会让锚点空 `<p>` 残留在媒体上方产生空白。用校验式抓取重新拉取目标文档后生成清理计划：

```bash
python3 scripts/fetch_doc.py --doc "<TARGET_DOC_ID>" --out /tmp/mig_tgt2.json --stable
python3 scripts/plan_cleanup.py \
  --src /tmp/mig_src.json --tgt /tmp/mig_tgt2.json --out /tmp/mig_cleanup_plan.json
```

规则（脚本对图片和视频一视同仁，自动区分）：

- 源容器末尾无 `<p>` → `block_delete` 删除前导空段落
- 源容器末尾有 `<p>`（源本就有的下方间距）→ `block_move_after` 把空段落移到最后一个媒体块之后，保留原间距
- 前导 `<p>` 非空一律跳过并人工确认，避免误删文字

先对一个 delete、一个 move 任务单测，再后台批量执行：

```bash
python3 scripts/run_batch.py --doc "<TARGET_DOC_ID>" --plan /tmp/mig_cleanup_plan.json \
  --mode cleanup --log /tmp/mig_cleanup.log --result /tmp/mig_cleanup_result.json \
  --delay 4 --resume
```

## 6. 核验

用校验式抓取重新拉取目标文档，跑核验脚本：

```bash
python3 scripts/fetch_doc.py --doc "<TARGET_DOC_ID>" --out /tmp/mig_tgt_final.json --stable
python3 scripts/verify.py --src /tmp/mig_src.json --tgt /tmp/mig_tgt_final.json
```

必须全部通过：图片总数一致、`figure`（视频/附件）总数一致、逐表媒体数量一致、逐容器媒体标签序列一致、媒体前无残留空段落、顶层媒体数量一致、**特殊标签归零**（`re.findall(r'<a\b', content)` 和两类 `cite` 标签均为 0）。视频还要抽查文件名与 `size` 是否与源一致，确认是完整文件副本而非失效引用。最后向用户汇报各类媒体总数、清理块数、特殊标签归零、失败数与文档链接，并提醒刷新查看。

## 关键提醒

- 抓取可能返回 200 但内容被截断或服务端丢块，直接跑计划会整表错位。**所有抓取必须走 `fetch_doc.py --stable`**，看到 `[fetch ok]` 且表数/关键词符合预期再继续。
- 跨文档复制后文件 token 会变，核验只比对位置、数量、文件名与大小，不要比对 token。
- 视频/附件块是 `figure > source`，不是 `img`；抓取统计时两类都要算，否则会漏迁移。
- 所有写操作针对目标文档；源文档全程只读。
- 结构映射、分栏/顶层处理、权限限流、兜底下载细节见 references/workflow-details.md。

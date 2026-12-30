# 结构映射与恢复

## 稳定抓取与结构预检

编排器用 `full` 抓取文档。两次连续响应须包含相同的文档 ID、revision（如果有）和 XML 正文。写入使用目标快照返回的文档 ID 和 revision。每次成功写入后，批次使用返回的新 revision 作为下一次写入的基准。

预检比较标题层级和顺序、块级正文、表格行及单元格顺序、合并单元格的跨度与分栏结构。比较时忽略两份文档各自的 block ID、媒体和用于迁移的空段落，并把超链接和人员、文档引用按显示文字处理。Wiki 链接由 CLI 解析，写入使用解析出的 Docx ID。两次相同的响应仍有可能来自同一份不完整的服务端快照。对文档规模已有明确预期时，可独立运行 `fetch_doc.py --stable --expect-tables N --expect-keyword "文字"`。

## 媒体位置与清理

- 支持顶层、普通表格单元格、表格内分栏和顶层分栏。计划中 `t0r1c2g0col1` 表示第一个表格、第二行、第三列、第一个分栏的第二列。带 `gap` 的位置表示相邻非媒体块之间的区间。
- **不支持标题块内嵌分栏（`h1`-`h9 > grid > column`）、列表项内嵌分栏（`li > grid > column`）和直接挂在 li 下的图片（`li > img`）**：`containers()` 只映射顶层 grid（`root.findall("grid")`）与表格单元格内 grid，嵌套在标题块或 li 里的媒体会让 `unsupported_media` 为真，预检记为 `media in an unsupported container` 并令整份计划 bail（即使其余媒体都在顶层）。这类容器必须按文末「嵌套分栏手工迁移」处理，不能当作源文档没有媒体。
- 先对齐非媒体块序列，再把同一区间内的连续媒体按源顺序拼成一次插入。相同标题由它们在完整块序列中的位置区分。首块媒体需要目标中存在可用的空段落锚点，表格或分栏中只有列表时保留首个 `li` 的替换路径，执行后必须重新抓取并复核。
- 已有部分媒体时，只在可识别为唯一有序前缀的情况下补剩余部分。位置、顺序或元数据有冲突时中断。普通图片使用 `img src`，视频和附件使用 `figure > source token`。跨文档复制后，目标文件 token 可能变化。
- 特殊标签清理按不重叠的含 ID 文本块执行。超链接保留内部格式，人员和文档引用保留显示文字。涉及重写已有媒体或其他资源的清理会暂停。清理后再次读取目标，确认文字结构仍匹配、特殊标签已清零。
- 媒体插入后，清理仅移动或删除表格、顶层分栏（`topg*`）与表格内分栏中多出的空段落，把间距恢复到源文档的相应位置。需要新增空段落或缺少可用 ID 时暂停。清理计划不覆盖标题块/`li` 内嵌分栏（`h* > grid`、`li > grid`）：完成后需对每个这类 `column`、含媒体的父标题块/`li`、`root` 做源/目标子块序列全量比对，源本就存在的空列空段落必须保留。
- 最终核验检查文档结构、每个区间的媒体数量和顺序、可比较的图片尺寸或文件名与大小、表格和分栏内空段落，以及特殊标签。源端存在的图片尺寸、附件名称和大小要求在目标端对应匹配。可选字段如 MIME 在两端都存在时比对。异 token 且没有可比较元数据的条目不能通过。元数据相同的不同文件仍可能无法区分，核验不读取文件字节。

## 批次恢复

`checkpoint.json` 绑定源目标链接、品牌、已解析的文档 ID、源正文指纹和计划版本。批次结果另绑定写入对象、模式和原计划内容。成功后用稳定抓取和核验确认阶段，再记录完成。旧版仅保存 `done_refs` 的结果无法证明哪些请求完成。升级后先检查目标，再用新工作目录规划。

- 服务端明确返回限流时自动退避（15 到 120 秒）。权限、参数错误直接停止。读取遇到临时网络故障可重试，写入遇到超时、连接中断、部分成功或无法解析的响应时保留 `in_flight`。
- 结果未知时，检查对应的 `*_result.json` 和原计划，稳定抓取目标，核对具体块、媒体位置、顺序和元数据。仅在可确认整条任务完全生效或完全未生效时，记录 `applied` 或 `not-applied`。部分生效或无法判断时先人工处理，保留日志并重新评估计划。
- 以下示例记录已生效的插入。使用日志中的原 `--plan` 和 `--result`、已解析的目标 ID、批次模式和 `in_flight.job_id`。对带 revision 的计划，记录 `applied` 时填写稳定抓取确认的操作后 revision。记录结果本身只更新本地日志，之后再用原编排命令加 `--resume`。

```bash
python3 scripts/run_batch.py --doc "<目标 Docx ID>" --mode insert \
  --plan /tmp/mig-example/insert_plan.json --log /tmp/mig-example/insert.log \
  --result /tmp/mig-example/insert_result.json --resume \
  --resolve-unknown "<job_id>" applied --verified-revision "<revision>"
```

若目标同时被其他人编辑，先检查 revision 变化及相关块，确认计划仍适用。工作目录的文件锁只协调使用同一目录的进程，文档 revision 用来防止过期计划继续写入。

## token 复制受限

若明确查知单块未生效且其 token 无法直传，可把媒体下载到本地，再用 `<img path="@/绝对路径/photo.png"/>` 或 `<figure view-type="Preview"><source path="@/绝对路径/video.mp4" name="video.mp4"/></figure>` 补入目标的正确位置。下载可用 `lark-cli drive +download --file-token "<源 token>" --output "<本地文件>" --as user`。人工改动后抓取当前状态，并用新工作目录重新规划和核验。

### 跨租户（lark 租户 → feishu 租户）下载链路

`drive +download`、`docs +media-download`（media 类型）、drive export/preview 可能全部报权限拒绝或 404，实测可用通道：

- 图片/视频：`LARKSUITE_CLI_BRAND=lark lark-cli docs +media-preview --token "<源token>" --output "<本地路径>" --as user`，以返回的 `saved_path` 为准，并用 `file`/字节数核对完整。
- 白板：`LARKSUITE_CLI_BRAND=lark lark-cli docs +media-download --type whiteboard --token "<白板token>" --output "<前缀>"` 得到高清 JPEG（常见 2560x2560），按普通图片上传。跨租户无法克隆可编辑白板，目标只能是静态图，必须告知用户。
- 内嵌电子表格：`drive +export` 无权限时用 `sheets +cells-get`/`+sheet-info` 读值与样式，openpyxl 重建 xlsx，`sheets +workbook-import` 到目标租户后用 `<sheet token="<新token>" sheet-id="<新id>"/>` 嵌入。
- `<checkbox done="false">` 是可写待办块，整篇重建时去 id 保留即可；`<readonly-block type="isv"></readonly-block>` 是空 ISV 占位、无 token 无内容，跨租户无法复制，重建后缺失属预期，需汇报。

## 空目标整篇重建文字骨架

目标是空白文档（`<title></title><p></p>`）时，fetch 阶段的 `structure_error` 会在 `document/title[1]` 直接失败，编排器不会替你补结构。做法是先做一次无图 `overwrite`：

1. 解析源 XML（多根节点需包一层 `<root>`），删除所有块 `id`、`comment-refs`、`seq`/`seq-marker`（编号由服务端按层级重新生成；实测个别 li 会多回显 `seq="1"` 但 marker 文本一致）。
2. 剔除全部媒体标签（`img/figure/source/whiteboard/sheet/iframe/video` 等），尺寸、caption、所在列先存清单；`<a>` 解包为内部文字（链接 URL 丢弃），`<cite type="user">` 替换为 `user-name` 纯文字。保留 `b/u/em/span text-color`、`grid/column width-ratio`、列表嵌套与源端空段落。
3. `docs +update --command overwrite --content @skeleton.xml`（目标 wiki URL 直接可用，CLI 解析为 docx id）。成功返回 `warnings: []` 后，再跑编排器 `--stages fetch` 做结构预检。
4. 服务端会合并源文档里冗余的嵌套样式标签（如 `<b><b>x</b></b>`、`<b><u>` 层数减少），标签计数可能少于源，但逐字符的有效样式（bold/underline/italic/颜色）不变。核验样式时按字符累积祖先样式向量比对，不要只数标签个数。

## 嵌套分栏（h1-h9 / li > grid > column）的手工迁移

预检会跳过这类容器（`media in an unsupported container`），脚本既不生成插入计划也不生成清理计划；只要源文档存在任意一个这类媒体，整份 media 计划都会 bail，顶层图片也无法走自动插入。已实测的坑：

1. **跨租户 token 直传会让整篇 `overwrite` 失败**：`degrade_code=4000030 Block relationship validation failed`，目标文档只剩标题。清洗正文时若保留 `<img src="源token">`，即使图片位于标题或 li 内分栏也会触发。定位方法：按顶层子块逐个累加 overwrite，找到首个失败块。
2. **列内锚点不可写**：图片改本地 `path=` 后，对列内空 `<p>` 做 `block_insert_after`/`block_replace` 报 `1011`（同样的 `path=` 在顶层 `<p>` 上成功）；对 `<column>` 本身 `block_replace` 报 `1015 Orphan tag was unwrapped`（column 不能脱离 grid 单独替换）。注意：**直接对列内的图片块本身做 `block_replace` 是可以的**（见下文「图片名元数据对齐」），但首次注入仍须替换整个父容器。

可行流程（先无图重建，再替换整个父标题块/父 li）：

1. 按上文「空目标整篇重建文字骨架」清洗并 overwrite；源文档若已有部分媒体，同样先剔除嵌套分栏内的媒体再重建，然后稳定抓取目标快照。
2. 按 grid 序号 + column 序号定位每个图片列，向上找最近的父容器：分栏挂在标题下时是对应的 `h1`-`h9`，挂在列表里时是最近的 `<li>`；同一父容器内多个分栏/多张图只替换一次。
3. 序列化该父块并去掉全部 id；删除目标图片列里的占位空 `<p />`，把 `<img path="@绝对路径" name="image.png" width height align="center"/>` 注入对应 column（插在 caption `<p>` 之前）；`li > img`（与 ul 同级）直接追加到 li 末尾。caption 是独立的同级 `<p>`，不要写进 img 属性；不要给白板图添加源文档没有的说明文字。
4. `block_replace --block-id <父块 id> --content @parent.xml` 串行提交，间隔 2-3 秒。标题块内嵌分栏（如 `<h4>标题<grid>…</grid></h4>`）实测可被服务端原样接受并保留嵌套，返回的 `new_blocks` 里会带新图片块 id/token。
5. 顶层（如 h5 之后）的普通图片不属嵌套容器，可直接用 `block_insert_after` 锚点标题块一次插入多张。
6. 重抓后逐列比对源/目标子块序列、caption 与图片对应关系、父 li 内图片数（`verify.py` 不覆盖这类容器；可用 `iter('grid')` 全量遍历 `containers()` 之外的分栏手工核验）。

## 图片名元数据对齐

本地 `path=` 上传时，服务端按上传文件名（通常是下载时保存的 `<源token>.png`）写入 `name`，而源文档多为 `image.png`。`media_error` 会比较 name（只要目标 name 非空），因此严格核验会报 `media name differs`。对齐方法：

1. 从最近一次抓取的目标 XML 取图片块 `id` 与目标侧 `src` token（上传返回的 `new_blocks.block_token` 亦可）。
2. 对图片块直接 `block_replace --content '<img src="<目标token>" name="image.png" width="<源宽>" height="<源高>" align="center"/>'`。该操作对顶层图片和分栏列内的图片块均实测成功，不需要替换父 grid/li。
3. 每次替换都会生成新的块 id 与 src token（即使内容看起来相同）；连续处理多张时用同一份快照里的旧 id 串行即可，全部完成后重新稳定抓取，按文档顺序核对尺寸与 name。
4. 元数据对齐只影响 `name` 属性，不改变图片内容；若不要求文件名一致，也可在汇报中说明目标 name 为上传文件名后跳过此步。

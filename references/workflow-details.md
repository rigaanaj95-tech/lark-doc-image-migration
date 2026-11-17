# 结构映射与边界情况

本参考说明媒体（图片、视频/附件）位置对齐的内部规则，供排查复杂文档时查阅。

## 文档内容形态

`lark-cli docs +fetch --detail full` 返回的 `data.document.content` 是一段类 HTML 的 XML 片段，主要标签：

- 顶层块：`title` `h1` `h2` `h3` `p` `callout` `blockquote` `ol` `ul` `hr` `img` `figure` `table`
- 表格：`table > tbody > tr > td`，单元格 `td` 内可含 `p` `img` `figure`
- 分栏：`td > grid > column`，每个 `column` 是一个叶子容器，可含 `p` `img` `figure`
- 图片：`<img id="..." src="<file_token>" width="..." height="..."/>`
- 视频/附件：`<figure id="..." view-type="Preview"><source id="..." token="<file_token>" name="x.mp4" mime="video/mp4" size="字节数" width=".." height=".."/></figure>`

注意：跨文档复制后媒体会生成新的文件副本，因此源与目标的 `src`/`token` 不同是正常现象，不能用 token 比对，只能比对位置、数量、文件名与大小。

## 两类媒体的识别

- 图片是独立的 `img` 块，文件 token 在 `src` 属性。
- 视频和普通附件都是 `figure > source` 结构，文件 token 在 `source` 的 `token` 属性，文件名在 `name`，`mime` 标识类型（如 `video/mp4`）。
- 统计与迁移时两类都要覆盖。脚本里统一用 `MEDIA_TAGS = ("img", "figure")` 取叶子容器的直接子块，按文档顺序处理。
- 容易踩的坑：只统计 `img` 会漏掉全部 `figure` 视频，本次迁移的 3 个 mp4 最初就是这样被遗漏的。

## 叶子容器路径键

按表格序号、行序号、列序号、分栏序号生成稳定 key：

- 普通单元格：`t{tableIndex}r{rowIndex}c{colIndex}`，如 `t6r2c13`
- 分栏列：`t{tableIndex}r{rowIndex}c{colIndex}g{gridIndex}col{columnIndex}`，如 `t21r1c4g2col1`

只要两文档结构一致（标题、表格行列数相同），同一 key 即对应同一位置。迁移前应先确认两文档纯文本与表格结构一致。

## 媒体的三类落点

1. 普通单元格内（占绝大多数，图片和视频都可能出现）
2. 分栏 `grid > column` 内
3. 顶层（不在任何 table 内），锚点取其前一个顶层块（通常是标题），在目标文档按「标签 + 文本」匹配同一锚点块

## 插入机制

- 目标容器在迁移前通常只有一个空 `<p>`，作为定位锚点。
- 图片 token 直传：`block_insert_after --content '<img src="源token" width=".." height=".."/>'`
- 视频/附件 token 直传：`block_insert_after --content '<figure view-type="Preview"><source token="源token" name="文件名"/></figure>'`
- 两种方式飞书都会在目标文档生成独立文件副本，无需下载/上传。复制后 `figure` 回显可能不带 `mime`，但 `name`、`size` 与源一致即代表完整副本。
- 一个容器内的多个媒体块，按源顺序把多段 XML 拼进同一次 `--content` 一次插入，保证顺序。
- 文件名等属性值要做 XML 转义（`&`、引号等），脚本已用 `xml.sax.saxutils.escape` 处理。

## token 直传失败的兜底：下载再上传

个别文件可能因权限或类型限制无法直接引用 token，此时改本地文件链路：

1. 从源 `source`（或 `img`）取文件 token，用 `lark-cli drive +download --file-token <token> --output <本地路径>` 下载，保留原扩展名。
2. 本地上传写法（CLI 会自动上传并替换为新 token）：
   - 图片：`<img path="@/abs/path/photo.png"/>`
   - 视频/附件：`<figure view-type="Preview"><source path="@/abs/path/video.mp4" name="video.mp4"/></figure>`
3. `href` 仅适用于公开 HTTP(S) 图片；内部网络资源和视频一律先下载再用 `path`。
4. 兜底只针对失败的个别块，其余仍走 token 直传，避免无谓的大文件下载。

## 空段落清理规则

`block_insert_after` 会把媒体插到锚点 `<p>` 之后，导致空段落残留在媒体上方。图片和视频适用同一规则，依据源容器形态修正：

- 源容器末尾没有 `<p>`：直接 `block_delete` 删除前导空段落
- 源容器末尾有 `<p>`（源文档本就保留的下方间距）：用 `block_move_after` 把前导空段落移到最后一个媒体块（`img` 或 `figure`）之后，还原原有间距，而不是删除

判定前必须确认该前导 `<p>` 文本为空；非空则跳过并人工确认，避免误删文字。

## 权限与限流

- 源文档需可读，目标文档需可编辑。写入报 `4030004` / `No permission` 时，让用户在目标文档分享设置中授予可编辑权限后重试。
- 批量写操作按顺序执行，配合 3 次退避重试（2s/4s/6s）应对限流和 revision 冲突。单块操作约 2 秒，数百块需数分钟，应后台运行并读日志跟进。
- 幂等：计划脚本按位置和媒体块数量判断，目标已达标就跳过，可重复运行；失败项写入 result.json，修正后单独重跑即可。

## 不适用场景

- 多维表格（bitable）附件/图片字段，不走 docx block 接口。
- 两文档结构差异大（表格行列、标题不一致）时，路径键无法对齐，需先同步文字结构再迁移媒体。
- 单个文件下载到本地等简单需求，无需启用本流程。

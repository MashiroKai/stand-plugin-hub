# Plugin Hub 静态 JSON 契约 · v1（schema=1）

> **状态**：冻结（T0，任务 #5278，2026-12-19）。三仓（stand / 目录仓 CI `MashiroKai/stand-plugin-hub` / 官网 `MashiroKai/nebflow-website`）共同遵守本契约。
> **依据**：`D:\stand-tmp\plugin-hub-spec-20261217\SPEC.md` §4.3/§8 与 `D:\stand\stand\.stand\tmp\plugin-hub-m2-plan-20261218\plan.md` v3.1 §2.2 T0；字段形状以 stand `feat/base` 代码（`PluginSourceCheck.scala` / `PluginRegistry.scala` / `PluginSourceInstall.scala`）为准。
> **目录**：
> - `index.schema.json` / `manifest.schema.json` / `listing.schema.json` — 三件静态 JSON 的机器可读契约（JSON Schema 2020-12）；
> - `fixtures/` — golden fixtures（真实包 `office-viewers` + 最小合成包 `minimal-viewer`，含 zip、sha256、digest、规范化 viewer 输出与样例 index/manifest/listing）；
> - `listings/<id>.json` — 12 个官方包的 listing 初稿（由 `tools/generate_fixtures.py` 从现役包真实元数据生成，不手写）；
> - `tools/generate_fixtures.py` — 生成脚本（可重跑复现；不参与运行期）；
> - `tools/validate_catalog.py` — 目录校验工具：三 schema 校验 + 归档 sha256/内容树 digest 逐字节复算（镜像 `PluginRegistry.computeDigest` 配方）+ index↔manifest↔listing 咬合 + 围栏检查；T1 目录仓 CI 直接复用。金样 fixtures 全绿基线 2026-12-23（32 ok / 11 warn / 0 fail，warn = 仅 listing 初稿无本地 manifest 的条目）。

## 1. 通用规则

- **schema 门**：三件 JSON 顶层都必须有 `"schema": 1`（整数）。读端遇到缺失或非 1 一律视为该端点不可用（与 `PluginSourceCheck.parseIndex` / `parseVersionManifest` 一致）。
- **前向兼容**：读端**忽略未知字段**（全部新增字段为增量字段）；写端只增不改既有字段语义。旧客户端（stand ≤ beta.4）只读 index 的 `{schema,sequence,updatedAt,minCompatibleEngine,plugins:[{id,latest,sequence,manifest}]}` 与 manifest 的 `{schema,id,sequence,versions:[{version,publishedAt,notesUrl,requires,artifacts}]}`，新增的 `kind/categories/tags/icon/summary/publisher`、`channel/yanked`、`listing.json` 全部可被旧读端忽略。
- **定位**：三件 JSON 由目录仓 CI 生成并提交到官网仓 `public/plugins/**`，公开读面 URL：
  - `<官网基址>/plugins/index.json`
  - `<官网基址>/plugins/<id>/manifest.json`
  - `<官网基址>/plugins/<id>/listing.json`
  stand 端通过系统属性 `nebflow.plugins.hubBaseUrl` 可覆写 `<官网基址>/plugins` 基座（staging / 测试 fixture）。
- **标识**：`id` 必须匹配 stand `PluginRegistry.validPluginName` 规则（1–64 个 `a-z0-9-.`，见 `PluginRegistry.scala:648-653`）。
- **发布者**：`publisher` 对象 `{id, displayName, class, verified?}`；`class ∈ official | verified | community`（对齐 `PluginDistributionTrust.PublisherClass`）。M2 只有 `official`（`id: "stand"`, `displayName: "Stand"`）。
- **状态**：`status ∈ draft | submitted | in_review | changes_requested | published | rejected | yanked | revoked`（对齐 SPEC §4.4；M2 只产出 `published`）。
- **时间**：`updatedAt` / `publishedAt` 为 ISO-8601 字符串（带时区，例如 `2026-12-17T23:27:08+08:00`）。

## 2. `index.json`（schema=1）

```jsonc
{
  "schema": 1,
  "sequence": 1,                       // 整份索引单调递增的发布序号（整数 ≥0）
  "updatedAt": "2026-12-19T18:00:00+08:00",
  "minCompatibleEngine": "2026.12.0",  // 可选；全目录最低引擎下限
  "plugins": [
    {
      "id": "office-viewers",
      "latest": "0.1.0",
      "sequence": 1,
      "manifest": null,                // 可选；缺省 = <indexDir>/<id>/manifest.json（现有读端约定，推荐缺省）
      "kind": ["canvas"],              // ["agent"] | ["canvas"] | ["agent","canvas"]
      "categories": ["canvas", "document"],
      "tags": ["docx", "office", "pptx", "xlsx"],
      "icon": null,                    // 可选；图标 URL
      "summary": "Example Canvas viewer plugin: …",
      "publisher": { "id": "stand", "displayName": "Stand", "class": "official", "verified": true }
    }
  ]
}
```

**必填**：`schema`、`sequence`、`updatedAt`、`plugins[]`；条目内 `id`、`latest`、`sequence`、`kind`、`categories`、`tags`、`summary`、`publisher`（`id`/`displayName`/`class`）。
**可选**：`minCompatibleEngine`、`manifest`（字符串 URL 或 `null`）、`icon`、`publisher.verified`。

## 3. `<id>/manifest.json`（schema=1）

> **口径校正（计划 v3.1 ↔ 代码现状）**：plan §2.2 T0 把 `minEngine` / `manifestSchema` 平铺在版本条目上；stand 现役读端 `PluginSourceCheck.parseVersion`（`PluginSourceCheck.scala:176-190`）从 **`requires: { minEngine, manifestSchema }`** 嵌套读取。本契约以代码为准：嵌套 `requires` 为必填；平铺字段不被读取（会静默丢掉兼容信息）。

```jsonc
{
  "schema": 1,
  "id": "office-viewers",
  "sequence": 1,
  "versions": [
    {
      "version": "0.1.0",
      "publishedAt": "2026-12-17T23:27:08+08:00",
      "notesUrl": null,                          // 可选
      "channel": "stable",                       // 可选：stable | beta（M2 只产 stable；beta 索引走 index-beta.json 约定，不进 M2 验收）
      "yanked": false,                           // 可选；yanked=true 的版本不被新安装选中（M3 启用）
      "requires": { "manifestSchema": "1.0.0", "minEngine": "2026.12.0" },
      "artifacts": [
        {
          "format": "zip",
          "sizeBytes": 475221,
          "sha256": "<zip 原始字节 SHA-256，64 位小写 hex>",
          "digest": "<内容树 digest，64 位小写 hex>",
          "url": "https://nebflow-releases.oss-cn-hangzhou.aliyuncs.com/plugins/office-viewers/0.1.0/office-viewers-0.1.0.zip",
          "mirror": null                         // 可选
        }
      ]
    }
  ]
}
```

**必填**：顶层 `schema`、`id`、`sequence`、`versions[]`；版本内 `version`、`publishedAt`、`requires.manifestSchema`（`"1.0.0"` | `"1.1.0"`）、`requires.minEngine`（字符串或 `null`）、`artifacts[]`（至少 1 条）；artifact 内 `format`（`"zip"`）、`sizeBytes`（≥0）、`sha256`、`digest`（均 64 位小写 hex）、`url`。
**安装可用性**（`PluginSourceCheck.Artifact.usableForZipInstall`）：`format` 缺省或 `zip` ∧ `url`/`sha256`/`digest` 非空；任何一项缺失 ⇒ 该 artifact 不可安装。
**版本顺序**：`versions[0]` 即默认（最新）版本；显式 `@version` 精确匹配。

## 4. `<id>/listing.json`（schema=1）

详情/浏览面元数据，独立于客户端安装必需清单。

```jsonc
{
  "schema": 1,
  "id": "office-viewers",
  "title": "office-viewers",              // 字符串或 { "zh": "...", "en": "..." }
  "summary": "Example Canvas viewer …",    // 一句摘要（字符串或双语对象）
  "description": "…",                      // 完整说明（字符串或双语对象）
  "icon": null,                            // 可选
  "kind": ["canvas"],
  "categories": ["canvas", "document"],
  "tags": ["docx", "office", "pptx", "xlsx"],
  "screenshots": [],                       // [{ "url": "...", "caption": "..." }]；M2 可先空数组，后补真实截图
  "changelog": null,                       // 可选：字符串或条目数组
  "links": {
    "repo": "https://github.com/MashiroKai/stand/tree/TBD-PIN-AFTER-STAND-PUSH/examples/office-viewers",
    "homepage": null,
    "issues": "https://github.com/MashiroKai/stand/issues",
    "note": "待 stand 推送后重钉：TBD-PIN-AFTER-STAND-PUSH 为占位符，推送后替换为远端可达 commit SHA"
  },
  "license": "MIT",                        // 可选；来自包 manifest license（12 个官方包均为 MIT，见对账）
  "permissionsSummary": ["file.read"],     // viewer 权限并集；agent 包为 []
  "extensions": [".pptx", ".docx", ".xlsx"], // viewer 扩展名并集；agent 包为 []
  "thirdParty": [                          // 随包第三方代码声明
    {
      "name": "mammoth.js",
      "version": "1.8.0",
      "license": "BSD-2-Clause",
      "url": "https://github.com/mwilliamson/mammoth.js",
      "sha256": "deb07bf230d1cb3e190bc5adc6743f35c6531b6571d1e5469b24f452a7f0f4ab",
      "licenseFile": "viewers/vendor/LICENSE-mammoth.txt"
    }
  ],
  "minEngine": "2026.12.0",                // 可选；来自 manifest engines.stand 或 viewer minEngine
  "sizeBytes": 1585807,                    // 可选；包文件树字节总和
  "publisher": { "id": "stand", "displayName": "Stand", "class": "official", "verified": true },
  "updatedAt": "2026-12-17T23:27:08+08:00",
  "status": "published",
  "installs": null                         // 可选；M4 起由安装量聚合写入，M2 不写
}
```

**必填**：`schema`、`id`、`title`、`summary`、`description`、`kind`、`categories`、`tags`、`publisher`（`id`/`displayName`/`class`）、`updatedAt`、`status`。
**可选**：`icon`、`screenshots`、`changelog`、`links`、`license`、`permissionsSummary`、`extensions`、`thirdParty`、`minEngine`、`sizeBytes`、`installs`。
**`links.repo` 占位约定（首推前）**：目录仓先于 stand 代码推送发布，禁止写入本地才有、远端不可达的 commit SHA；`links.repo` 的统一占位符为 `TBD-PIN-AFTER-STAND-PUSH`，并在 `links.note` 注明「待 stand 推送后重钉」，推送完成后替换为可达 commit SHA（`links` 允许附加说明字段，读端忽略未知字段）。
**`kind` 一致性**：`kind` 含 `canvas` ⇒ 包内必须存在 ≥1 个带 `entry` 的 viewer 贡献；含 `agent` ⇒ 包内必须有 `skills/` 或 `mcp.json`（SPEC §2.1，属于 T1 CI 上架校验；本契约层只校验取值集合）。

## 5. digest / sha256 规则（与 `PluginRegistry.computeDigest` 逐字节一致）

- **sha256**：安装包 zip **原始字节**的 SHA-256（小写 hex，64 字符）。双值校验①（`PluginSourceInstall.verifyAndStageZip`）。
- **digest**：插件包**内容树**（解压后的目录，或源包目录本身）的确定性 SHA-256（小写 hex，64 字符）。双值校验②。
- **算法**（逐字对齐 `PluginRegistry.scala:588-606` `computeDigest`）：

```text
files = 递归遍历插件根目录下的全部「普通文件」（os.walk(dir).filter(os.isFile)）
        —— 不排除任何文件（隐藏文件、org.nebflow/*、viewers/*、LICENSE 都计入）；
        —— 不跟随/不读取符号链接；目录本身不参与哈希。
对每个文件 f：
    rel = f 相对于插件根目录的 POSIX 路径（正斜杠，无前导 ./）
files 按 rel 的字典序升序排序（UTF-16/Unicode 字符串比较，与 Scala List.sortBy 默认比较一致；
     ASCII 路径下等价于字节序）。
sha = SHA-256()
for (rel, bytes) in sorted(files):
    sha.update( UTF-8(rel) )
    sha.update( 0x00 )
    sha.update( file_bytes )      // 原始字节，不做换行/编码规范化
    sha.update( 0x00 )
digest = hex_lower( sha.finalize() )
```

- 参考实现（stand）：`PluginHubContract.digestOfFiles(files)` / `digestOfDir(dir)`；运行期真源仍为 `PluginRegistry.computeDigest`，单测逐字节比对两者。
- **golden fixtures**（2026-12-19 重生成，补 LICENSE + seed README 后的最终期望值）：
  - `fixtures/office-viewers/`：真实包 `examples/office-viewers` 的 `expected.json`（digest / fileCount / sizeBytes / zip sha256 / 规范化 manifest+viewers）与 `office-viewers-0.1.0.zip`。
    - **T1 验收 4 期望值**：`digest = 3c9111fb6e9748ac122b2f93bc37f3fc3ebc0f0106a70d23a2a0aebe6cee05c0`、`sha256 = 51443ae5914cbb37b69e0e35b00197011f41bc385a0b2b12fdf16dcdd96a5e56`（fileCount=11，sizeBytes=1586874，zipSizeBytes=475940）。
  - `fixtures/minimal/`：最小合成包 `minimal-viewer@1.0.0`（`$schema` = Stand 1.1.0，内联 `contributes.viewers`），含包目录、`minimal-viewer-1.0.0.zip` 与 `expected.json`（digest / sha256 / 规范化 manifest+viewers）。
    - 期望值：`digest = 6c8b9174863e25a46d286ffe2ec262d8eebeee4d8f6df5219bb41eb287cf2ec0`、`sha256 = 2b127fcca6501f59ac95bb067c5201adeab88111f7731e133870483f63de7d56`（fileCount=4，sizeBytes=1154，zipSizeBytes=1083）。
  - T1 CI 与 stand 单测各自计算一次 digest，必须与 `expected.json` 相等。golden 不保留旧值双轨；`expected.json` 与重新生成的 fixtures 为唯一真源。

## 6. 安装包 zip 规则与跨平台字节一致性配方

- zip 根 = 包根（解压后根目录直接含 `plugin.json`）；不得有单一顶层包裹目录。
- 建议的确定性打包配方（供 CI 参考）：条目按路径字典序；mtime 固定 1980-01-01 00:00:00；无目录条目；排除 `.git`、`node_modules`、临时文件。**sha256 是产物字节的哈希**：T1 以 CI 实际生成的 zip 为准写入 manifest，不要求跨压缩实现逐字节复现。
- 现有围栏（`PluginSourceInstall`）：条目 ≤4096、解压总字节 ≤256MB、zip ≤256MB、禁止绝对路径/`..`/反斜杠/NUL/盘符段、禁止符号链接。

### 6.1 跨平台字节一致性（Windows 工作树 ↔ Linux CI 必须逐字节一致）

**结论**：digest / zip sha256 的唯一字节来源是 **git 已提交树（committed blob）**，打包/生成器**不得读取工作树文件**；导出用固定的 `git archive` 命令并显式中和调用方行尾配置：

```bash
git -c core.autocrlf=false -c core.eol=lf archive --format=tar <ref> -- <subdir>
```

用 Python `tarfile` 解包到临时目录（只接受普通文件；拒绝 symlink / hardlink、绝对路径、`..`、反斜杠、NUL）后再按 §5/§6 计算 digest 与打包 zip。这样：

1. **不依赖本机 `core.autocrlf` / `core.eol`**：实测 `git archive` 默认会跟随调用方配置（`core.autocrlf=true` 时普通文本输出 CRLF）；加上 `-c core.autocrlf=false -c core.eol=lf` 后，输出只由 blob 与仓库自身的 `.gitattributes` 决定；
2. **`.gitattributes` 是唯一行尾决定者**：普通文本输出 LF（= blob）；仓库 `.gitattributes` 的 `*.cmd` / `*.bat eol=crlf`（如 visual-report 两个 `setup.cmd`）在 Windows 与 Linux 上同样输出 CRLF，跨平台一致；
3. **不泄漏未跟踪/ignored 文件**：工作树里的 `__pycache__`、临时文件等不会进入 archive（`git archive` 只导出已提交树）；`minimal-viewer/package/viewers/demo.html` 必须入库（`.gitignore` 已有例外）；
4. **契约目录 byte-exact**：`.gitattributes` 追加 `contracts/plugin-hub/v1/** -text`，golden fixtures 与生成的 JSON 永不做行尾转换；
5. **合成 fixture 显式 LF**：`minimal-viewer` 的 `plugin.json` / `README.md` / `LICENSE` / `viewers/demo.html` 及全部输出 JSON 由脚本以 UTF-8 + LF 直接写字节（`write_bytes`），不使用会做平台换行翻译的文本模式；
6. **目录仓同配方**：`scripts/hub.py` 远端路径 `git fetch --depth 1 origin <ref>` 后不 checkout，直接对 pinned `source.ref` 执行同样的 `git archive` 导出；dev 路径 `--local-source-root` 也改为从本地 git 仓 `HEAD` 做同样的 `git archive` 导出（不再直接读工作树）。

### 6.2 本机可复现验证

```bash
# 在“污染”环境（模拟 core.autocrlf=true 的克隆）下重跑 generator：输出必须与干净环境逐字节相同
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=true \
  python contracts/plugin-hub/v1/tools/generate_fixtures.py
git diff --exit-code -- contracts/plugin-hub/v1
# 再跑一次确认幂等（无新 diff）
python contracts/plugin-hub/v1/tools/generate_fixtures.py
git diff --exit-code -- contracts/plugin-hub/v1

# 目录仓自检 + 打包：simulated autocrlf=true / false 两轮的 digest/sha256 表必须完全一致
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=true \
  python scripts/hub.py build --local-source-root <stand-worktree> --out <tmpA>
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=false \
  python scripts/hub.py build --local-source-root <stand-worktree> --out <tmpB>
# 比较两份 build table（id/version/zipBytes/sha256/digest）逐行相等
```

反证（说明为何不能裸用 `git archive`/工作树）：`GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=true git archive --format=tar HEAD -- examples/office-viewers` 会把 `LICENSE` 等文本输出成 CRLF，digest 随本机设置漂移。

## 7. 校验代码与测试

- Scala 契约校验：`src/main/scala/nebflow/core/plugin/PluginHubContract.scala`（`validateIndex` / `validateManifest` / `validateListing`，返回错误列表；`digestOfDir` / `digestOfFiles` / `sha256Hex`）。
- 单测：`src/test/scala/nebflow/core/plugin/PluginHubContractSpec.scala`（正反例 + digest 与 `PluginRegistry.computeDigest` 一致性 + fixtures 全部通过校验 + 12 listing 覆盖 + 现役读端 `PluginSourceCheck` 兼容）。
- 目录仓 CI 侧（T1）用 Python 实现同一校验规则（`contracts/v1/` 同步到目录仓）。

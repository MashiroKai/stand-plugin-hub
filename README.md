# stand-plugin-hub

Plugin Hub 目录权威仓（M2 T1，#5280）。CI 校验并打包官方插件包，产出静态 JSON
提交到官网仓 `MashiroKai/nebflow-website` 的 `public/plugins/**`，安装包 zip 上传
到既有 OSS 发布桶 `nebflow-releases`。

- **契约**：`contracts/v1/README.md`（T0 #5278 冻结；三仓共同遵守；字段形状以
  stand 读端 `PluginSourceCheck` / `PluginRegistry.computeDigest` 为准）。
- **T1 裁定**（作者 2026-12-24 23:12）：首推 `main` 授权；官网仓由机器人直写
  `main`；T2 基线 `main`。
- **来源钉定**：首批 12 包（10 seed + `office-viewers`/`vcd-viewer`）源码钉在
  `MashiroKai/stand` `a9d99a33e01cd0abf09456ca03fc5ae622fc6f32`
  （= `release/2026.12.24-beta.1` tip，含 LICENSE/README 批与 fixture 重生成批；
  12 包 license 均为 MIT 且包内含 LICENSE/README——T1 开工裁定）。

## 目录布局

```text
publishers/<publisher>.json           # 发布者归属/显示/等级（M2 只有 stand/official）
plugins/<id>/listing.json             # 详情元数据（与 contracts/v1/listings 的 T0 初稿对账，仅 links/sizeBytes 可漂移）
plugins/<id>/releases/<version>.json  # 版本数据记录：source{repo,subdir,ref 固定 40 位 SHA} + requires{manifestSchema,minEngine}
contracts/v1/**                       # T0 契约（只读冻结，.gitattributes -text 保字节）
scripts/hub.py                        # validate / build / upload / publish-website
.github/workflows/publish.yml         # push main + workflow_dispatch
```

## CI 流水线（push main 触发，concurrency 串行）

1. `validate`：listing/release 数据校验 + 与 T0 初稿对账（差异仅允许
   `links.repo`/`links.note`/`sizeBytes`）+ release 不含 CI 派生字段
   （`artifacts`/`publishedAt` 由 build 生成，`publishedAt := listing.updatedAt`）。
2. `build`：按 `source.ref` 用 `git archive`（`-c core.autocrlf=false -c core.eol=lf`，
   只依赖已提交 blob 与源仓 `.gitattributes`，跨平台字节一致，契约 §6.1）导出包根；
   校验 plugin.json/license/README/viewers 规则/kind 一致性/体积上限；
   确定性 zip（条目按路径字典序、mtime 1980-01-01、无目录条目）；
   计算 `sha256`（zip 原始字节）与 `digest`（内容树，逐字节对齐
   `PluginRegistry.computeDigest`）；office-viewers@0.1.0 与 T0 golden fixtures
   硬闸自检；生成 `dist/plugins/{index.json, index-beta.json,
   <id>/manifest.json, <id>/manifest-beta.json, <id>/listing.json}`、
   `dist/zips/*.zip`、`dist/build-table.json`（beta 面为正式面的同字节孪生——
   引擎 beta 通道按 `index-beta.json` / `<id>/manifest-beta.json` 派生端点
   （A7① 一机一通道），目录现只产 stable 版本，beta 面先供同一官方目录，
   T5 #5283 D1 补发）。
3. `upload`：zip PUT 到 `nebflow-releases` 桶 `plugins/<id>/<version>/<id>-<version>.zip`
   （OSS V1 签名，stdlib 实现；凭据仅经 GitHub Secrets，不打印）；PUT 后匿名 HEAD
   复核 Content-Length。另将静态 JSON 面（`plugins/index[-beta].json` 与
   `plugins/<id>/manifest[-beta].json`，两通道）同字节双写到桶内同路径——
   读端 `PluginSourceCheck` 的 OSS 回落镜像腿（§3.2/§3.3；listing 无引擎读径，仅站点）。
4. `publish-website`：克隆官网仓 → 镜像 `dist/plugins/**` 到 `public/plugins/`
   （白名单内孤儿删除）→ `git status` 全量路径断言白名单 → `fetch` +
   `origin/main == HEAD` 快进校验 → 固定格式提交 → 推送（无 `--force`、不 rebase；
   冲突即失败）。无差异则跳过提交（build 全程确定性 → 重跑幂等）。

## Secrets（名称见 prerequisites；本仓只引用名称）

CI 实际引用：`OSS_ACCESS_KEY_ID` / `OSS_ACCESS_KEY_SECRET`（发布桶写入密钥）与
`WEBSITE_BOT_TOKEN`（仅 `MashiroKai/nebflow-website`、Contents 读写）。
按 release RUNBOOK §7 裁定：桶名固定 `nebflow-releases`（brand.conf `cosBucket`
单一真源）、端点固定 `oss-cn-hangzhou.aliyuncs.com`、公开读 URL 为契约面
（`contracts/v1` fixtures 与读端 `PluginSourceCheck.ossBase` 同口径）——
**不使用凭据条目自带的桶/端点字段**（`OSS_ENDPOINT`/`OSS_BUCKET` secrets 已设
但 CI 不读，保留仅为对账）。

## 版本更新流程

1. 换/钉新源：改 `plugins/<id>/releases/<version>.json` 的 `source.ref`（40 位
   SHA）或新增版本文件；同步刷新 `plugins/<id>/listing.json` 的 `sizeBytes` 与
   T0 对账口径。
2. 重跑目录批次：`index.json` 的 `sequence` 由 build 的 `--sequence` 显式控制，
   发布批次递增（T1 首发为 1）。
3. 推 `main` → CI 自动发布；失败会在对应 step 明确报错，不部分生效
   （zip 已传但 JSON 未提交时重跑即补齐，PUT/提交均幂等）。

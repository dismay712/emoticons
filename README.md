# emoticons

将 [BiliEmoji-cron](https://github.com/lrhtony/BiliEmoji-cron) 转为 [Artalk](https://artalk.js.org/zh/guide/frontend/emoticons) 表情包：同步全部 JSON 元数据，只下载配置选中的图片。

## 两条同步路线

| 范围 | 生成内容 | 图片处理 |
| --- | --- | --- |
| 上游 `list` 中全部 JSON | 每包 `bilibili.json` 和全量原生索引 | 引用上游图片；不下载或逐图探测未选中的图片 |
| `config.json` 的 `packs` | 下载图片，另生成每包 `github.json`、`cdn.json` 和对应索引 | 保存到本仓库 `images/` |

一次运行完成两条路线。`packs` 可设为 `[]`，此时只生成全量 Bilibili 清单。
原生图片直链的可用性由源站决定。

## 接入 Artalk

每包都有独立的 Bilibili JSON，选中下载的包另有 GitHub/CDN 版本；同一包按需选择一个来源。

| 表情包 | GitHub 原始图片 | GitHub CDN 图片 | Bilibili 原生图片 |
| --- | --- | --- | --- |
| 小黄脸（1） | [github.json](https://raw.githubusercontent.com/dismay712/emoticons/main/packs/1/github.json) | [cdn.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/cdn.json) | [bilibili.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/bilibili.json) |
| 小电视（2） | [github.json](https://raw.githubusercontent.com/dismay712/emoticons/main/packs/2/github.json) | [cdn.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/cdn.json) | [bilibili.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/bilibili.json) |

在已有 `Artalk.init` 中修改 `emoticons`，按需填入几个包：

```javascript
emoticons: [
  'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/cdn.json',
  'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/cdn.json'
]
```

普通 HTML + JavaScript 片段见 [examples/comments.html](examples/comments.html)，可复制到 Blowfish 的 `layouts/partials/comments.html`。沿用原有 Artalk.js/CSS，替换 `server`、`site`，并替换旧初始化；同一容器只初始化一次。
示例默认使用 `cdn.json`；需要原生图片时可换为 `bilibili.json`。
如果配置未生效，请检查 Artalk 后端或控制中心是否另设了 `frontend.emoticons`。

## 选择需要保存到仓库的图片

修改 `config.json` 中的 `packs`，保留其他配置项。例如：

```json
{
  "packs": [
    { "file": "1-小黄脸.json", "name": "小黄脸" },
    { "file": "2-tv_小电视.json", "name": "小电视" }
  ]
}
```

`file` 对应上游 `list` 中的准确文件名；`name` 可省略。选择范围只影响图片下载及 GitHub/CDN 版本，不缩小全量 Bilibili 清单。

| 配置项 | 含义 |
| --- | --- |
| `repository` / `ref` | 本仓库名称与发布分支，默认 `dismay712/emoticons` / `main` |
| `variant: "auto"` | 优先 `gif_url`，否则 `url` |
| `variant: "url"` | 只使用 `url` |
| `variant: "webp"` | 优先 `webp_url`，再回退 `gif_url`、`url` |
| `cdn_template` | 默认 jsDelivr；支持 `{repository}`、`{ref}`、`{path}`、`{raw_url}` |

图片不转码。表情名沿用上游可读名称，必要时处理特殊字符和重名；三种来源使用一致的名称。

## 运行

需要 Python 3.10+，无需安装第三方依赖。在仓库根目录执行：

```bash
python scripts/sync.py
```

首次运行或从旧版升级时，会下载上游 JSON 归档并保存全集快照。已有完整快照和选中图片后，可离线重建或检查：

```bash
python scripts/sync.py --offline
python scripts/sync.py --check
```

Windows 可使用 `py -3`，macOS/Linux 可使用 `python3`。复制仓库后，可用 `--repo YOUR_NAME/emoticons --ref main` 重写链接。
新增需要下载的包时先运行普通同步；网络或图片校验失败会报错，完成后才更新正式清单。

## 生成文件

| 路径 | 内容 |
| --- | --- |
| `sources/upstream.json.gz` | 固定上游提交对应的全集 JSON 快照 |
| `sources/<包目录>.json` | 选中下载包的源 JSON |
| `images/<上游包ID>/` | 选中包的图片，沿用上游数字 ID 目录 |
| `packs/<包目录>/bilibili.json` | 每个上游包的 Artalk 原生图片清单 |
| `packs/<包目录>/github.json`、`cdn.json` | 选中包的仓库图片清单 |
| `artalk.bilibili.json` | 全量原生包的轻量索引 |
| `artalk.github.json`、`artalk.cdn.json` | 选中下载包的轻量索引 |
| `manifest.json` | 上游版本、快照校验及所选图片记录 |

包目录通常是数字 ID；同 ID 的不同源文件会自动区分目录。
没有表情的源文件会生成空数组，不加入有效包的总索引。
索引只包含单包 JSON 的绝对地址。Artalk 可能在预加载阶段递归请求全部引用清单，因此接入时推荐直接选择需要的单包 URL。
Bilibili 版本的 JSON 由本仓库提供，只有图片地址使用 Bilibili CDN。旧图片保留，避免已有评论链接失效。

## GitHub Actions

打开 **Actions → Sync emoticons → Run workflow** 可手动同步。
修改 `main` 分支的配置、脚本、测试或工作流时也会自动运行；没有定时任务。
工作流运行测试、完成两条同步路线并校验，随后提交图片、单包 JSON、索引和源快照；无变化时不提交。
工作流使用仓库自带的 `GITHUB_TOKEN`，需要 `contents: write`；公共图片访问需要公开仓库。

## 来源与许可

表情清单来自 [lrhtony/BiliEmoji-cron](https://github.com/lrhtony/BiliEmoji-cron)，格式遵循 [Artalk 官方文档](https://artalk.js.org/zh/guide/frontend/emoticons)；原创代码采用 [MIT License](LICENSE)，表情图片权利归原作者。

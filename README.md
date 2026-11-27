# emoticons

从 [BiliEmoji-cron](https://github.com/lrhtony/BiliEmoji-cron) 选择表情包，下载图片到本仓库，并为**每个包分别生成三份**可直接用于 [Artalk](https://artalk.js.org/zh/guide/frontend/emoticons) 的表情 JSON。Artalk 可以只配置你需要的几个包，不必加载一份包含所有表情的总清单。

初始配置选择“小黄脸”和“小电视”。修改 `config.json` 即可增减表情包。三个来源版本使用相同的分组、顺序和简洁表情名，例如 `笑哭`、`doge_金箍`、`tv_点赞`，仅图片地址不同。

首次同步实测（2026-11-28）：

| 分组 | 上游文件 | 表情数量 | 其中 GIF |
| --- | --- | ---: | ---: |
| 小黄脸 | `1-小黄脸.json` | 227 | 0 |
| 小电视 | `2-tv_小电视.json` | 50 | 44 |

共生成 **2 个分组、277 个图片文件**，图片内容合计 **5,053,478 字节，约 4.82 MiB**；此数字不包含 JSON、代码及 Git 历史。后续修改选包或上游更新后，以新生成的 `manifest.json` 为准。

## 按包接入 Artalk

仓库公开发布后，可直接使用每个表情包自己的 JSON。下表中的 Bilibili 版本通过 CDN 加载 JSON，但图片仍直接指向 Bilibili：

| 表情包 | GitHub 原始链接 | GitHub CDN 加速 | Bilibili 原生图片 |
| --- | --- | --- | --- |
| 小黄脸（1） | [github.json](https://raw.githubusercontent.com/dismay712/emoticons/main/packs/1/github.json) | [cdn.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/cdn.json) | [bilibili.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/bilibili.json) |
| 小电视（2） | [github.json](https://raw.githubusercontent.com/dismay712/emoticons/main/packs/2/github.json) | [cdn.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/cdn.json) | [bilibili.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/bilibili.json) |

每个文件都是 `[一个 Artalk 图片分组]`。例如只需要“小电视”，填入 `packs/2/cdn.json` 对应的完整 URL 即可；需要多个包，就使用下面的 URL 数组。

**同一个包只选一个来源版本。** 不同的包可以使用不同来源；不要同时加载同一个包的 `github.json`、`cdn.json` 和 `bilibili.json`，因为它们的分组和表情名相同。

### 前端配置

在已有的 `Artalk.init` 配置中加入或修改 `emoticons`。下面仅加载“小黄脸”和“小电视”：

```javascript
Artalk.init({
  // 保留你已有的 el、server、site 等配置
  emoticons: [
    'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/cdn.json',
    'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/cdn.json',
  ],
})
```

### 后端配置

也可以修改 `artalk.yml`：

```yaml
frontend:
  emoticons:
    - https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/cdn.json
    - https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/cdn.json
```

按照 Artalk 当前的[界面配置说明](https://artalk.js.org/zh/guide/frontend/config.html)，v2.10.0 及以上默认优先使用前端 `Artalk.init()` 配置（`preferRemoteConf: false`）；设置 `preferRemoteConf: true` 时优先使用远程配置。旧版 v2.9.x 的默认优先级不同。建议把表情包配置集中在前端或后台一处，避免两边的 `emoticons` 数组被合并加载；[当前合并实现](https://github.com/ArtalkJS/Artalk/blob/34481bd9d273b75bdfe94a4f925a91643e0f7bd3/ui/artalk/src/lib/merge-deep.ts)会拼接数组。`useBackendConf` 已废弃，不应再用它控制配置优先级。

### 三种图片地址

| 单包文件 | `items[].val` 中的图片地址 |
| --- | --- |
| `packs/<包 ID>/github.json` | `https://raw.githubusercontent.com/dismay712/emoticons/main/images/...` |
| `packs/<包 ID>/cdn.json` | `https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/images/...`，由 `cdn_template` 配置 |
| `packs/<包 ID>/bilibili.json` | 上游 JSON 中选中的原始 Bilibili CDN 地址 |

GitHub 图片地址使用 `raw.githubusercontent.com`，不是用于展示文件页面的 `github.com/.../blob/...`。所有图片地址及索引里的 JSON 地址都是完整的绝对 URL，不依赖清单所在位置解析相对路径。

### 可选的总索引

如果希望接入 `config.json` 中的全部已选包，也可以使用根目录的轻量索引：

| 索引 | JSON 入口 | 索引内引用的单包清单 |
| --- | --- | --- |
| GitHub | [artalk.github.json](https://raw.githubusercontent.com/dismay712/emoticons/main/artalk.github.json) | GitHub Raw 上的各包 `github.json` |
| 加速 | [artalk.cdn.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/artalk.cdn.json) | 加速地址上的各包 `cdn.json` |
| Bilibili 图片 | [artalk.bilibili.json](https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/artalk.bilibili.json) | 加速地址上的各包 `bilibili.json`，图片仍使用 Bilibili CDN |

这些索引只保存 JSON 地址，不再重复内嵌所有表情数据。例如 `artalk.cdn.json`：

```json
[
  "https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/cdn.json",
  "https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/cdn.json"
]
```

Artalk 支持这种嵌套引入。总索引是一次接入全部已选包的便利入口，**不保证只在点击某个分组时才请求该包**。本次核对的 [Artalk 源码](https://github.com/ArtalkJS/Artalk/blob/master/ui/artalk/src/plugins/editor/emoticons.ts)包含初始化后的预加载逻辑，并递归读取索引：全部已配置或索引引用的 JSON 可能在预加载阶段就被请求。要控制加载哪些包，应直接配置所需的单包 URL。

### Bilibili 原生图片：只处理这些图片的 Referer

此前对一个“小电视” GIF 地址做 HTTP 请求对照测试时，不带 `Referer` 返回 HTTP 200，携带外站 `Referer: https://example.org/` 返回 HTTP 403。原生 Bilibili 版本因此提供一个**可选的浏览器 Service Worker 集成**，仅对匹配的 Bilibili 表情图片请求省略来源信息，不改变整站默认 Referrer 策略。

如果你能向博客部署同源 JavaScript 文件，可以这样接入：

1. 将本仓库的 `integrations/artalk-bilibili-sw.js` 复制到**博客站点根目录**，使其通过 `https://你的博客/artalk-bilibili-sw.js` 返回 JavaScript。
2. 将 `integrations/bilibili-cdn.js` 复制到博客的同名路径，或调整下面的模块导入地址。
3. 在原有 `Artalk.init` **之前**等待辅助函数完成，再初始化 Artalk。保留你已有的 Artalk 脚本加载、样式及其他配置，不要再启动第二个评论实例。

```html
<script type="module">
  import { prepareBilibiliCDN } from '/integrations/bilibili-cdn.js'

  await prepareBilibiliCDN()

  Artalk.init({
    // 保留你已有的 el、server、site 等配置
    emoticons: [
      'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/1/bilibili.json',
      'https://cdn.jsdelivr.net/gh/dismay712/emoticons@main/packs/2/bilibili.json',
    ],
  })
</script>
```

辅助函数默认使用 `scriptURL: '/artalk-bilibili-sw.js'`、`scope: '/'` 和 `timeoutMs: 10000`，等待 worker 控制当前页面后才返回。本辅助模块要求网页使用 HTTPS，注册脚本必须与博客同源；**不能把 jsDelivr 或 GitHub 上的 worker 地址直接用于注册**。Service Worker 的范围与同源要求见 [MDN 的 register 文档](https://developer.mozilla.org/en-US/docs/Web/API/ServiceWorkerContainer/register)。

worker 只处理以下请求：GET、图片用途、HTTPS、`hdslb.com` 子域名，以及 `/bfs/emote/` 或 `/bfs/garb/` 路径。它保持原始图片 URL，用 `referrer: ''`、`referrerPolicy: 'no-referrer'`、`credentials: 'omit'` 转发请求。其他请求不接管，Artalk 面板及已有评论中符合条件的图片可以沿用原地址。匹配依据是图片请求地址，不是 DOM 元素所属的组件。这个行为来自 worker 对请求的处理，**不是 Artalk JSON 支持某个隐藏配置项**。

**如果博客已有 PWA 或其他 Service Worker，请将这个受限的图片处理分支合并到已有 worker 的请求处理流程。** 辅助脚本会拒绝当前页面的其他 controller，以及与请求范围重叠的其他注册，避免替换原有缓存、离线和导航逻辑。

具体做法是把 `artalk-bilibili-sw.js` 中的 `fetchBilibiliImage` 函数复制到已有 worker，然后在**已有的唯一 fetch handler 内、缓存或路由分支之前**加入：

```javascript
const response = fetchBilibiliImage(event.request)
if (response) {
  event.respondWith(response)
  return
}
// 继续原有的缓存、路由等处理
```

保留原来的安装、激活和注册流程，不调用本仓库的 `prepareBilibiliCDN`；由现有集成确认目标 worker 已控制页面后再启动 Artalk。不要通过 `importScripts` 导入整份独立 worker，也不要额外复制其 `install`、`activate` 或第二个 `fetch` 监听器。仓库中的集成文件不会自动部署到你的博客。

请求匹配、转发参数、等待控制及保留既有 worker 等逻辑已通过 Node 自动化测试；这份集成尚未在你的博客部署或进行真实 Artalk 页面的端到端验证。上面的 HTTP 对照测试也不等同于浏览器端集成测试。

这个方案需要网站侧部署，并不能保证上游图片永远有效。它也不应被替换为图片加载后的 DOM 观察器：首次请求可能已经发出。本次核对的 [Artalk 表情实现](https://github.com/ArtalkJS/Artalk/blob/master/ui/artalk/src/plugins/editor/emoticons.ts)中，表情 JSON、OwO 转换以及 `imgLazyLoad` 不能完整控制表情面板和已保存表情 HTML 的首次请求，因此单纯给 JSON 加 `referrerpolicy` 字段不等价于上述集成。

如果无法部署 worker，可以使用较简单的**页面级回退方式**：将 `<meta name="referrer" content="no-referrer">` 静态写入网页 `<head>`，放在 Artalk 和图片请求之前；或让 HTML 页面响应包含 `Referrer-Policy: no-referrer`。这会影响整个页面的默认来源策略。行为说明见 [MDN Referrer-Policy](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Referrer-Policy) 与 [meta referrer](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/meta/name/referrer)。设置应作用于承载评论的网页，而非只修改 JSON 文件的响应头。也可以直接选用仓库图片的 GitHub 或 CDN 版本。

### 生成的 JSON 格式

每个 `packs/<包 ID>/*.json` 采用 Artalk 原生图片格式；以下图片文件名仅用于说明结构：

```json
[
  {
    "name": "小黄脸",
    "type": "image",
    "items": [
      {
        "key": "doge_金箍",
        "val": "https://raw.githubusercontent.com/dismay712/emoticons/main/images/1/example.png"
      }
    ]
  }
]
```

`key` 默认采用上游表情名称，保留 Unicode 字母、数字、下划线和连字符，把连续的其他字符替换为一个 `_`。不添加统一前缀、不附加哈希，也不截断名称。

只有选中包之间或包内发生真实重名时才增加后缀：按配置和包内顺序，首次出现保留原名；后续同名项使用 `名称_<包 ID>`，仍有冲突时使用 `名称_<包 ID>_2`、`_3`。例如 `笑哭`、`笑哭_2`、`笑哭_2_2`。图片 URL 和所选格式不参与表情命名，三个来源版本保持一致。

## 选择要下载的表情包

编辑根目录的 `config.json`：

```json
{
  "repository": "dismay712/emoticons",
  "ref": "main",
  "upstream": {
    "repository": "lrhtony/BiliEmoji-cron",
    "ref": "master",
    "directory": "list"
  },
  "variant": "auto",
  "cdn_template": "https://cdn.jsdelivr.net/gh/{repository}@{ref}/{path}",
  "packs": [
    { "file": "1-小黄脸.json", "name": "小黄脸" },
    { "file": "2-tv_小电视.json", "name": "小电视" }
  ]
}
```

`packs[].file` 对应上游 `list` 目录中的准确文件名。`name` 是在 Artalk 中显示的分组名称，可以省略以使用上游名称。例如加入“小A和小B”：

```json
{ "file": "10-小A和小B.json", "name": "小A和小B" }
```

每个条目也可以用 `source` 替代 `file`，指定一个 JSON 的 Raw / GitHub 文件链接，或相对于配置文件目录的本地 JSON 路径：

```json
{
  "source": "https://raw.githubusercontent.com/lrhtony/BiliEmoji-cron/master/list/10-小A和小B.json",
  "name": "小A和小B"
}
```

本地路径示例为 `"source": "input/my-pack.json"`。本地 JSON 同样需要采用 BiliEmoji-cron 的 `{ "id": ..., "text": ..., "emote": [...] }` 结构，并把需要的输入文件提交到仓库，才能在 GitHub Actions 上使用。

### 图片格式

全局 `variant` 可以设置为以下值；单个 `packs` 条目也可以设置自己的 `variant`：

| 值 | 选择顺序 |
| --- | --- |
| `auto` | `gif_url` → `url`，默认优先保留 GIF 动画 |
| `url` | 只选择 `url` 字段 |
| `webp` | `webp_url` → `gif_url` → `url` |

每个表情只保存选中的一种格式，不转码。可选字段不存在时按上述顺序回退；不根据 `resource_type` 判断是否有动画。`icon` 是包封面，不作为表情加入 Artalk 清单。

### 修改加速方式

默认 `cdn_template` 使用 jsDelivr。支持的占位符包括：

| 占位符 | 含义 |
| --- | --- |
| `{repository}` | `拥有者/仓库名` |
| `{ref}` | 分支、标签或提交版本 |
| `{path}` | 图片在仓库中的路径 |
| `{raw_url}` | 对应的完整 GitHub Raw 图片地址 |

例如，如果你自己拥有一个接受 Raw 地址的代理，可使用 `https://你的代理域名/{raw_url}`。替换后运行同步或离线重建，即可重新生成单包清单和相关索引里的加速地址。这里的模板只负责构造链接，不会替你部署代理。

加速服务的访问表现取决于访问者网络，不能保证在所有地区都更快。jsDelivr 的[官方说明](https://github.com/jsdelivr/jsdelivr)列出了分支链接约 12 小时的缓存周期，以及默认 150 MB 包体积、20 MB GitHub 单文件限制。此仓库适合挑选部分表情包；添加大量表情前应检查仓库体积。更新后 CDN 可能晚于 GitHub Raw 生效。

脚本默认限制单张图片不超过 20,000,000 字节，并在图片目录累计超过 150 MB 时提示。若改用支持更大文件的服务，可在配置中设置 `max_image_bytes` 调整单图限制；这不会改变 CDN 服务自身的限制。

## 自动同步：GitHub Actions

仓库应设为 **Public**，这样 Artalk 访问者和公共 CDN 才能不带 GitHub 登录凭据读取图片与清单。

工作流 `Sync emoticons` 在以下情况运行：

1. 在仓库的 **Actions → Sync emoticons → Run workflow** 手动运行。
2. `main` 分支的 `config.json`、`scripts/`、`integrations/`、`tests/` 或工作流文件发生修改。

一次运行依次进行测试、下载选择的表情包、生成每个包的三份 JSON 及轻量索引、校验本地图片与清单，然后提交发生变化的生成文件（包括 `packs/`）。没有变化时不会创建新提交。无需配置 Bilibili Cookie，也无需额外的个人访问令牌；工作流使用当前仓库的 `GITHUB_TOKEN`。

这是按需同步，**没有添加定时任务**。如果只修改了自定义本地 JSON 输入，而没有修改上述触发路径，可手动运行工作流。

工作流声明了 `contents: write`。如果仓库或组织设置不允许 Actions 写入，自动提交会被拒绝，需要由仓库管理员允许相应权限。分支保护规则也可能要求通过 PR 更新，此时应按仓库规则调整提交方式。

同一分支的工作流会串行执行。生成期间如果有人先提交了新版本，普通 `git push` 会拒绝覆盖新的分支状态；重新运行工作流即可基于最新配置再生成。工作流不使用强制推送。

## 本地运行

需要 **Python 3.10+**。脚本只使用标准库，不需要安装第三方依赖。在仓库根目录执行：

```bash
python scripts/sync.py
```

常用命令：

```bash
# 指定仓库和分支，适合复制或迁移项目后首次运行
python scripts/sync.py --repo YOUR_NAME/emoticons --ref main

# 只用已保存的 sources 和 images 重建清单，不访问网络
python scripts/sync.py --offline

# 检查生成清单、链接对应关系及图片完整性，不下载
python scripts/sync.py --check

# 执行本地测试
python -m unittest discover -s tests -v

# 可选浏览器集成的测试（CI 使用 Node.js 24；不需要安装 npm 依赖）
node --test tests/*.mjs
```

Windows 可将 `python` 替换为 `py -3`；macOS / Linux 可使用 `python3`。默认下载并发为 4，可用 `--workers` 调整。GitHub Actions 会传入当前仓库与分支，避免复制仓库后继续生成指向原作者的图片链接。

离线重建需要对应的源 JSON 快照和图片已经下载完整；新增表情包应先执行一次普通同步。只修改仓库名称、分支或 CDN 模板时，可以离线重建。旧版合并清单可以运行 `--offline`，迁移为单包文件及轻量索引；`manifest.json` 会更新到版本 2。

## 生成文件与更新行为

| 路径 | 内容 |
| --- | --- |
| `config.json` | 表情包选择、格式和链接模板 |
| `scripts/sync.py` | 同步与 Artalk 清单生成脚本 |
| `integrations/artalk-bilibili-sw.js` | 可选的 Bilibili 图片请求处理 worker，需要另行部署到博客同源根目录 |
| `integrations/bilibili-cdn.js` | 在初始化 Artalk 前注册并等待 worker 控制页面的辅助模块 |
| `sources/<包 ID>.json` | 选择的上游 JSON 快照 |
| `images/<包 ID>/...` | 下载后的原始图片，文件名使用稳定哈希 |
| `packs/<包 ID>/github.json` | 该包的 Artalk 清单，图片来自仓库 Raw |
| `packs/<包 ID>/cdn.json` | 该包的 Artalk 清单，图片来自配置的加速地址 |
| `packs/<包 ID>/bilibili.json` | 该包的 Artalk 清单，图片直接来自 Bilibili CDN |
| `artalk.github.json`、`artalk.cdn.json`、`artalk.bilibili.json` | 三种来源的轻量索引，仅包含已选包的 JSON 绝对地址 |
| `manifest.json` | 配置指纹、图片来源、路径、字节数和内容哈希 |

脚本会校验已下载的图片并复用有效文件；下载通过临时文件完成后再替换，未完成的 `.part` 文件不会被当成成功结果。所选资源下载失败时返回错误，不发布包含缺失图片的新清单。

从配置的 `packs` 数组删除一个包，会让它退出新生成的总索引，**已经下载的旧图片和历史单包 JSON 仍保留**。之前直接配置该包 URL 的网站仍可继续读取它，但该包不会再随当前配置同步。旧评论中的仓库图片链接也仍可访问。Bilibili 原生链接的可用性由上游决定；本仓库保存的图片可以作为另外两种来源继续使用。

## 来源与许可

- 上游表情清单：[lrhtony/BiliEmoji-cron](https://github.com/lrhtony/BiliEmoji-cron)。
- Artalk 原生清单格式：[Artalk 官方文档](https://artalk.js.org/zh/guide/frontend/emoticons)。
- GitHub CDN 地址与缓存规则：[jsDelivr 官方项目](https://github.com/jsdelivr/jsdelivr)。

本项目的同步代码、测试、工作流及原创文档采用 [MIT License](LICENSE)。下载的表情图片和上游 JSON 不因进入本仓库而获得 MIT 授权，其权利仍归相应作者和权利人。

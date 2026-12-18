# 新闻照妖镜 · 独立部署包

从 radar 教学页中完整提炼的「新闻照妖镜」系统，前后端齐全，可独立部署到任意服务器或域名。

## 包内文件

| 文件 | 作用 |
| --- | --- |
| `index.html` | 独立前端单文件：Hero + 截图上传 + AI 诊断 + 证据五级 + 说明 + 风险提示，内联 CSS/JS |
| `key.html` | 管理员换 Key 快速通道 |
| `analyzer/app.py` | 后端服务，纯 Python 标准库、零第三方依赖 |
| `analyzer/tools_extract_mirror.py` | 从 radar 原页重新提炼前端的维护脚本 |
| `deploy/mirror.env.example` | 后端环境变量模板 |
| `deploy/mirror.service` | systemd 服务示例 |
| `deploy/nginx.conf.snippet` | nginx 反向代理示例 |

## 一、本地体验（最快）

双击 `index.html` 即可打开。脚本检测到 `file:` 协议时自动直连正式诊断服务器 `https://yanming.site/radar/api`，上传截图即可体验，**不需要自己搭后端**。

如需连自己的后端，在页面 `<script>` 之前加一行：

```html
<script>window.MIRROR_API_BASE = 'http://127.0.0.1:8787';</script>
```

## 二、正式部署

### 1. 放置文件

```bash
sudo mkdir -p /opt/mirror /data/yanming.site/mirror
sudo cp analyzer/app.py /opt/mirror/
sudo cp key.html /data/yanming.site/mirror/
sudo cp index.html /data/yanming.site/mirror/
sudo cp deploy/mirror.env.example /opt/mirror/mirror.env
```

### 2. 配置环境变量

编辑 `/opt/mirror/mirror.env`，至少填写：

```ini
ANALYZER_PORT=8787
ANALYZER_BASE_URL=https://你的模型接口/v1
ANALYZER_API_KEY=sk-你的密钥
ANALYZER_MODEL=你的模型名
ANALYZER_ADMIN_PASSWORD=请设置一个强密码
```

> 密钥只从环境变量读取，不写入日志、不返回给前端。请确保 `mirror.env` 权限为 `600`。

### 3. 启动后端

```bash
sudo cp deploy/mirror.service /etc/systemd/system/mirror.service
sudo systemctl daemon-reload
sudo systemctl enable --now mirror
curl http://127.0.0.1:8787/health   # 应返回 ok
```

### 4. 配置 nginx

把 `deploy/nginx.conf.snippet` 的内容加入站点配置，然后：

```bash
sudo nginx -t && sudo systemctl reload nginx
```

前端默认请求同源 `/radar/api`。若部署在别的路径（例如 `/mirror/api`），在 `index.html` 里加：

```html
<script>window.MIRROR_API_BASE = '/mirror/api';</script>
```

### 5. 验证

打开 `https://你的域名/mirror/`，上传一张财经新闻截图，点击「立即诊断」。若按钮未出现，按 F12 查看是否有接口报错。

## 三、管理端

访问 `/mirror/key.html` 可在线更换模型 Key，需输入 `ANALYZER_ADMIN_PASSWORD`。

## 四、安全约定

- **无硬编码密钥**：后端无 `sk-` 字面量，全部走环境变量或 env 文件。
- **限流**：默认每 IP 每日 8 次、全站每日 300 次，内存计数，重启清零。
- **图片限制**：base64 前不超过 8MB。
- **失败不编造**：接口异常时返回明确 JSON 错误，不会虚构诊断结果。
- **风险提示已内置**：诊断报告卡底部与页面页脚均展示 AI 生成内容免责声明，学员随时可见。

## 五、重新提炼前端

若 radar 主页面后续改版，可重新生成独立前端：

```bash
python3 analyzer/tools_extract_mirror.py <radar的index.html> <输出的index.html>
```

脚本只删除全球资讯板块、调整 API 地址与标题，不重写样式，保证视觉与线上一致。

## 六、目录结构建议

```
/opt/mirror/
├── app.py
└── mirror.env          # 600 权限

/data/yanming.site/mirror/
├── index.html
└── key.html
```

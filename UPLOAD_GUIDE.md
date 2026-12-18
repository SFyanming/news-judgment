# GitHub 上传 / 更新指南

仓库：`SFYanming/news-judgment`（公开 · 供学员下载）

## 一、首次创建仓库并推送

1. 打开 https://github.com/new ，登录你的账号。
2. 仓库名填 `news-judgment`，选 **Public（公开 / 民众）**，方便学员直接下载。
3. **不要**勾选 "Add a README" / ".gitignore" / license（本地已有，避免冲突）。
4. 点 Create repository。

然后回到本地，双击 `一键推送_GitHub.command`（拖进终端回车也行）：
- 提示输入 Token 时，粘贴你的 GitHub Personal Access Token，回车。
- 输入时不显示任何字符是正常的。
- 看到 `✅ 推送成功` 即完成。

### Token 怎么生成

https://github.com/settings/tokens → Generate new token → **Classic**
- Note 随便填，Expiration 建议 No expiration
- 勾选 `repo`（完整仓库权限）
- 生成后复制 `ghp_` 开头的字符串

> Token 只用于这一次推送，脚本不会把它写进任何文件。推送成功后可随时在 GitHub 后台 Revoke。

## 二、日常更新代码

以后改动了本目录里的文件，只需：

1. 双击 `一键推送_GitHub.command`
2. 脚本会自动检测改动 → 提交 → 推送
3. 粘贴 Token 回车即可

## 三、克隆到本地

```bash
git clone https://github.com/SFYanming/news-judgment.git
cd news-judgment
```

公开仓库无需登录即可 clone，学员可直接下载或 `git clone`。

## 四、本地跑起来（无需服务器）

直接双击 `index.html`。页面检测到 `file:` 协议时会自动直连正式诊断服务器；如需连自己的后端，按 README 的「本地体验」章节设置 `window.MIRROR_API_BASE`。

## 五、安全提醒

- 本仓库是**公开**的，源码对所有人可见。已确认无真实密钥、无服务器公网 IP；`yanming.site` 是学员访问入口，属正常公开信息。
- **重要**：真实 API Key / 管理密码**永远不要提交**，只走环境变量或 `mirror.env`（已在 `.gitignore` 中排除）。公开仓库一旦误传密钥，会被搜索引擎和爬虫抓走，请务必谨慎。
- 若 Token 曾在聊天或截图里明文出现，请立即去 GitHub settings/tokens 点 Revoke 重新生成。
- 若推送脚本里的 `OWNER` 不是你的 GitHub 用户名（脚本第 8 行），改成你自己的再运行。

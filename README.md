# US Macro & Market Regime Monitor (Cloud Edition)

适合直接部署在 **Streamlit Community Cloud** 的 24 小时在线云端版本，内置：
- **Secrets 安全管理**：不把任何 API Key 写进代码库
- **访客只读 + 管理员密码锁**：分享给别人默认只读、隐藏编辑表单，只有你输入密码才解锁校准
- **GitHub 云端持久化同步**：在网页保存 3 组周度数据（AAII / FactSet EPS / 高盛 CTA）时自动写回 GitHub 仓库，容器休眠重启不丢数据，所有访客刷新即同步
- **GitHub Actions 云端定时任务**：每周二至周六北京时间 06:30 自动自算标普 500 50/200 日线广度，并同步永久归档 FRED 信用利差 CSV

## 4 步免费上线指南

### 第 1 步：建 GitHub 仓库并上传代码
1. 登录 GitHub，新建一个仓库（**推荐选 Private 私有仓库**，名字如 `us-macro-monitor`）。
2. 将本压缩包内的**全部文件**（含隐藏文件夹 `.streamlit/` 和 `.github/`）上传到该仓库的 `main` 分支。

### 第 2 步：生成 GitHub Token（用于网页端保存同步）
1. 打开 GitHub 右上角头像 → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**。
2. **Repository access** 选 **Only select repositories**，勾选刚才建的 `us-macro-monitor`。
3. **Permissions → Repository permissions** 里找到 **Contents**，改为 **Read and write**，点击生成并复制这串 Token（以 `github_pat_` 开头）。

### 第 3 步：在 Streamlit Community Cloud 部署并配置 Secrets
1. 打开 [share.streamlit.io](https://share.streamlit.io/) 用 GitHub 登录，点 **Create app → Deploy a public/private app from GitHub**。
2. 选择仓库 `us-macro-monitor`、分支 `main`、主文件 `us_macro_dashboard.py`。
3. 点击 **Advanced settings → Secrets**，参考 `.streamlit/secrets.toml.example` 粘贴并填好你的 `FRED_API_KEY`、`ADMIN_PASSWORD`、`GITHUB_TOKEN`、`GITHUB_REPO`。
4. 点 **Deploy**，约 1 分钟即可拿到永久可分享的 `https://xxx.streamlit.app` 网址。

### 第 4 步：（可选）开启云端 FRED 历史 CSV 永久归档
1. 在 GitHub 仓库页面点击 **Settings → Secrets and variables → Actions → New repository secret**。
2. 新增名为 `FRED_API_KEY` 的 Secret，填入你的 FRED Key。
3. 切到仓库顶部的 **Actions** 标签页，可手动点 **Run workflow** 测试一次每日广度与 FRED 归档自动提交。

## 访客视图 vs 管理员入口（重要）

- **发给别人的网址**：直接分享普通链接 `https://你的应用.streamlit.app/`。访客打开后**左侧侧边栏完全隐藏（连展开箭头都没有）**，呈现全宽沉浸式金融终端视图。
- **你自己更新数据的管理员网址**：在网址末尾加上 **`?admin=1`**（例如 `https://你的应用.streamlit.app/?admin=1`），建议收藏到你自己的浏览器书签。输入 `ADMIN_PASSWORD` 解锁后，左侧校准控制台会自动展开；改完点击 **🔒 锁定退出** 即可恢复访客视图。

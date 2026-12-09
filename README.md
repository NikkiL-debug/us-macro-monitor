# US Macro & Market Regime Monitor (Cloud Edition)

适合直接部署在 **Streamlit Community Cloud** 的 24 小时在线云端版本，内置：
- **Secrets 安全管理**：不把任何 API Key 写进代码库
- **访客只读 + 管理员密码锁**：分享给别人默认只读、隐藏编辑表单，只有你输入密码才解锁校准
- **GitHub 云端持久化同步**：在网页保存 3 组周度数据（AAII / FactSet EPS / 高盛 CTA）时自动写回 GitHub 仓库，容器休眠重启不丢数据，所有访客刷新即同步
- **GitHub Actions 云端定时任务**：每周二至周六北京时间 06:30 自动自算标普 500 50/200 日线广度，并同步永久归档 FRED 信用利差 CSV

## v3 变更（2026-12）

**判读层重构**
- 取消单一 `regime_score`（0-100 综合分）。原因是 7 个信号里 5 个测「有没有出事」、2 个测「贵不贵」，和平时期必然给出 88~94 分「RISK-ON」，会在赔率最差时诱导加杠杆。
- 改为**三层独立状态 + 一条独立事件条**：
  1. 信用与压力层：HY OAS（含 Δ20d 与归档分位）、CCC 尾部利差、VIX/VIX3M 期限结构
  2. 估值与赔率层：ERP 历史分位（经验锚）、**10Y 实际利率（DFII10，归档分位 + Δ20d 双条件）**
     ——原「10Y 利率缓冲」降级为 ERP 副行展示项，不再单独投票（它的档位恒被 ERP 分位支配）
  3. 趋势与资金层：广度、RSP/SPY 相对强度（**需广度或 CTA 共证才打红整层**）、CTA 触发位距离、AAII 极值
  4. 事件条：联邦停摆，只影响短期波动率，**不再与信用利差平权投票**
- P/E 卡片结论**锚定 ERP**，不再出现「低于 10 年均值=左侧布局」与「ERP 偏薄=杀估值」同屏打架。
- AAII 语义修正：极冷（≤-25pp）是逆向**买点**，改为绿灯；只有偏热/过热才降档。

**阈值单一真源**
- 全部阈值集中在 `TH` 一处，颜色 / pill 文案 / 缓冲表 / 情景按钮都从它派生。

**估值敏感度换算器（原 What-If，2026-12-09 重定位）**
- 它**不是模型**：`点位 = EPS × 100 ÷ (10Y + ERP)`，而 `ERP = E/P − 10Y`，本质是同一组数字的换算，
  你设的目标 ERP 就是结论。因此只能用来算弹性、对齐情景、自检数据，**不能当目标价或预测**。
- 改成折叠区（不属于每日必看，不该占首屏），标题直接写明「非预测」。
- 新增 **forward EPS 滑块**：利率情景有一键按钮，盈利情景原本完全空白，而 EPS 才是最大变量
  （EPS −5% → 点位 −5%，与 10Y +50bp → −7.9% 是两种不同的杀法）。
- 新增**弹性常驻显示**：当前 E/P 5.86% → 每 +10bp ≈ −1.71%（约 −123 点），并给出
  「利率/溢价 vs EPS」的变动拆解。
- 一键情景扩到 4 个：利率 +50bp / ERP 回 35 分位 / 双杀 / EPS −5%。
- CCC 阈值按归档实测分位重标定（原 600/800 bps 低于该窗口中位数 908bps，等于永远红灯）→ 改为 1000/1300。
- 新增「归档分位 ≥85% 时绿灯降为黄灯」的微调，避免「绝对水平正常但属同期最宽一档」的盲区；
  触发时会显式标注「分位降级(非绝对压力)」，不会被误读成压力确认。

**指标独立性修正（2026-12-09）**
- **估值层去掉重复计票**：ERP 分位 20 ≈ ERP 0.90%，而「10Y 缓冲」红灯线 40bp 更靠内、黄灯线 100bp
  落在 ERP 22 分位（已是红档）→ 它的档位恒被 ERP 分位支配，独立投票权为 0。腾出的票换
  `DFII10` 实际利率。阈值用**归档分位（p90/p95）+ Δ20d（25/40bp）**，不写死 2.2%/2.5% ——
  实际利率已到 2.9%（窗口 p98.5），写死的话会长期钉在红灯。
- **RSP/SPY 不再单独打红整层**：实测 2019-01~2026-12（1976 个交易日）偏离 20MA < -1% 占 17.6%
  （2024 年 29%、2026 年 23.8%），其中 72.7% 指数仍在自身 20MA 上方（中位 +1.27%）——
  是权重抱团不是大盘转弱。阈值重标为 -1.0/-2.0（≈p17.6/p5.1），封顶条件为
  **广度 = 绿 且 CTA ≠ 红 → 封顶黄灯**（不要求 CTA 必须绿：SPX 长期待在反转位—减仓位的窄走廊里，
  CTA 常年黄灯，要求它绿会让规则几乎永不生效）；广度转黄/红或 CTA 已破减仓位才升红。
- **快照脚本与主程序同源**：`auto_update_breadth.py` 的 `_TH` / real10 / 趋势封顶规则与主程序逐项对齐，
  `selftest` 里有专门的漂移守卫（否则 Actions 写进 `state_history.json` 的仍是旧键 `erp_buf`，
  线上「状态跃迁」会永远漏掉实际利率这一项）。
- **新增「利率驱动分解」**（放 ERP 模块内）：名义 10Y = 实际利率(DFII10) + 盈亏平衡通胀(T10YIE)，
  展示三者水平与 Δ20d，并判读驱动来源。实际利率主导 = 折现率杀高久期成长股（名义资产无法靠涨价对冲）；
  通胀预期主导 = 名义现金流可上修，杀伤力小得多，真正的风险是美联储因此转鹰。
- AAII 极冷（≤-25pp）给专属「极冷买点」标记（不改行动条主结论，避免与「禁加杠杆」自相矛盾）。

**数据可靠性**
- **unknown 第四态**：任何指标取不到数据一律灰灯、不计入分母；≥2 项缺失时顶部显示「数据不全」横幅。停摆概率取不到时不再默认当绿灯。
- **失败熔断**：行情/FRED 本轮全挂后 60 秒内不再重试，显示上次成功数据与距今时间，避免每次拖动滑块卡 60~90 秒。
- **`^TNX` 改用 FRED `DGS10` 交叉校验**（原值 vs 原值/10 谁更近取谁），免疫 2% 利率边界与数据源口径变更。
- **纽约时区改用 `ZoneInfo("America/New_York")`**，夏令时不再慢 1 小时。
- **广度记录 `breadth_as_of`**（最后一根日线日期）而非计算时刻，假日跑任务不再刷出「假新鲜」时间戳。
- **广度样本门槛 450/500（90%）**，并把缺失家数显示在卡片上（原 350 让 30% 失败被吸收，产生幸存者偏差）。
- **Polymarket 按截止日就近匹配子市场**，不再用 `max(yes_prob)` 取到最远截止日的概率；匹配不可信时置灰。
- **AAII 表单三项求和校验**（100%±1），防止少打一位小数把「中性」翻成「极热红灯」。
- **保存失败不再写本地**：遇 409/422 自动重拉 sha 重试一次；仍失败则明确报错，避免「本地看似存住、刷新又回退」的假成功。

**新增文件**
- `breadth_history.json`：广度历史序列，用于「标普 20 日新高但广度未新高」的顶背离检测（由 Actions 自动维护，**需一并提交到仓库**）。
- `selftest_signal_logic.py`：纯函数回归测试（不联网、不启 Streamlit）。

**GitHub Actions 修复**
- 原 `git add a b c || true` 在任一文件不存在时会整体失败、一个文件都不 stage，而 `git diff --staged --quiet` 返回 0 → 跳过 commit → workflow 仍显示绿色（广度因此从未写回仓库）。
- 现在逐个 `test -f` 后 add，区分「无变化」与「无可提交文件」，加 `git pull --rebase` 重试，并在最后一步校验远端 `macro_config.json` 确实带回了 `breadth_as_of` 等字段。

## 本地自测

```bash
python selftest_signal_logic.py
```

覆盖：ERP 分位插值、分级函数边界、unknown 不计入分母、`^TNX` 双口径归一、合约标题日期抽取与就近匹配、AAII 语义、广度 200 日线转弱不被掩盖、归档分位微调。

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

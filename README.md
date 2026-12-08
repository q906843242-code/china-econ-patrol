# 中国政经与舆论早报：云端自动巡检 + 微信推送

完全脱离电脑与本地软件运行：由 **GitHub Actions** 定时触发，免费四轨抓取权威新闻源（**政经权威 + 宏观市场 + 国内社会舆论 + 外媒涉华**），调用 **Gemini API** 以国内政经权威动态为主线、配合社会热点与外媒视角做交叉解读，写入仓库内的 [经济会议台账.md](./经济会议台账.md)，并将**报刊级 HTML 卡片**按“无实质动态不打扰”原则直推个人微信。

## 核心机制

| 项目 | 规则 |
|---|---|
| 多源直抓（0 搜索配额） | 🏛️ **官媒直抓**：央视网《新闻联播》完整目录 + 《人民日报》官方电子版（头版/要闻/评论三版）+ 《求是》网最新刊发/调研 + 中国政府网最新政策文件 JSON & 要闻<br/>📊 **宏观市场**：外贸/物价/楼市/股市硬数据<br/>🔥 **国内社会舆论**：按热门度、重要性与特殊性多条精选（过滤娱乐八卦）<br/>🌍 **外媒涉华**：路透/彭博/FT/CNBC/联合早报等多视角报道 + 内外温差评析 |
| AI 筛选与交叉研判 | 新版 `google-genai` Interactions API + 严格 JSON Schema，内置自动容灾降级：`gemini-4-hydrogen` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`（免费层 Key 稳跑） |
| 微信精排早报 | PushPlus 采用移动端报刊级 **HTML 分区卡片**（深蓝政经主线 + 暖橙社会舆论 + 青绿外媒观察 + 30秒速览 + 综合研判）；Server酱自动输出 Markdown |
| 日常巡检 | 工作日北京时间 `08:30` 自动执行（GitHub Actions cron：`30 0 * * 1-5`） |
| 关键节点复盘 | `12月20日`（中央经济工作会议）、`3月10日`（两会政府工作报告）、`3月15日`（两会预算报告）北京时间 `09:00` 自动切入深度复盘模式，逐条核对**五项验真尺** |
| 静默防打扰 | 工作日无实质会议时仅静默记录台账，**不发微信**；有干货或复盘节点立即推微信 |
| 微信推送通道 | 兼容 **PushPlus（推荐，需先完成实名认证）** 和 **Server酱**，配哪个自动走哪个 |

---

## 3 分钟网页上线指南（无需安装 Git）

### 第 1 步：在 GitHub 新建私有仓库
1. 登录 GitHub（https://github.com/new ）。
2. Repository name 填 `china-econ-patrol`，可见性选 **Private（私有）**，勾选 **Add a README file**，点击 **Create repository**。
   > GitHub 免费账号私有仓库每月含 2000 分钟 Actions 额度，本项目每次运行约 30 秒，每月仅耗约 15 分钟，完全免费。

### 第 2 步：网页直接上传项目文件
在新建的仓库主页点击 **Add file → Upload files**，把本地项目目录里的以下文件拖进去（注意不要上传 `.venv` 和 `.env`）：
- `requirements.txt`
- `经济会议台账.md`
- `README.md`
- `src/patrol.py`（可直接把 `src` 文件夹整体拖入）
- `.github/workflows/econ-patrol.yml`（如果网页拖拽忽略了 `.github` 隐藏目录，可点 **Add file → Create new file**，在文件名框里直接输入 `.github/workflows/econ-patrol.yml`，把本地文件内容粘进去保存即可）

### 第 3 步：在 GitHub 配置 2 个 Secrets
打开仓库 **Settings → Secrets and variables → Actions → Repository secrets → New repository secret**：

| Secret 名称 | 值 |
|---|---|
| `GEMINI_API_KEY` | 你的 Gemini API Key |
| `PUSHPLUS_TOKEN` | 你的 PushPlus Token（若用 Server酱 则建 `SERVERCHAN_SENDKEY`） |

> 可选：如需自定义优先模型，可在同页 **Variables** 标签下新增 `GEMINI_MODEL`（默认依次尝试 `gemini-4-hydrogen` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`）。

### 第 4 步：一键点跑验证云端闭环
打开仓库 **Actions** 页面 → 左侧点 **China Economy Patrol & WeChat Push** → 右上角点 **Run workflow**：
1. 勾选 `always_push` + `force_run` 点运行；
2. 约 30 秒后微信收到云端发出的巡检卡片，且仓库里 `经济会议台账.md` 自动新增一条 commit，即彻底上线完成！

---

## 使用提醒

1. **GitHub Actions 定时轻微偏移**：云端免费调度在高峰期可能有 5—20 分钟延迟，属正常现象。
2. **自动保活**：因为每个工作日都会自动提交 `经济会议台账.md`，不会触发 GitHub 60 天无提交自动休眠限制。
3. **异常提醒**：若某天运行报错，GitHub Actions 会自动发邮件到你的绑定邮箱。

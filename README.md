# Chat Companion Windows（伴聊助手）

> 基于 [JevChat-Windows](https://github.com/jev-chat/jev-chat-windows)（MIT）深度二次开发，面向 Windows 桌面聊天窗口（微信 / KakaoTalk 等）的**无侵入侧边挂耳伴聊与本地个人 Agent 记忆同步工具**。

只通过 Windows Graphics Capture 截图 + 本地离线 OCR 读取当前可见聊天画面：**不 hook、不注入、不读聊天数据库、不解密、不碰进程内存；截图仅存内存不落盘、不上传；回复永远由用户手动确认发送。**

---

## 核心特性（相对上游的深度改造）

### 1. 极简流线挂耳 + 歌词式建议条（告别常驻大窗口）
- **44px 纤细蓝紫流线侧耳**：紧密贴合聊天窗口外缘（无遮挡、无强行置顶霸屏，Z 轴严格绑定在聊天窗口正上方一层，不压住贴图/截图工具），支持一键折叠成 16px 水滴拉耳，悬停丝滑展开。
- **三键极简功能栏**：
  - **伴聊**：按当前会话单独开关并**持久化记住上次状态**（关闭后立刻隐藏底部提示条且零 AI 调用；切回其他会话自动还原该会话设置）。
  - **同步**：按当前会话一键启停本地 JSONL 旁路落盘，为你的个人 Agent 持续沉淀实时聊天记忆（全量保留，不受群聊降噪影响）。
  - **设置**：有新版更新时仅右上角亮小红点提醒，平时零打扰。
- **歌词式建议条（方案 D）**：默认精巧单行展示首选推荐，悬停或点击丝滑展开紧凑 3 条完整候选；窗口靠近屏幕底边或全屏最大化时自动换位，**绝不遮挡聊天输入框**。
- **1.5px 蓝紫微光细框**：Win11 下关闭原生系统粗黄框，改绘与挂耳无缝衔接的极细蓝紫渐变框（设置中可随时一键关闭，挂耳框同步隐藏）。
- **后台静默运行 + 单实例守护**：关闭设置窗仅隐藏不退出，常驻系统托盘；Windows 命名互斥体保证单实例运行，重复启动自动平滑接管。

### 2. 免 API Key 接入 6 大厂 CLI Agent + 自由搭配 API Key
- **CLI Agent（免 API Key）**：内置 **Codex CLI / Claude Code / Gemini CLI / Qwen Code / OpenCode / Kimi CLI** 一键自动检测、一键安装、一键打开登录终端与测试连接；Windows 下自动注入系统代理并带子进程树回收防死锁。
- **API Key 直连**：支持 DeepSeek、OpenRouter、OpenAI、Anthropic、Google Gemini、Moonshot、智谱、通义、硅基流动、OpenCode Go 及自定义 OpenAI / Anthropic 兼容接口；Key 仅存 Windows 注册表用户环境变量（`HKCU\Environment`），绝不落盘。
- **独立「深度思考模式」与可选「判断 · Jev」**：起草大框内二选一清晰互斥，底部共享深度思考开关（同时打通 API `thinking` 与 Codex CLI `--effort`）；下方独立「判断 · Jev（可选）」开关，API / CLI 模式均可按需叠加情感判断与概率排序。

### 3. 实时口吻学习 + 群聊三道防噪护栏
- **实时口吻学习（`app/persona.py`）**：当你未采纳 AI 建议而人工手打回复时，自动在本地记录 `(对方语境, 弃用建议, 你实际回复)` 对比纠偏样本与口吻画像（`persona.json`，不进 Git），越聊越像你本人，零额外 API 开销。
- **群聊防噪与旁观搭话视角**：内置群聊噪点过滤（纯表情/单字/笑声不冲掉现有合理建议）、防抖合并与「待发建议软刷新」保护，并修正多人闲聊时的角色错位问题。

### 4. 本地个人 Agent 记忆同步（JSONL）
- 开启「同步」的会话会自动按 `<会话名>.jsonl` 追加写入自定义目录（默认 `%USERPROFILE%\JevChat-collected`），每行一条标准 UTF-8 JSON：
  ```json
  {"ts": "2026-12-29T13:21:40+08:00", "chat": "项目讨论群", "who": "her", "name": "同事A", "text": "下午三点对齐一下方案"}
  ```
- 可直接接入 OpenClaw / Muse / MIBO 或任意个人 Agent 作为长期生活与工作上下文来源。

### 5. 原生 Windows 窗框 + Apple HIG 设置页 + 主题跟随
- 保留原生 Windows 标题栏与窗口控制按钮（随深浅色通过 DWM 自动同步），内部采用 Apple 语义色与 4 栏横向分标签布局。
- 外观支持 **浅色 / 深色 / 跟随聊天窗**（根据聊天窗口底色亮度自动联动）。

---

## 快速开始

### 环境要求
- **Windows 10 1903+ / Windows 11**（推荐 Win11 以隐藏系统黄色采集框）
- **Python 3.10 – 3.12**（`rapidocr-onnxruntime 1.4.x` 要求 `<3.13`）
- 任选其一模型驱动：本机已登录的 CLI Agent（如 Codex CLI），或任意大模型 API Key

### 安装与运行

```powershell
git clone https://github.com/c-mikey/chat-companion-windows.git
cd chat-companion-windows
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

安装完成后，日常可直接双击根目录下的 **`启动Jev伴聊.bat`** 无黑框后台启动。

### 运行自测

```powershell
.\.venv\Scripts\python.exe tests\test_jev_redesign.py
```

### 本地打包（可选）

```powershell
.\build.bat
```

---

## 隐私与安全硬约束

1. **只读当前屏幕可见窗口**：基于 Windows Graphics Capture + 离线 RapidOCR / Windows OCR，绝不 hook、不注入、不读取聊天数据库或进程内存。
2. **帧画面仅驻内存**：截屏 numpy 帧全程不写磁盘、不进日志、不上传。
3. **发送永远手动**：点击建议仅填入输入框，绝不自动按回车或触发发送。
4. **密钥不落代码与配置文件**：`JEV_API_KEY`、`LLM_API_KEY` 仅存用户环境变量；个人配置 `config.json` 与口吻库 `persona.json` 均在 `.gitignore` 中排除。
5. **静默期零调用**：仅在开启伴聊的会话收到对方新消息时调用模型；支持按会话静音和全局暂停。

---

## 项目结构

```text
main.py                 主进程：UI 调度、群聊防噪护栏、口吻学习与看门狗
app/
  capture.py            聊天窗口查找、WGC 采集与消息区像素锚点定位
  chatapps.py           多聊天软件适配（微信 / KakaoTalk，可扩展）
  ocr.py                离线 RapidOCR / Windows OCR 识别、气泡归属与去重
  worker.py             独立采集与 OCR 子进程 + 聊天窗底色主题探测
  overlay.py            44px 蓝紫流线侧耳、1.5px 渐变微光框、歌词建议条与托盘
  settings_win.py       原生 Windows 标题栏 + Apple HIG 4 标签设置窗
  window_track.py       DWM 精确贴边、Z 轴图层绑定与全场景边界自适应
  collector.py          按会话 UTF-8 JSONL 旁路落盘引擎（支持自定义目录）
  persona.py            本地实时口吻学习与对比纠偏引擎
  single_instance.py    Windows 命名互斥体单实例守护
  settings.py           配置持久化（config.json）与环境变量密钥读写
  fill.py               剪贴板填入输入框（绝不自动发送）
core/
  cli_agents.py         6 大厂 CLI Agent 探测、安装、系统代理注入与进程树防死锁
  engine.py             分析调度：支持 CLI/API 极速并行与可选 Jev 判断排序
  draft.py              反 AI 味起草提示词、群聊旁观视角与噪点过滤
  llm.py / providers.py 多协议官方 SDK 适配层
  jev_client.py         可选 Jev 情感判断与候选打分客户端
tests/
  test_jev_redesign.py  全链路回归自测套件
```

---

## 致谢与许可

- 本项目基于 [JevChat-Windows](https://github.com/jev-chat/jev-chat-windows)（MIT）二次开发，上游判断内核与题目口径源于 [Finderchangchang/jev-chat-JARVIS](https://github.com/Finderchangchang/jev-chat-JARVIS)。
- 本项目自身代码沿用 [MIT License](LICENSE) 开源，第三方依赖许可与商用说明请查阅 [NOTICE](NOTICE)（注意 `PySide6-Fluent-Widgets` 为 GPLv3，发布包商用需遵循其许可要求）。
- 请仅用于自己设备上、自己有权查看的聊天窗口，并遵守相关软件使用条款与法律法规。

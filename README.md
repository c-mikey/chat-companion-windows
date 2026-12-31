# Chat Companion Windows（伴聊助手）

<p align="center">
  <img src="docs/promo/01-hero.png" width="100%" alt="Chat Companion Windows — 贴在聊天窗旁的无侵入 AI 伴聊与个人 Agent 记忆之眼" />
</p>

<p align="center">
  <strong>贴在 Windows 聊天窗口外缘的轻量 AI 伴聊与个人 Agent 本地记忆同步工具</strong><br />
  不 hook · 不注入 · 不读数据库 · 本地识别文字 · 由你手动确认发送
</p>

<p align="center">
  <a href="https://github.com/c-mikey/chat-companion-windows/releases/latest"><strong>下载 Windows 版</strong></a>
  · 完整解压 ZIP 后运行 <code>chat-companion-windows.exe</code>
</p>

> 支持 Windows 版微信、QQ、飞书和 KakaoTalk。通过 Windows Graphics Capture 与本地 OCR 识别当前可见对话，提供回复建议，可按会话将文字记录保存为 UTF-8 JSONL 文件。

---

## 设计与功能亮点

### 1. 贴边轻交互：不占屏、不挡字、记住每个对话的习惯

<p align="center">
  <img src="docs/promo/02-ux.png" width="100%" alt="贴边流线侧耳、歌词式建议条与按会话持久化开关" />
</p>

- **44px 蓝紫流线侧耳**：紧贴聊天窗口外缘无缝展开，Z 轴严格绑定在聊天窗口正上方一层（不强行全局置顶，不压住截图/贴图工具）；内含 **伴聊 / 关系 / 同步 / 设置** 四键，其中「关系」按钮动态显示当前对话关系，点一下 1 秒切换（恋人/朋友/群友/同事/客户/家人/自定义）并按对话永久记住；点击底部箭头可折叠为 16px 水滴拉耳，悬停自动展开。
- **歌词式建议条**：平时仅以单行胶囊显示首选推荐，鼠标悬停或点击展开全部 3 条完整候选；点击任意一条直接填入输入框，窗口贴底或全屏时自动换位，绝不遮挡输入区。
- **新会话默认关闭伴聊和同步**。首次识别会话时，Jev 会记住当时的两个开关。之后调整「新会话默认设置」不会改动已识别会话。需要单独更改时，点击挂耳上的「伴聊」或「同步」。
- **会话名称纠错**。在「同步与记录」中点击当前会话旁的「更正」，或点击名单里的会话标签。Jev 会记住更正后的名字，保留同步、伴聊和关系设置。
- **微信朋友圈评论提示**。在微信 4.x 的朋友圈中用挂耳「评论」单独开启。打开一条动态的评论框后，点击建议即可填入。朋友圈不计入聊天会话名单。
- **可选蓝紫微光细框**：Win11 下自动隐藏系统黄色采集框，改绘 1.5px 蓝紫渐变外框，可在设置页一键关闭（挂耳边框同步收隐）。

---

### 2. 用已登录的 CLI 起草，或通过 API Key 直连

<p align="center">
  <img src="docs/promo/03-cli-agents.png" width="100%" alt="CLI Agent 免 API Key 接入与 API Key 直连双轨模型架构" />
</p>

- **CLI Agent** 支持 Codex CLI、Claude Code、Gemini CLI、Antigravity CLI、Qwen Code、OpenCode 和 Kimi CLI。每个工具单独记住起草模型，留空时使用工具默认模型。「检测到凭据」仅说明发现了本地登录信息。点击「测试连接」会向所选模型发送固定测试消息，可能消耗额度，收到预期回复后启用该工具。
- **Antigravity CLI** 使用 Google 的 `agy` 命令，与 `gemini` 分开登录。在菜单中选择 Antigravity CLI，按[官方指南](https://antigravity.google/docs/getting-started/?tab=cli)安装后点「重新检测」，再点「终端登录」完成 Google 授权。返回后重新检测或测试连接。测试会向当前模型发送一条固定测试消息，可能消耗额度。此连接只提交文字，朋友圈评论使用本机识别的文字。
- **Codex 速度**仅在选择 Codex CLI 时显示。首次连接沿用当时的 Codex 速度，此后在伴聊中独立选择「标准」或「Fast」，下次起草生效。Fast 请求优先处理，可能消耗更多额度，实际支持情况取决于账号与模型。切换速度不影响深度思考、Codex 全局设置或其他连接方式。
- **API Key 直连模式**：内置 DeepSeek、OpenRouter、OpenAI、Anthropic、Google Gemini、Moonshot、智谱、通义、硅基流动、OpenCode Go 及自定义 OpenAI / Anthropic 兼容接口，Key 仅存 Windows 用户环境变量。
- **深度思考**。伴聊能对 Codex、Claude Code、Antigravity 和 Kimi CLI 发送推理设置，具体效果取决于模型。Gemini CLI、Qwen Code 和 OpenCode 沿用工具自身的设置。API 直连时，开关根据服务商接口显示可用状态。切换到暂不支持的连接会保留原来的偏好。
- **Jev 情绪分析** 使用单独的密钥为单聊建议排序，可独立开启。

---

### 3. 越聊越像你本人 × 个人 Agent 实时记忆之眼

<p align="center">
  <img src="docs/promo/04-memory-persona.png" width="100%" alt="实时口吻学习与本地 UTF-8 JSONL 个人 Agent 记忆通道" />
</p>

- **实时口吻学习**：当你未采纳建议而人工手打回复时，本地自动记录对比纠偏样本并提炼句长、标点、语气词等口吻画像（保存在本地 `persona.json`），零额外 API 费用，让后续推荐快速贴近你本人的真实表达。
- **群聊防噪与旁观搭话视角**：内置群聊噪点过滤（纯表情/单字/笑声不冲掉现有合理建议）、防抖合并与「待发建议软刷新」保护，避免多人闲聊时的角色错位。
- **本地 JSONL 记忆通道**：开启「同步」的会话会按 `<会话名>.jsonl` 实时追加写入自定义目录（默认 `%USERPROFILE%\JevChat-collected`），全量保留每条消息，零服务器直接喂给个人 AI Agent 或知识库：
  ```json
  {"ts": "2026-12-29T14:05:00+08:00", "captured_at": "2026-12-31T16:01:12+08:00", "time_source": "label", "order": 1024, "msg_id": "a76f1e2cefd74ef8aa5a24336284a988", "chat": "产品设计协作群", "who": "her", "name": "林知夏", "text": "今天下班前定稿？确认完我把切图归档"}
  ```

  上翻聊天会补录较早的消息。实时列表按对话顺序显示，JSONL 只在末尾追加。外部助手可以继续按文件位置增量读取，再按同一会话的数值字段 `order` 从小到大排列。旧行没有该字段时使用从 1 开始的原始行号乘以 1024。顺序值可以是负数或小数。

  `captured_at` 是采集时间。查看 `ts` 时需同时看 `time_source`。值为 `label` 表示聊天窗口显示的分钟，秒补零。值为 `group` 表示沿用同组时间，列表标「约」。值为 `capture` 表示没有可靠的发送时间，`ts` 暂用采集时间，若有下一条分隔时间，`before_ts` 表示这条消息在它之前。

  上翻后才看见分隔时间时，列表立即校正。下一条新增记录可在 `time_updates` 数组中附带先前消息的 `msg_id`、`ts` 和 `time_source`。读取时按 ID 更新对应的时间，保留原顺序。单独的时间校正不会额外写一条消息。

---

### 4. 隐私与安全硬边界

<p align="center">
  <img src="docs/promo/05-privacy.png" width="100%" alt="五重隐私与安全架构边界" />
</p>

- **零 Hook 零注入**：仅通过 Windows Graphics Capture 截取自己可见的聊天窗口 + 离线 RapidOCR / Windows OCR，绝不 hook、不注入、不读数据库、不碰进程内存。
- **会话偏好**。为了记住已识别会话的开关，Jev 在本机保存会话标识和设置。Windows 下，自动记忆的会话名称使用当前用户的系统数据保护功能保存。手动设置的名单、关系和别名仍以原名保存在本机配置中。升级后，旧版未留下可识别记录的会话会在下次识别时采用当时的默认值。
- **模型接收的内容**。聊天文字在本机识别。开启伴聊后，相关对话内容会交给你配置的模型或 CLI 生成建议。开启「回复偏好」中的「评论参考配图」后，支持图片的接口会收到当前动态的裁剪图。CLI 中仅 Codex 和 Claude Code 2.1.275 及以上版本可传图。Codex 使用临时图片，Claude Code 通过标准输入接收图片。关闭配图后只发送文字。建议栏的「看图」表示成功的请求附带图片，改用识别文字时会显示「文字」。
- **永远手动发送**：点击建议只粘贴进输入框，绝不自动按回车或替你发送。
- **密钥存储**：`JEV_API_KEY` 与 `LLM_API_KEY` 保存在当前 Windows 用户的环境变量中，不随便携版 ZIP 携带；个人配置 `config.json` 与口吻库 `persona.json` 均不进 Git。
- **原生体验与主题跟随**：保留 Windows 原生标题栏与系统托盘常驻，外观支持 **浅色 / 深色 / 跟随聊天窗** 自动切换。

---

## 快速开始

### 直接使用 Windows 版

1. 在 Windows 10 1903 及以上版本或 Windows 11 上，打开 [最新版下载页](https://github.com/c-mikey/chat-companion-windows/releases/latest)，下载附件中以 `chat-companion-windows-v` 开头的 ZIP。
2. 完整解压到可写目录，双击 `chat-companion-windows.exe`。保留同目录下的 `_internal` 文件夹，无需另装 Python。
3. 打开微信等聊天软件。便携版不含密钥或 CLI 登录凭据。首次使用时，在「模型与 Agent」中登录自己的 CLI Agent，或填写自己的模型 API Key。当前 Windows 用户已有的密钥或 CLI 登录可以继续使用。新会话的伴聊和同步默认关闭，按需单独开启。

如需使用「Jev 情绪分析」，请打开开关，选择服务商后点击「创建密钥 ↗」。登录 [OpenRouter](https://openrouter.ai/settings/keys) 或 [TypeSafe](https://console.typesafe.ai/settings/keys) 创建密钥，复制并粘贴到「API 密钥」。OpenRouter 可直接点模型框右侧的箭头选择预设，「验证密钥」只检查密钥。TypeSafe 直连可点击「获取模型」后选择。选好后点击「保存设置」。切换来源时需重新填写对应的密钥。判断服务可能单独收费。

升级前请从托盘退出旧版，备份并保留原目录的 `config.json` 和 `persona.json`（如有），将它们复制到新版本的可执行文件旁。

### 从源码启动

使用 Python 3.10 至 3.12。

```powershell
git clone https://github.com/c-mikey/chat-companion-windows.git
cd chat-companion-windows
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

依赖安装完成后，日常可直接双击根目录下的 **`启动Jev伴聊.bat`** 无黑框后台运行（支持单实例守护与右下角系统托盘常驻）。

---

## 使用说明

1. **配置模型引擎**：点击挂耳上的 **「设置」→「模型与 Agent」**：
   - 使用 **CLI Agent** 时，选择已登录的工具，或按提示安装和登录。
   - 使用 **API Key 直连** 时，选择服务商、填入密钥与模型后保存。
   - 开关即时生效。编辑文本和密钥后，点「保存设置」或按 Ctrl+S 应用，也可点「还原」放弃未保存的编辑。
2. **日常伴聊**：
   - 在「设置 → 同步与记录 → 聊天软件」选择要跟随的客户端。首次安装默认开启微信与 KakaoTalk，QQ 与飞书按需开启。切到对应的聊天窗口时，挂耳会跟过去，一次只跟随一个窗口；
   - QQ、飞书支持普通文字单聊和群聊。请仅在允许截屏的会话中使用。只识别屏幕可见区域，图片、复杂卡片、特殊主题和同名会话可能识别不准。填入前请核对会话，发送由你确认；
   - QQ 和飞书可填写「账号标记」。同一软件有多个账号时，切换前请先关闭该软件的跟随，切换后手动更改标记再开启。Jev 不读取登录身份，同一软件同时登录多个账号时无法自动区分；
   - 最小化或隐藏聊天窗口时，伴聊暂停采集。重新打开后自动继续，只能识别恢复时仍在画面中的消息；
   - 收到对方新消息后，窗口下方自动出现单行推荐，点击直接填入输入框（发送永远由你确认），悬停或点击 `3条 ▾` 查看全部候选；
   - 对话回复或朋友圈评论都可以点「换一批」重新起草。每次都会调用当前模型，可能消耗额度。若提示「新消息 · 刷新」，点击后会按最新消息生成建议；
   - 点击挂耳 **「伴聊」** 可按当前对话随时开启或关闭，并自动记住该对话的默认状态。
3. **开启聊天记录本地同步**：
   - 点击挂耳 **「同步」** 开启当前会话落盘，在 **「设置」→「同步与记录」** 可自定义目标文件夹并查看已开启同步的会话列表。微信沿用原目录，其他软件在各自的子目录保存。设置了账号标记时，记录再按标记分目录存储。
4. **更正或合并会话名称**
   - 在「同步与记录」的会话名单中点击标签，或选中后按 F2。输入正确名称，点击「保存更正」。
   - 已有同名会话时，确认是同一个人或群再点击「确认合并」。优先保留目标会话已设置的各项偏好，未设置的沿用原会话。
   - 更正后，Jev 会同步更改当前同步目录中的 JSONL 文件名和记录里的会话名。以后识别到原名称也会续写到新文件，聊天软件里的备注保持原样。确认合并后，两份记录按时间汇入同一个文件，保留全部消息。不同会话在 Windows 上对应同一文件名时，Jev 会加编号区分。
5. **全局暂停与退出**：
   - 右键挂耳或右下角系统托盘图标，可随时「暂停全局采集」或「退出」程序；直接关闭设置窗口仅隐藏界面，保持后台静默运行。

### 运行自测与本地打包

```powershell
# 运行全链路自动化测试
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe tests\test_jev_redesign.py

# 本地打包为独立可执行目录（dist\chat-companion-windows\）
.\build.bat
```

---

## 项目结构

```text
main.py                 主进程：UI 调度、群聊防噪护栏、口吻学习与看门狗
app/
  capture.py            聊天窗口查找、WGC 采集与消息区像素锚点定位
  chatapps.py           平台识别、会话与账号标记
  host_selection.py     跟随已开启的前台聊天窗口
  desktop_chat.py       QQ、飞书聊天布局与输入区域定位
  moments.py            微信朋友圈识别、绿色评论框定位与单条动态精准裁剪
  ocr.py                离线 RapidOCR / Windows OCR 识别、气泡归属与去重
  worker.py             独立采集与 OCR 子进程 + 聊天窗底色主题探测
  overlay.py            44px 蓝紫流线侧耳、1.5px 渐变微光框、歌词建议条与托盘
  settings_win.py       原生 Windows 标题栏 + Apple 风格 4 标签设置窗
  window_track.py       DWM 精确贴边、Z 轴图层绑定与全场景边界自适应
  collector.py          按会话 UTF-8 JSONL 旁路落盘引擎（支持自定义目录）
  persona.py            本地实时口吻学习与对比纠偏引擎
  single_instance.py    Windows 命名互斥体单实例守护
  settings.py           配置持久化（config.json）与环境变量密钥读写
  fill.py               剪贴板填入输入框（绝不自动发送）
core/
  cli_agents.py         CLI Agent 探测、安装、代理与子进程管理
  engine.py             分析调度：支持 CLI/API 极速并行与可选 Jev 判断排序
  draft.py              反 AI 味起草提示词、群聊旁观视角与噪点过滤
  llm.py / providers.py 多协议官方 SDK 适配层
  jev_client.py         可选 Jev 情感判断与候选打分客户端
docs/promo/             产品宣传页与高清宣传海报素材
tests/                  全链路回归测试套件
```

---

## 致谢与许可

- 本项目基于 [JevChat-Windows](https://github.com/jev-chat/jev-chat-windows)（MIT）二次开发，判断内核与题目口径源于 [Finderchangchang/jev-chat-JARVIS](https://github.com/Finderchangchang/jev-chat-JARVIS)。
- 本项目自身代码沿用 [MIT License](LICENSE) 开源，第三方依赖许可与商用说明请参阅 [NOTICE](NOTICE)（其中 `PySide6-Fluent-Widgets` 为 GPLv3，发布包商用需遵循其许可协议）。
- 请仅用于自己设备上、自己有权查看的聊天窗口，并遵守相关软件使用条款与当地法律法规。

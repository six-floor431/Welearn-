# Welearn解放助手

面向课程学习场景的现代 Windows 原生桌面客户端，采用 PySide6 图形界面与拟人化单通道串行节流引擎，支持课程自主学习与**老师发布的作业任务**完成，双击 `.exe` 即可直接启动使用，无需配置命令行环境。

- **项目地址**：https://github.com/six-floor431/Welearn-

## 1.2.7 更新

- 修复课程页解析出 JS 变量名导致 `classid=reData`、老师作业列表报 `ret=2001 参数错误` 的问题：`get_course_ids` 改为严格区分引号字符串与数字值，过滤 `reData` 等脚本变量名并优先选取纯数字有效 ID，主课程页未暴露非零 `classid` 时自动回退探查 `2019/student/course_info.aspx`；`fetch_tasks` 遇到无效占位 `classid` 直接跳过并给出提示。
- 新增常驻「一键填空答案（100% 回填真实答案）」快捷按钮：位于主操作区「开始任务」下方，点击后自动切换至「完成度与正确率」、将正确率设为 `100`（避免随机填错），课程模式下自动勾选「本次包含已完成小节」并立即回填当前勾选目标的真实答案。

## 1.2.6 更新

- 修复 `<et-item uuid="...">` 内含媒体/录音/无输入占位标签时 `u{uuid}_{index}` 槽位编号偏移的问题：改为严格按官方 DOM 槽位列表编号（并优先尊重 `et-index` 属性），确保写入的答案能被课件页面准确回显。
- 修复 `<et-blank key="...">` 同时存在提示正文时错误提取正文而非 `key` 的问题，以及 `data-controltype="filling"` 外层无 `data-id` 时丢失子输入框 `id` 的问题。
- 修复 `[INTERACTIONINFO]` 编码兼容性：`_js_escape_interaction` 精确对齐 JavaScript `escape()`（中文/日文/非 ASCII 使用 `%uXXXX`），避免前端 `unescape()` 回显乱码。
- 强化答题记录落盘与回退：`fetch_sco_interactions` 在默认 `scoAddr` 返回空地址或错误时也自动回退 `type=app` 包，并在提取成功时输出题量日志；新增 `resubmit_on_swallowed_interactions`，当服务端返回 `ret=0` 却回读为空时自动改用 `scorm2004_only` / `no_suffix` 补写并复核；`startsco160928` 补齐 `tid="-1"`。

## 1.2.5 更新

- 修复 `<et-item uuid="...">` 内混有多种题型时 `u{uuid}_{index}` 编号按题型循环顺序错位的问题：改为严格按 HTML 文档真实出现顺序编号，确保与课件页面回显控件一一对应。
- 修复 `setscoinfo` 未被服务器接收时仍继续调用 `savescoinfo160928` 的假完成问题：课程完成度、全流程与老师作业三个引擎在明确有答题记录但写入失败时不再标成「已完成」，避免点开后显示全空白记录；同时在 `savescoinfo160928` 补齐 `tid`、`session_time`、`total_time` 参数。
- 增强交互写入与模板定位兼容：`generate_sco_interactions` 在无 `uuid` 时改用基于 `scoid` 的稳定编号（不再生成 `interaction_0`）；`submit_sco_info_with_fallback` 新增 `scorm2004_only` 兼容策略（移除 `student_response` 镜像字段并保留 `[INTERACTIONINFO]` 后缀）；`fetch_sco_interactions` 解析旧版合页时优先隔离目标 `data-scoid` 区块，并在未提取到可自动写入题目时给出明确中文告警。

## 1.2.4 更新

- 修复教材/课程下拉框不可见向下箭头的问题：补齐 `QComboBox::down-arrow` 与右侧分隔线样式，并在顶部课程栏新增「共 N 本」数量徽章与「切换教材」快捷按钮。
- 强化教材列表字段兼容：`fetch_courses` 与界面渲染兼容 `id` / `cid` 及 `coursename` / `title` / `name` 字段，避免部分教材被过滤或显示为空白名称，并为长书名补充完整提示 tooltip。

## 1.2.3 更新

- 修复课程页模板先出现 `"classid":"0"` 时覆盖后续真实班级 ID 的问题：`get_course_ids` 优先选取非零有效 `uid` / `classid`，减少老师作业列表触发 `ret=2001 参数错误`。
- 优化未加入班级课程（`classid=0` 或空）时的老师作业拉取行为：不再重复请求接口报 `ret=2001`，直接提示当前课程未绑定班级；当接口仍返回 `ret=2001` 时附带 `cid`/`uid`/`classid` 诊断信息并对齐 `2019/student/course_info.aspx` Referer。
- 优化全部已完成目标的启动前提示：当所选开放小节均已标记「已完成」且未勾选补写开关时，在目标摘要栏直接提醒勾选「本次包含已完成小节」后再继续补写。

## 1.2.2 更新

- 自动适配环境变量与 Windows 系统代理（如 Clash/VPN/校园网代理），并尊重 `no_proxy` / `ProxyOverride`；当系统代理残留或不可达时自动降级直连，解决部分环境下登录报 `lookup welearn.sflep.com: no such host` 的问题。
- 重构网络异常与登录错误提示：将底层冗长英文异常映射为准确简明的中文诊断（区分 DNS 解析失败、代理异常、超时、连接中断、HTTPS 证书错误与账号密码错误），明确标注未进入账号密码校验阶段，不再将原始 URL 错误铺满弹窗。
- 登录校验优化：`code == -1` 但服务端已返回明确密码/账号/验证码/锁定错误时立即中止并透传原提示，避免无意义重试；`code == 1` 优先保留服务端具体提示文案。

## 1.2.1 更新

- 补齐作业任务路由与提交通道：任务解析兼容 `TaskMethod` / `method` 字段，新增 `StartTaskClassTest` / `ViewTaskClassTest`、`StartTaskPunchHomework`（`PunchTaskSubmit.aspx` 打卡周期窗口自动校验与提交）、`StartTaskMaterialReminder`（`TaskMaterial.aspx` 资料阅读）及 `StartTaskExerciseHomework` 识别。
- 补齐平台写作原生接口：识别 `TaskWriting.aspx` 内 `li_elist_<sid>` / `var SID`，自动经 `/ajax/subject.aspx?srcType=ajax&gss=<sid>` 读取题目详情、优先复用课件内置范文（`.samplePageBox .samplecon`），再经 `/ajax/essay.aspx?srcType=ajax&action=setask&sid=<sid>&tid=<tid>` 规范提交并携带停留秒数。
- 强化多教材题型解析与回显隔离：解析前同步剔除 `<et-script>` 听力原文；补齐 `<et-choice join="...">` 选词填空 `<span>` 下标映射、`data-controltype="choice"` 的 `data-itemtype="result"` 中 `Key: C` 兜底、合页教材 `[data-controltype="page"][data-id="<sco>"]` 隔离及含空格课件 URL 安全编码（不二次转义 `%20`）。
- 增强时长心跳可观测性：当 `keepsco_with_getticket_with_updatecmitime` 返回服务端 `seconds` 字段时，在实时日志中直接显示「服务端确认 +Xs」，方便判断平台是否实际计入时长。

## 1.2.0 更新

- 对齐时长心跳与保存协议：从 `startsco160928`（及 `getscoinfo_v7`）自动提取服务端返回的 `timelitsec` / `timelimitsec`，在课程完成度、学习时长、全流程与老师作业四种引擎的 `keepsco_with_getticket_with_updatecmitime` 中透传 `timelimitsec` 与字符串 `endcaltime="false"`，并在 `savescoinfo160928` 中统一携带 `endcaltime="false"`，避免服务端因缺少 `timelimitsec` 而将有效时长记为 0 秒。
- 扩展多教材路由解析与回退：新增纯 Python 安全解析 Angular SPA 课件 `res/script/main.js` 内 `bookInfo` 树的能力，当 `scoAddr` 缺失或异常时直接按 `ITEM-<uuid>` 精确映射 `data/{unit}/{seg}.html`；同时新增旧版 `m-<course>-<unit>-<sec>` 教材的 `unit_NN/mainK.html` 精确 `data-scoid` 扫描回退（严格隔离其他小节答案，不串写）。
- 扩展控件与答案属性解析：补齐 `data-controltype="choosebox"`（支持多空与独立 `data-id`）、`input/textarea[data-itemtype="input"]` 及 `data-right-answer`、`data-ans`、`data-answers` 等属性提取，并继续剔除反向布尔标记与开放占位文本。

## 1.1.9 更新

- 进度区新增「一键补写这 N 个已完成小节（回填答案）」快捷按钮：当课程任务因目标已标记完成而全部跳过时自动显现，点击即可开启本次重刷并立即开始写入，无需再手动找勾选框。
- 补充老师作业全部跳过（已完成）时的明确指引，直接提示前往「拟人策略」页关闭「刷完成度时自动跳过已完成小节」。

## 1.1.8 更新

- 新增 `scoAddr` 两段式回退：当默认 web 课件包返回 HTTP 404 或 OSS `NoSuchKey` 时自动补查 `type=app` 真实哈希包地址，覆盖目录名异常导致 web 包缺失的教材。
- 对齐前端回显编号与题型：按 `<et-item uuid="...">` 自动生成官方 `u{uuid}_{index}` 交互 ID；解析前剔除 `<et-mobile-only>` 重复分支；过滤 `Answers may/will vary` 等开放占位答案；补齐 `<et-multi-blank>`、`<et-matching>`、`<et-sort>`、`<et-tick-list>`、`<et-tick-blank>` 与 `data-controltype`（含真实 `data-id`、`data-itemtype="options"`、`data-itemtype="result"`）解析。
- 对齐 `setscoinfo` / `savescoinfo160928` 提交协议：默认携带 `tid="-1"`、小写 `isend="false"`、`cmi.location`/`cmi.exit` 与 13 位毫秒级 `cci.submit_time`；当 `savescoinfo160928` 返回 `isAutoCommit="true"` 时自动补发二段提交确认。

## 1.1.7 更新

- 优化「补写已完成小节」操作路径：「全部单元」模式下也可直接看到并勾选「本次包含已完成小节（补写答案/重刷，可能覆盖原成绩）」，任务结束后仍自动取消勾选防止误覆盖。
- 修复勾选「本次包含已完成小节」后点击「全选已开放单元」会意外取消勾选的问题。
- 优化全部跳过提示文案：明确显示「跳过原因：已完成 N」，不再易被误读为已执行完成。

## 1.1.6 更新

- 扩展多教材课件接口与题库兼容：新增 XML 题库解析、嵌套选项对象 `isCorrect`/`correct` 解析（并修复选项 `key` 误识别）、更多 `<et-match>`/`<et-drag>`/`<et-order>` 与目录模板路径（`pages/`、`assets/`、`html/`、`_data.json`、`.xml`）；当 `scoAddr` 为空或未匹配时自动从 `StudyCourse.aspx` 及入口页 `iframe`/配置中单层追踪同源或 `sflep.com` 题库链接。
- 强化防服务端拒收写入：三种模式统一补齐 `Origin` 与 `X-Requested-With` 同源请求头；`setscoinfo` 遭拒时自动按 `no_suffix` → `isend_true` → `compact` 策略逐级兼容重试（绝不清空答题记录伪造成功），并在写入失败时输出服务端原始 `ret`/`msg` 诊断原因。
- 新增写后轻量回读校验：当本次抓到新题目且方式 1 返回成功时自动核对服务端 `cmi.interactions`，若被静默吞空则如实告警并计入未同步统计。

## 1.1.5 更新

- 修复选项正确性判断缺陷：排除 `correct="false"` / `iscorrect="0"` / `data-solution="false"` 等反向标记，并确保独立试卷单选/多选命中布尔标记时提交控件真实 `value` 而非字面 `"true"`。
- 修复混合课件页面（同时含 `et-*` 与 `data-solution`/`data-answer`）漏题问题，扩展模板路径匹配（支持非纯数字单元路径、单段 hash 路径、inline `<script>` JSON 题库与转义地址），并增加错误选项按同题选项池选取与多备选填空取首项逻辑。
- 强化结果诚实提示：当 `setscoinfo`（方式 1）未获服务器确认时，在单节日志与任务汇总中明确告警点开题目可能无答案显示；讨论互评下拉打分自动跳过空占位项。

## 1.1.4 更新

- 修复课程完成度与全流程模式下未调用课件题目抓取导致「列表显示已完成，但点开题目答案空白」的问题；三种交卷模式（课程完成度、拟人全流程、老师作业）统一复用答题记录同步与无损保留逻辑。
- 兼容 `getscoinfo_v7` 返回 `comment` 末尾携带 `[INTERACTIONINFO]` 后缀的真实格式，并在交卷时保留服务端已有 `cmi.suspend_data`、原有 `cmi.interactions` 及交互明细，避免空包覆盖已做题目。
- 扩展课件模板路径候选（支持字母编号与多目录回退）和题型解析（覆盖属性答案、大小写判断、子选项标答、`data-answer` 与内嵌 JSON 题库），同时兼容 SCORM 1.2 / 2004 双字段格式与错题标答写入。
- 新增「交卷同步写入答题记录」策略开关（默认开启）；在日志与汇总中明确显示答题记录已写入 / 保留 / 未提取数量，未提取到模板时不再静默假装完整。

## 1.1.3 更新

- 刷新时按小节 ID 恢复选择。已选单元被替换，或启动时指定小节的顺序出现变化，程序会提示重新核对。无任务 ID 的作业直链改为独立勾选。
- 会话失效或触发手动验证时按实际处理量结算。仅保存草稿、部分保存失败和无法确认的提交会单独提示。提交时断线不会盲目重发，建议先到平台核对。
- 暂停时冻结运行计时。切换账号清空临时密钥、密码和绑定材料，切换课程也会清空绑定材料。更换 AI 接口时需要重新填写对应密钥。
- 附件丢失、录音格式不符或系统语音合成失败时，会提示检查材料，不再用替代文件提交。作业表单只允许向课程平台发送内容。
- 配置和历史记录先写入临时文件再替换。历史记录按最新在前保留 200 条，无法解析的历史文件会在下次追加时备份。

## 1.1.2 单元选择与任务结果

- 关闭「全部单元」后勾选单元即可选中整个单元。勾选具体小节会缩小范围，取消最后一个小节也会取消该单元。「全选已开放单元」会清除旧的小节限制。
- 「仅选未完成」只选明确未完成且开放的小节。状态未知的小节单独标出，手选整单元或使用「全部单元」时，这些小节仍在范围内。刷新恢复小节或筛选期间，需等勾选范围核对完毕才能启动。
- 默认跳过已完成小节。确需再次处理时，可以在手选范围下勾选「本次包含已完成小节」。此操作可能覆盖原成绩，任务结束后选项自动复位。时长模式使用单独的时长阈值设置。
- 若整批小节都被跳过，结果区会显示「全部跳过」和原因。老师作业列表的同步错误单独记录，可在作业页重试。

## 功能特性

- **原生桌面窗口体验**
  - 独立 Windows 图形窗口（无控制台黑框），配备全新设计的高清应用图标与高分屏清晰渲染。
  - 深色导航侧边栏 + 现代浅色工作台卡片 + 深色分级着色日志终端，内置一键跳转项目地址入口。
  - 登录一次即可在「课程学习」与「老师作业」以及多种学习模式之间无缝切换，自动复用会话。

- **课程学习与全类型老师作业支持**
  - **课程目录学习**：支持按单元/小节精细勾选，提供「完成度与正确率」「学习时长补录」「拟人全流程」三种模式。
  - **全类型老师作业**：自动同步课程「任务」页签下老师布置的全部任务并智能识别分类，涵盖 **教材 SCORM 练习、独立试卷测验、主观写作/翻译、口语录音上传、讨论发帖/互评、附件文件上传、外链阅读** 共 7 类任务，均严格遵循拟人化单通道串行节流引擎推进；内置可选 OpenAI 兼容 AI 助答配置（DeepSeek / 通义千问 / Kimi / 智谱 / OpenAI / 本地 Ollama）与离线 Word (`.docx`) / Windows 原生英文语音 (`.wav`) 素材生成器，所有草稿与素材自动留存本地。

- **拟人化防并发策略（禁止一次性同步刷完）**
  - **强制严格串行**：并发上限锁定为 1，彻底杜绝同时并发挂起全部章节或作业条目。
  - **人类节奏模拟**：支持单节/单题模拟作答停留、节间切换停顿、跨单元/跨作业翻页停顿、单元内随机穿插以及心跳上报随机抖动。
  - **防疲劳休息与单次配额**：支持每完成 N 项自动短休，并可设置单次最多处理条目数与最长运行时长上限，达到上限自动平稳收尾。
  - **四档预设与安全评分**：提供「稳健拟人（推荐）」「深度沉浸」「轻度高效」「自定义」四档预设及 0~100 实时安全仿真度评估。

- **可控执行与本地记录**
  - 任务运行中支持随时**暂停 / 继续**、**手动跳过当前等待**、**优雅停止**，配有总进度与当前条目双层倒计时进度条。
  - 支持关键词搜索课程单元与老师作业、「仅选未完成」快捷勾选、运行日志导出 `.txt` 以及本地历史记录统计与 `.csv` 导出。
  - 本地偏好保存至系统用户配置目录，**账号密码绝不落盘存储**。

## 能力边界与支持范围

### 已支持自动处理（严格串行拟人化推进）
- **课程目录常规学习**：教材目录内各单元、小节 SCORM 交互练习（完成度与正确率、时长补录、全流程），并自动尝试解析课件题目回填真实 `cmi.interactions` 答题明细。
- **老师发布的教材 SCORM 练习作业与课程提醒**（`TaskSco.aspx` / `StudyCourse.aspx` 体系，提交自动携带任务上下文 `tid`）。
- **独立考试 / 随堂测验 / 校级试卷**（`Test.aspx` / `SchoolTest.aspx`）：自动解析页面单选、多选、下拉、填空与主观题，优先读取页面内嵌标答、其余调用已配置的 AI 助答逐批推理作答，拟人停留后提交表单并保存本地答题草稿 JSON（亦可关闭自动交卷仅生成草稿核对）。
- **主观写作 / 作文 / 翻译作业**（`TaskWriting.aspx` / `Essay.aspx`）：自动读取题干与字数要求，支持自定义正文、AI 原创生成或结构化离线英文模板，拟人停留后提交并留存草稿。
- **口语录音 / 语音跟读任务**：教材 SCORM 口语练习直走 SCORM 提交；独立音频上传任务支持绑定本地音频文件或调用 Windows 原生语音引擎离线合成清晰英文朗读 `.wav` 上传并留存本地。
- **讨论区发帖 / 话题回帖 / 同伴互评**：自动读取讨论主题与已有回复上下文，生成自然贴合的发言或互评打分并提交。
- **附件上传类作业**（`TaskHomework.aspx`）：支持上传指定本地文件（Word / PDF / PPT / 图片等），未指定文件时可一键自动生成规范 Word (`.docx`) 文档并提交。
- **外链与站内普通阅读任务**（`TaskNormal.aspx` / 外部链接）：拟人访问与阅读停留，站内确认表单自动提交，需要第三方独立账号登录的外链自动提示并提供「网页打开」一键直达。

### 不支持 / 不绕过范围（安全红线）
- **强制人机校验与监考场景**：当登录或作答页面触发图形验证码、滑块人机验证、人脸识别或防切屏监考时，程序不会尝试绕过，将自动中止保护并提示前往官方网页端或 App 手动完成。
- **高度定制的前端异步交互页**：若个别学校或教师定制的非 SCORM 页面未暴露标准 HTML 表单且采用非标准加密接口，或口语任务强制依赖浏览器麦克风实时流录制（无文件上传口），程序会自动把生成的答案草稿、作文正文、`.docx` 附件或英文朗读 `.wav` 完整保存到本地 `task_drafts/` 目录并提示前往网页端粘贴/上传完成。

## 快速开始

### 方式一：直接运行 Windows 可执行文件（推荐）

从项目地址的 Releases 页面下载桌面端可执行文件后直接双击启动，无需安装 Python：

1. 在顶部账号栏输入账号和密码，点击「登录并同步课程」。
2. 在下拉框中选择课程，在左侧切换「课程目录」或「老师作业」，勾选需要完成的单元、小节或老师作业（也支持点击「仅选未完成」）。
3. 选择任务模式并填写正确率或每节学习时长（可填单个数值如 `90`，或英文逗号分隔的区间如 `85,98`）。
4. 如需调整防并发停留、休息频率或单次配额，可切换到左侧「拟人策略」页面自由配置。
5. 点击「开始任务」或「开始完成作业」，右侧监控面板与日志终端将实时展示执行进度。

### 方式二：从源码运行

运行环境要求：**Python 3.10+**（Windows 推荐 3.11 / 3.12）。

```powershell
# 1. 创建并启用虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装运行依赖
pip install -r requirements.txt

# 3. 启动桌面图形窗口
python main.py
```

### 方式三：自行打包为独立单文件 EXE

```powershell
# 安装运行与打包依赖
pip install -r requirements.txt -r requirements-dev.txt

# 一键生成无黑框单文件桌面程序
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
```

打包完成后，可执行文件位于 `dist\Welearn解放助手.exe`（构建脚本会自动打包高清应用图标与所需原生网络动态库）。

## 运行测试

```powershell
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -v
```

## 项目结构

```text
.
├── main.py                 # 桌面窗口应用入口
├── version.py              # 应用名称、版本号与项目地址定义
├── behavior.py             # 拟人化行为策略配置、正态采样、控制器与本地偏好持久化
├── welearn_common.py       # 线程安全会话、登录认证、容错重试、课程与老师作业查询
├── welearn_accuracy.py     # 课程完成度与正确率串行任务引擎
├── welearn_time.py         # 课程学习时长补录串行任务引擎
├── welearn_combo.py        # 课程拟人全流程（时长+完成度）串行任务引擎
├── welearn_homework.py     # 老师发布作业统一拟人化串行调度引擎
├── welearn_task_handlers.py # 6 类扩展老师作业(试卷/写作/口语/讨论/附件/外链)解析与提交引擎
├── ai_assistant.py         # OpenAI 兼容 AI 助答客户端与离线 Word(.docx)/英文语音(.wav)生成器
├── assets/
│   ├── app_icon.png        # 高清透明底应用图标
│   └── app_icon.ico        # Windows 多分辨率应用图标
├── ui/
│   ├── main_window.py      # 主窗口、课程学习与全类型老师作业工作台
│   ├── ai_dialog.py        # AI 助答与扩展作业策略配置弹窗
│   ├── strategy_page.py    # 拟人策略中心页面
│   ├── history_page.py     # 运行记录与统计页面
│   ├── workers.py          # 异步工作线程封装
│   ├── widgets.py          # 自定义开关、状态胶囊、分段选择器与卡片组件
│   ├── theme.py            # 现代桌面端样式表
│   └── icons.py            # 应用图标加载与内置矢量 SVG 图标集
├── scripts/
│   ├── build_exe.ps1       # Windows 单文件无控制台 EXE 一键打包脚本
│   └── make_icon.py        # 多尺寸应用图标生成脚本
├── tests/                  # 核心引擎、老师作业协议与桌面 UI 单元测试
├── requirements.txt        # 运行期依赖
└── requirements-dev.txt    # 测试与打包依赖
```

## 免责声明

本项目仅供个人技术学习与自动化测试研究使用，请合理控制使用频率并遵守相关平台规定，使用者需自行承担使用过程中的全部责任。

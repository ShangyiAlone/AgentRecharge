# AgentRecharge · 卡密兑换与人工支付

eSIM 空白卡与读卡器的 USDT 定价、库存及实物发货流程见 [实物商品说明](docs/physical-products.md)。

用户端首页展示商品目录，卡密模块位于 `/redeem`：**验证卡密 → 粘贴 Session JSON → 解析并确认账户 → 提交订单 → 查看结果**。不需要注册或登录本系统，商品名称、简述、详情、售价和上架状态在商品管理中配置。

管理员通过独立 `/admin` 入口登录（密码 + TOTP），生成卡密、查看订单，在自己电脑的隔离浏览器中核对用户身份并手动付款，最后登记真实支付结果。系统不执行自动扣款；支付卡号、CVV 和账单地址使用 `DATA_KEY` 加密保存，仅供管理员人工付款使用，登记「已使用」后立即擦除，只保留尾号、账单国、使用时间和订单，便于对账。

## 启动

当前工作区已有虚拟环境。更新数据库后启动：

```bash
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
bash scripts/dev.sh
```

商品首页为 `http://localhost:8000/`，卡密兑换位于 `/redeem`；管理员打开 `http://localhost:8000/admin`。

公开博客位于 `/blog/`。博客以 GitHub 仓库为版本来源：管理员在「博客管理 → 写文章」保存或发布时，正文提交为 `content/blog/<slug>.md`，上传图片提交到 `static/blog/<slug>/`。正文支持 Markdown 标题、列表、链接和图片，原始 HTML 不执行。发布后的文章可继续编辑或撤回为草稿；删除图片会同时删除仓库文件并更新正文。

启用方式：在 `.env` 中设置 `GITHUB_BLOG_REPO=owner/repo`、`GITHUB_BLOG_TOKEN=...`（细粒度令牌，只需该仓库 Contents 读写权限）和可选的 `GITHUB_BLOG_BRANCH`，重启后生效。未配置时编辑器仍可用，但只写入数据库。已经手工写在仓库里的文章，可在「博客管理」点「从 GitHub 同步」或执行 `python manage.py sync_blog` 导入；`python manage.py sync_blog --push` 会把数据库文章推送到仓库。生产容器只读，博客图片通过 `/blog/asset/blog/<slug>/<file>` 读取；本地缺失时从 GitHub 取回并缓存在 `/tmp`。

首篇 DITO 教程正文在 `content/blog/dito-esim.md`，配图位于 `static/blog/dito-esim/`。执行 `python manage.py publish_dito_article --publish` 可发布；重复执行不会新增重复文章，也不会覆盖后台编辑过的正文。

## 代理（下游经销商）

代理不是出口 IP。代理是拥有独立账号的下游经销商：管理员在「代理管理」生成一次性邀请码，经销商打开 `/agent/join/<token>` 设置用户名和密码后开通。代理登录 `/agent` 后只能看到自己的支付卡、卡密和由其卡密产生的充值记录，主站资源与代理资源互不可见。

- 支付卡池按 `agent` 字段隔离：主站订单只能绑定主站卡，代理订单只能绑定同一代理的卡；预留、登记已使用和卡密作废都会校验归属。
- 代理生成的卡密带 `agent` 归属；客户在主站兑换后，订单自动归到该代理，并由管理员使用同一代理的支付卡人工履约。
- 管理员可在代理管理中查看每个代理的支付卡数、未用卡密、订单数和成交金额，并停用/启用代理账号。
- 「出口 IP」模块已从后台移除：页面、接口和订单自动租用全部下线；数据库中的旧表保留，避免误删历史配置。

没有管理员时，在私密终端创建（没有默认密码）：

```bash
.venv/bin/python manage.py create_operator
```

新环境先运行 `bash scripts/setup.sh`。Web 服务依赖在 `requirements.txt` 中，带版本和下载哈希。运行时不需要 Node。

## 业务流程

1. 管理员登录，点击「生成卡密」，选择已上架的 GPT 商品并填写有效期，生成**一张**卡。方案名称和人民币面值取自商品配置。明文仅显示一次，关闭前须确认已保存。生成卡密本身不代表确认收到真实款项，收款由商家在线下自行核对。
2. 私密交付卡密。卡密不绑定网站账号，**持有者可以兑换一次**，请按现金凭证保管。丢失后只能作废尚未使用的卡密，再生成新卡。
3. 用户验证卡密。成功后在当前浏览器获得 10 分钟提交许可；验证和 Session 预览均不消耗卡密。
4. 用户粘贴本人或已获授权的 ChatGPT Session JSON。后端严格解析邮箱、账户 UUID、到期时间和令牌格式。预览信息是从 JSON 读取，**未在此步骤向 OpenAI 验证身份**。额外字段、指令、链接均不执行。
5. 用户核对邮箱与账户 ID，明确授权后提交。后端在一个事务中锁定卡密、检查日额度、一次核销并生成订单；同一请求重试不会生成第二单。Session 只在内存和请求正文中处理，不放入 URL 或 localStorage。
6. 用户在同一页面查看状态，后台每 8 秒查询一次。结果页面刷新仍可恢复；使用另一张卡会清除本浏览器的上一单查询入口。结果只含脱敏邮箱和处理状态，不提供 Session。
7. 管理员进入订单，接手处理或发送给已连接的本地浏览器助手。核对官方账单页中的账户和金额，**人工支付**。出现验证码、额外登录验证或扣款结果不明时停下处理，不能盲目再次付款。
8. 确认真实扣款与充值成功后，登记人民币成本（含卡费及汇兑费用）和唯一支付流水。完成即清理服务端会话资料。不能履约时转退款会立即清理会话，实际退款后再登记唯一退款流水。

管理员侧边栏提供概览、充值订单、卡密管理和商品管理。充值订单可勾选尚未扣款的待处理或处理中订单，批量标记为「已关闭」。关闭保留订单和卡密记录，清理登录资料并取消未完成的浏览器任务。

在已完成订单中可修正实际成本。概览按已登记成本和支付流水的完成订单汇总，合计利润为这些订单的卡密面值总和减去成本总和。需要补录的完成订单单独显示数量。

## 「直接打开已登录 GPT」的实际能力

**`accessToken` 不能当成网页登录 Cookie。** 官方 Session JSON 可能只包含访问令牌，缺少恢复网页登录所需的 `sessionToken`。这种订单可以提交人工确认，但后台明确标为「仅账户资料」，不能点击恢复登录；系统不会伪造已登录状态。

如果用户提供的 JSON 包含真实、有效且经授权提供的 `sessionToken`，本地助手会：

- 默认创建独立、非持久的 Chrome 上下文；可选付款模式使用本项目专用的本机目录（详见下文），不使用日常 Chrome 的配置目录。
- 仅向固定的 `.chatgpt.com` 域设置 `__Secure-next-auth.session-token` Cookie，不接受用户指定的域名、跳转 URL、脚本或其他 Cookie。
- 从官方会话端点读取邮箱与账户 ID，**两者都匹配订单**时才打开 `https://chatgpt.com/settings/billing?source=chatgpt_web_merged#pricing`。
- 会话无效、账户不符、平台额外验证或网络失败时关闭该临时上下文，并报告失败；不隐藏自动化、不绕过风控、不尝试付款。

这不是 OpenAI 官方的登录移交协议，Cookie 名称及平台行为可能变化。当前仅针对 **ChatGPT**，没有实现 Claude 的 Session 恢复。真实用户登录及支付未做实测；测试只使用虚构资料和浏览器模拟对象。

### 管理员本地浏览器助手

网站不能从云服务器直接弹出管理员电脑上的窗口。请在**管理员自己的电脑**运行：

```bash
uv pip install --python .venv/bin/python --require-hashes -r requirements-browser.txt
.venv/bin/python scripts/fulfillment_browser.py --server https://ai.ringguard.app
```

需要本机已安装 Google Chrome。浏览器依赖是独立锁文件，**不要安装到公网 Web 容器**。本地开发可使用 `--server http://localhost:8000`；非 loopback 地址强制 HTTPS，客户端不跟随重定向，也不关闭 TLS 证书验证。

启动时在私密终端输入管理员账号、密码和新的 TOTP 验证码；已用于网页登录的验证码不能重复用，必要时等验证器下一次刷新。管理员登录凭据和本系统 session 仅留在进程内。终端里的助手持续运行时，可以接收多笔订单，无需按单启动。管理员验证有效期为 24 小时，到期后重新登录。

保持助手运行，在订单中点「在专用浏览器打开 GPT」。任务必须由相同管理员、配对到同一已认证助手 session 的客户端领取；过期任务不可领取，每个任务仅领取一次。最多同时保留三个订单上下文。订单转入终态/退款、凭证失效、退出助手时会关闭临时上下文。默认临时模式下，人工处理完后应主动关闭窗口，不保存支付卡或 Google 登录资料。付款模式则按下述方式保留本机付款设置。

### 付款专用浏览器（可选，仅本机）

无需填写账号配置文件。首次运行：

```bash
.venv/bin/python scripts/fulfillment_browser.py --setup-payment-browser
```

配置命令直接启动普通 Chrome，使用独立资料目录，不开启调试连接，也不加载 Playwright。你可以像指纹浏览器的独立环境一样使用这个固定配置，但本工具不伪造指纹。

在新开的 Chrome 中，点击右上角头像手动登录自己的 Google 账号，在「设置 → 自动填充和密码 → 付款方式」配置付款资料，完成后关闭整个窗口。如选择同步，仅启用需要的付款资料，不同步客户订单的历史记录和标签页。Google 可能要求额外验证；本工具不代填 Google 密码或绕过验证，登录和自动填卡是否可用需在本机确认。

日常接单时，助手启动同一资料目录的 Chrome，通过仅监听本机的随机调试端口连接，核对账户后优先在官方定价弹窗点击升级，由官方前端自行创建内嵌支付单并打开支付页（官方请求带 sentinel 反爬令牌，手工接口无法伪造）；官方按钮不可用时回退为以 Cookie 认证、逐字段对齐官方请求的接口建单，并打开账号内支付页；仅 accessToken 的订单直接用 Bearer 建单取 hosted 支付链接；接口建单失败时窗口停在官方升级入口，由管理员手动点击升级。任何打开失败都不会关闭网页窗口：管理员可在保留的窗口中手动接手，在后台登记本单结果或退出助手后窗口自动关闭。账单国/币种默认按出口 IP 所在国推导（可用 `CHATGPT_BILLING_COUNTRY`、`CHATGPT_BILLING_CURRENCY`、`CHATGPT_CHECKOUT_PLAN` 覆盖），避免与代理出口脱节触发风控。**实测 confirm 会校验「账单地址国 = 会话国」**：付款表单里的账单地址，以及使用 Google Pay 时 Google 钱包里这张卡登记的账单地址，都必须与出口国一致，否则会返回 `Checkout is not available in your region`（卡 BIN 发行国不参与该判定）。这个阶段仍有程序控制，不能保证 Google 或支付平台不触发额外验证。

之后每天启动：

```bash
.venv/bin/python scripts/fulfillment_browser.py --server https://ai.ringguard.app --browser-mode payment
```

先关闭旧版助手及付款窗口，再运行首次配置。原有 `.payment-browser/` 可以继续使用，无需把账号写入任何配置文件。

- 同一份付款资料目录一次只允许一个配置窗口或助手进程使用。付款模式一次只领取一个订单；请先在后台登记本单结果、等待窗口关闭，再打开下一单。
- Google 登录、Chrome 付款设置保存在本机 `.payment-browser/`，目录权限为 `700`，不复用日常 Chrome profile，不上传这些资料到服务器。该目录被 Git 和 Docker 构建排除。
- 网络记录：付款模式下每单的请求/响应实时写入 `.payment-browser/logs/net-*.jsonl`（本地、权限 `600`，卡号/CVC、token 字段与 Cookie/Authorization 头在落盘前打码）；页面跳转、会话过期或 DevTools 关闭都不影响记录，付款成功后官网的 `?refresh_account=true` 整页刷新会被拦下以保留原页面。需要分析时导出标准 HAR：`.venv/bin/python scripts/fulfillment_browser.py --export-har .payment-browser/logs/net-xxx.jsonl -o order.har`。可用 `ASSISTANT_NETWORK_LOG=0` 关闭记录、`ASSISTANT_BLOCK_NAVIGATION=0` 关闭导航拦截，`ASSISTANT_NETWORK_LOG_DIR` 指定日志目录。
- 不保存付款信息：支付确认 `POST /backend-api/payments/checkout/confirm` 的 `save_payment_method_for_reuse` 会被强制改为 `false`；即使页面勾选了「将付款信息保存至 OpenAI OpCo, LLC，以便日后购买时使用」，这张卡也不会留存到账户。
- 自动续费：付款模式下，助手以本单 `checkout/confirm` 完成响应或 `refresh_account=true` 跳转作为付款完成信号，随后在**独立标签页**里优先调用官方取消接口 `POST /backend-api/subscriptions/cancel`（`chatgpt-account-id` 头 + `{"account_id": ...}`，账户 ID 来自已核对的订单身份），并用 `GET /backend-api/subscriptions` 复核 `will_renew=false`（当月权益保留到 `active_until`，下月不会从这张卡扣款）。接口不可用时回退为点击「Cancel plan → Cancel」。结果写入 `.payment-browser/logs/renewal.jsonl`（本地、权限 `600`）；没有付款成功信号时绝不动作，无法确认时保留 Billing 页面并在终端提示手动取消。可用 `ASSISTANT_AUTO_CANCEL_RENEWAL=0` 关闭该行为。
- 启动、订单结束/停止、助手退出时关闭订单标签页，清理非 Google 网站的 Cookie、已访问来源的本地存储及缓存，保留 Google 登录和 Chrome 付款资料；打开失败时窗口保留供手动接手，在后台登记本单结果后自动关闭（手动关闭标签页同样生效），关闭时执行同样的清理。每次仍需核对订单邮箱和账户 ID，建单后才打开支付页。
- 付款模式的浏览器数据会落盘。若强制终止或手动关闭整个 Chrome，清理可能无法完成，下次启动会再次清理已知订单站点及非 Google Cookie；这不保证磁盘上的历史记录或崩溃残留被彻底擦除。使用完可改回默认临时模式；如需移除付款资料，先关闭助手和 Chrome，再在本机删除 `.payment-browser/`。
- 只运行本机助手即可使用此模式，不依赖新的服务端接口。后台帮助提示随下次服务器部署更新。

管理员订单详情会单独获取 Oregon 页面使用的公开接口，只展示街道、城市、州和邮编，可复制地址。获取失败时可重试，不影响订单或浏览器助手；刷新订单保留当前页面已取得的地址。地址不写入数据库，也不转发订单或会话资料给来源网站。

Compose 为应用容器配置独立的出站网络，以访问地址来源；应用不发布主机端口，数据库仍只连接内部网络。

**浏览器打开成功不等于支付成功。** 付款只由操作员进行，系统只登记操作员确认的结果。

## 用户联系客服

用户兑换页各步骤均提供「联系客服」，弹窗显示公开联系方式并可复制。Telegram 客服 `@XyTechFinds`、频道 `https://t.me/rRingAI` 和 WhatsApp `+852 5490 3555` 使用对应 HTTPS 联系链接；个人 QQ `0000000000` 使用 QQ 联系入口，QQ群 `829073118` 尝试唤起 QQ 群名片。QQ 跳转依赖本机客户端及版本，无法打开时可复制号码在 QQ 搜索。所有入口只打开联系页面，不自动发送消息，不附带 Session、卡密或订单资料。联系方式为用户明确要求公开的信息，浏览器登录和支付资料仍被 Git/部署包排除。

## 网页语言

用户兑换页和管理员页支持简体中文、英语（`en`）、俄语（`ru`）、白俄罗斯语（`be`）、波斯语（`fa`）。页首可切换语言；优先级为 URL 的 `?lang=`、本机已选语言、浏览器支持的语言，最后回退中文。例如 `/?lang=en`、`/?lang=ru`、`/admin?lang=fa`。英语浏览器（包括 en-US、en-GB）会自动使用英语。

语言偏好仅保存在 localStorage 的 `agentrecharge-language` 中，不在此保存 Session、卡密、账号或密码。切换语言不刷新页面，保留已填写的 Session 和账户确认；操作或卡密显示弹窗打开时暂停语言切换，防止丢失仅显示一次的卡密。订单方案、邮箱、备注和命令等动态业务数据保持原样。

文案集中在 `static/i18n.js`；页面中的 `t()` 翻译纯文本，`html` 仅翻译模板的静态片段，不翻译插入的客户资料。现有 API 协议和原始错误消息不变，由前端按当前语言显示。终端浏览器助手的提示仍使用中文。波斯语使用 RTL 布局，代码、邮箱、JSON 和命令保持 LTR；数字输入兼容波斯语和阿拉伯语数字。金额始终为人民币 CNY，只改变显示格式，不换算成当地货币。

## 数据与安全

- 保留既有商品、购买申请与历史订单，新流程使用独立 `RedeemCard` / `RedemptionOrder` 表，不删除旧资金记录。
- 旧用户注册、登录、商城、订单和明文会话导出 API 已从生产路由移除。旧测试通过独立测试 URLconf 回归历史逻辑，测试路由不部署。
- 管理员密码使用 Argon2；TOTP 防重放，后台与助手登录验证有效期均为 24 小时。Session Cookie 为 HttpOnly / SameSite Strict，生产加 Secure。
- 所有 POST 校验 CSRF 和 JSON 类型。对卡密校验、Session 预览、提交、生成卡密和助手轮询分别限速，数据库共享计数。
- 卡密 160 位随机，数据库只保留 HMAC 摘要；一次核销使用事务、锁与唯一约束。日额度默认全站 ¥10,000，单卡面值上限默认 ¥5,000。
- 用户确认后只加密保存履约必要字段；`accessToken` 与会话 Cookie 均使用 Fernet 认证加密保存，accessToken 仅用于以客户身份创建官方支付单；不保存任意 JSON 附加字段。
- 凭证可用期限取所填到期时间与 6 小时中较早者；过期即禁止读取。完成或转退款即时清空；另须**至少每小时**运行 `cleanup_security` 物理清理过期密文与过期任务。
- 审计与资金状态更新同事务，不记录 Session、卡密、密码、原始邮箱或请求正文；不向管理员网页返回会话令牌。只有认证且已配对的本地助手能一次领取相应任务的会话 Cookie 与 accessToken。
- 请求体限额为 256KB，原始 Session 文本限 128KB。Django 和 `deploy/Caddyfile` 同步设置。API 禁缓存；CSP 禁内联脚本和 iframe；所有动态显示文本转义。
- 系统无法防御已完全控制管理员电脑、宿主机、数据库 owner 或加密密钥的攻击者。服务端清理不等于远程撤销官方会话，也不清理历史备份；用户可在官方账户安全设置撤销会话。

不要将真实 Session、浏览器配置、卡密或数据库提交到 Git。本地 `.local-secrets.json`、`.env`、SQLite、依赖目录均已忽略。不要将生成卡密等同于自动确认收款。

## 部署

保留项目现有 Docker Compose 与源站入口配置；部署前填写自己的 `.env`，核实当前 DNS、代理、证书和源站限制。当前仓库已有自定义入口设置，不要直接套用于其他服务器。Web 与数据库保持内网隔离，公网仅暴露 HTTPS 代理。

```bash
docker compose up --build -d
docker compose exec app python manage.py check --deploy --fail-level WARNING
```

服务器已有 Git checkout 和仓库专用只读部署密钥后，可直接运行：

```bash
bash scripts/deploy.sh
```

服务器访问默认 PyPI 源较慢时，可临时指定可信的公开镜像：`DEPLOY_PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple bash scripts/deploy.sh`。依赖仍按锁文件校验哈希，该参数仅用于镜像构建。

脚本先在 `/var/backups/agentrecharge` 创建仅当前用户可读的数据库、配置和旧版本备份，保留旧镜像，再从 `origin/main` 快进更新、构建、校验代理配置、迁移数据库并更新服务。不会覆盖 `.env`，不会删除数据库卷；存在已跟踪的服务器本地改动时拒绝继续。部署使用仓库专用只读密钥，不要使用个人全权限令牌；博客的 `GITHUB_BLOG_TOKEN` 应单独创建，仅授予目标仓库 Contents 读写权限，并只保存在服务器 `.env`（权限 600）。

管理员浏览器助手运行在本机，不在 Docker 中运行。源站与外层反向代理都要允许 256KB JSON 请求，但无需开放远程调试或 VNC 端口。

每小时通过服务器计划任务执行：

```bash
docker compose exec -T app python manage.py cleanup_security
```

每天运行 `clearsessions` 并备份数据库。密钥单独安全备份，不能随意更换 `DATA_KEY` 或 `VOUCHER_PEPPER`。

### USDT 收款测试

默认关闭。使用隔离的测试环境，把 `USDT_MODE` 设置为 `testnet`、`COMPOSE_PROFILES` 设置为 `usdt`，并按实际启用的网络配置以下变量。

| 网络或服务 | 配置 | 用途 |
| --- | --- | --- |
| TRON Shasta | `USDT_TRON_ADDRESS`、`TRONGRID_API_KEY` | 测试网公开收款地址及 TronGrid 查询密钥 |
| BSC Testnet | `USDT_BSC_ADDRESS`、`BSC_RPC_URL`、`USDT_BSC_TEST_CONTRACT` | 测试网公开收款地址、支持 `finalized` 区块的 HTTPS RPC、18 位小数的测试代币合约 |
| RingGuard 发信 | `RESEND_API_KEY`、`USDT_TEST_EMAIL` | `ringguard.app` 的仅发信密钥和允许接收测试码的邮箱，可用 Resend 的 `delivered@resend.dev` 验证服务接受邮件 |

TRON 测试付款使用 Shasta 水龙头发放的测试 USDT，合约地址为 `TG3XXyExBkPp9nzdajDZsozEu4BkaSJozs`。用付款钱包领取测试 TRX 和测试 USDT，再按新订单显示的收款地址转账。[Shasta 水龙头](https://shasta.tronex.io/join/getJoinPage)

测试网络使用测试资产，邮件只发 `TEST-` 测试码。启动 Web 和 worker 后，在后台给一个 GPT 商品设置「USDT 基础售价」，然后从该商品详情发起订单。订单金额带最多不足 0.01 USDT 的唯一小数尾差。按指定网络和金额在 30 分钟内单笔转账，提交 TxID 后可关闭浏览器。worker 确认到账及发送邮件。每小时的 `cleanup_security` 会清掉超过自动核对时间的未付款订单邮箱，保留订单金额与交易的防重记录。

准备生产收款时，每条链须使用专用于本站的不同用途隔离地址，避免其他业务转账恰好匹配订单。BSC 绑定 Binance-Peg BSC-USD 的指定合约，TRON 绑定官方 TRC-20 USDT 合约。需要先确认业务适用的收款规则，并完成真实小额验收及邮件送达检查，再开放主网收款。主网卡密发放所用的 `USDT_ISSUER` 是已有的启用管理员用户名。密钥保存在服务器 `.env`，钱包私钥或助记词无需接入。

## 验证

```bash
.venv/bin/python manage.py test tests
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py check
node --check static/app.js
node --check static/i18n.js
node tests/test_i18n.js
```

新流程包含匿名授权隔离、卡密重放/并发、Session 解析/脱敏/过期/清理、MFA、CSRF、管理员接单隔离、助手配对与单次领取、身份不匹配时停止等测试。`.github/workflows/test.yml` 保留 PostgreSQL CI 配置；本机无 PostgreSQL/Docker，生产运行还需检查服务器迁移和服务健康结果。

本次验证：36 项新流程测试与 99 项历史回归测试通过（合计 135 项）；JavaScript 语法、迁移一致性、Django 检查通过。隔离数据库中通过浏览器完成管理员 MFA 登录与生成卡密、匿名验证/解析/提交、后台接单和登记虚构支付结果。桌面 1280px、手机 390px 布局已查看，未发现横向溢出或控制台错误。未使用真实会话登录 GPT，也未发生真实支付；助手的 Cookie 恢复及身份核对通过模拟浏览器对象测试。

旧版本说明留在 [docs/legacy-workflow.md](docs/legacy-workflow.md)，仅用于历史参考，不代表当前公开流程。

可选的隔离浏览器多语言回归（需本机 Chrome 和 `requirements-browser.txt`，仅用虚构订单和模拟接口，不接触真实账号）：

```bash
.venv/bin/python tests/browser_i18n.py
```

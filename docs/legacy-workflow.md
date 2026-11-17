# AgentRecharge

只做 **GPT 与 Claude 充值**，让更多人用上更好的 AI。首页只有两张服务卡片，以及卡密兑换入口；普通用户使用顶部的「充值 / 兑换卡密 / 我的订单」导航，运营功能只向管理员显示。

采用人民币收款、卡密交付、人工履约。后端为 Django 5.2，前端为独立 HTML / CSS / JavaScript，通过同源 JSON API 通信；不需要 Node 构建。开发环境使用 SQLite，生产环境强制使用 PostgreSQL 和 HTTPS。

**当前实现人工履约，不会自动刷 U 卡，不保存卡号、CVV 或平台登录凭证。** 未指定目标平台及官方授权文档，因此没有伪造 OAuth 或自动充值接口。仅适用于支持公开账号标识充值、官方赠送或其他可人工交付的服务；需要官方授权的平台须另行接入。

## 本地运行

当前工作区已经安装依赖、执行迁移，并预置 GPT、Claude 两个**未上架、未定价**的方案草稿。直接创建你自己的管理员，再启动：

```bash
.venv/bin/python manage.py create_operator
bash scripts/dev.sh
```

打开 <http://localhost:8000>。创建管理员的命令在私密终端交互输入密码，并显示一次验证器密钥及 `otpauth://` 地址。将密钥录入支持 TOTP 的验证器，登录时展开「管理员登录」填写动态验证码。没有默认管理员密码。

全新环境先运行：

```bash
bash scripts/setup.sh
```

需要 Python 3.12+、可访问 PyPI 的网络；优先使用 uv，没有 uv 时使用 Python venv + pip。运行时无需 Node。`requirements.txt` 锁定本次验证的依赖版本及校验哈希，`requirements.in` 保存直接依赖的版本范围；安装使用 `--require-hashes`。

开发密钥在首次启动时写入 `.local-secrets.json`，权限 `0600`，并被 Git 忽略；数据库、环境配置与依赖目录同样被忽略。该文件并非 `.env`：本地设置读取进程环境变量；`.env` 由 Docker Compose 读取。不要将开发服务暴露到公网。

## 真实业务怎么走

1. 管理员登录：用户名、至少 12 位密码、6 位动态验证码。运营权限验证有效期 15 分钟，到期重新登录。
2. 运营后台 → **服务管理**：配置 GPT 或 Claude 的真实方案、账户要求和人民币售价，核实可履约后上架。未确定的价格可留空保存草稿；缺少价格时无法上架。首页仍显示两个入口，未开放的服务显示「价格待确认」并提供咨询说明。
3. 朋友在首页选择 **GPT 充值** 或 **Claude 充值** → 选择方案 → 登录 / 注册 → 提交购卡申请。通过你们原有联系渠道确认收款方式并线下付款，申请本身不会扣款。登录后会接着刚才选择的方案。
4. 运营后台 → **收款与发卡**：在真实收款渠道核对到账金额及付款人，登记唯一收款流水，生成卡密。卡密绑定购买者，30 天有效，明文只显示本次，请私密交付。
5. 朋友 → **兑换卡密**：选择 GPT / Claude，填写完整卡密、事先与商家确认的账户 ID / 邮箱及账户归属确认。**会话代充（选填）**：按页面提示从浏览器复制的登录会话 Cookie（GPT 的 `__Secure-next-auth.session-token` 或 Claude 的 `sessionKey`），勾选同意后一并提交。平台选错时不消耗卡密；切换平台保留已填内容。系统原子核销并生成充值订单。会话凭证加密存储（Argon2 体系下的对称加密，密钥由 `DATA_KEY` 派生），仅在受控浏览器中用于履约，订单完成或退款后立即擦除。
6. 运营后台 → **充值履约**：先核对订单是否已经支付，再点「开始处理」。若用户提供了登录会话，在订单详情点「下载会话文件」，在本机运行 `python3 scripts/open_session.py 会话文件.json`——脚本优先通过 AdsPower 本地 API 按 `AR-订单短号` 建 profile 打开页面，失败时回退按订单隔离的 Chrome 窗口，并在页面内校验登录态；核对右上角账号与订单账户一致后，到官方平台用 U 卡人工付款。核实成功后登记真实平台流水和**人民币实际总成本**（含汇兑、手续费）。系统计算已完成订单毛利，并在完成或退款时立即擦除该会话。
7. 不能履约时转「待退款」；实际线下退款后登记退款流水，才显示「已线下退款」。未兑换或已过期卡密可在原购卡申请中退款并作废。

**发卡响应丢失：** 先刷新申请状态，勿再次收款。如果已发卡但没有保存明文，只能重置尚未核销、未过期的卡密；旧卡密随即失效，原有效期不变。已核销卡密不得重置或从购卡申请直接退款。

**充值中响应丢失或网络中断：** 查询状态及官方平台真实扣款记录。系统记录的是人工履约状态，无法判断你是否已在站外付款，不要因为页面重试而再次实际支付。

**卡密不是现金余额：** 每张卡对应一笔固定商品申请，不能任意指定金额、提现、转让或跨账号兑换。默认单笔不超过 ¥5,000，全站每日受理不超过 ¥10,000。每日额度是保守的累计受理上限，不因退款返还，也不是发卡方的实际消费限额。

## 安全设计

- 密码用 Argon2 哈希；数据库 session、HttpOnly / SameSite=Strict Cookie，生产 Secure Cookie；无 localStorage 登录令牌。
- 会话代充凭证（用户 Cookie）使用 `DATA_KEY` 派生密钥加密存储，仅在订单履约期间存在：完成或退款即擦除，导出下载单独限速并记录审计；管理员本地使用 `scripts/open_session.py` 在隔离浏览器 profile 中注入，脚本不打印令牌明文。除此之外仍不保存卡号、CVV 或其他平台登录凭证。
- Django CSRF 校验、严格同源 API、CSP（不允许内联脚本）、点击劫持防护、无第三方前端 CDN。所有动态文本在前端转义。
- 管理员必须 TOTP，拒绝重复使用验证码；普通用户无法自行提升权限或读取他人订单。
- 管理员入口固定为 `/admin`：不进入任何用户导航、不写入 robots.txt、响应带 `X-Robots-Tag: noindex`；页面仅提供登录与运营后台。
- 登录按账号和来源 IP 限速；注册、购卡、兑换和后台写操作均限速。限速记录保存在共享数据库中，对多进程生效。
- 160 位随机卡密，数据库只保存 HMAC-SHA256 摘要；绑定购买者、一次兑换、有效期校验。公开账户标识和 TOTP 密钥使用 Fernet 认证加密。
- 数据库事务、固定锁顺序、条件更新、一对一约束和幂等请求防止重复核销；订单版本号阻止多个运营人员重复处理。
- 金额使用整数分，服务端固定价格快照；收款、平台支付、退款流水各有唯一约束，完成和退款还受数据库状态约束保护。
- 审计与业务写入同一事务；不记录卡密、密码或充值账户明文。Docker 的运行时数据库角色没有建表权限，也不能修改、删除或清空审计表。
- API 响应 `Cache-Control: no-store`；JSON 请求及反向代理请求体上限 16KB；后端不访问用户提交的 URL。
- 程序没有任何调用 U 卡或银行的能力。网站被攻击的风险仍需持续管理；实际卡片限额、交易通知及冻结能力应在发卡方单独设置。

审计表限制不能防御数据库 owner、宿主机管理员或备份被篡改；这不是外部不可篡改日志。加密密钥泄露也可能导致账户标识解密。安全边界与运行说明见 [SECURITY.md](SECURITY.md)。

参考：[Django 部署清单](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)、[Django 安全说明](https://docs.djangoproject.com/en/5.2/topics/security/)、[OWASP 交易授权](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)。

## 生产部署

包含 Dockerfile、PostgreSQL / Django / Caddy 的 Compose 配置。**本机没有 Docker 或 PostgreSQL 服务，尚未进行真实容器与 PostgreSQL 部署验证**；已提供 PostgreSQL CI。不要将本地预览当作已上线服务。

在有 Docker Compose 的服务器上：

```bash
cp .env.example .env
chmod 600 .env
# 在私密终端生成新密钥，填入服务器 .env；不要把输出发到聊天或提交到 Git。
.venv/bin/python scripts/generate_secrets.py
```

填写 `SITE_DOMAIN`、相同域名的 HTTPS `APP_ORIGIN`、全部密钥、两个数据库密码和公开客服说明。生成器使用十六进制数据库密码，适合直接放入连接 URL。不要任意使用含 `@:/#` 等未编码字符的数据库密码。

将域名 DNS 指向服务器，只向公网开放 80 / 443，SSH 限定管理员来源。确认 `172.30.20.0/24` 与服务器其他 Docker 网络不冲突。

```bash
docker compose up --build -d
docker compose exec app python manage.py check --deploy --fail-level WARNING
docker compose exec app python manage.py create_operator
docker compose exec app python manage.py seed_catalog
```

Caddy 自动申请 HTTPS 证书。应用与数据库没有宿主机映射端口，内网隔离；Caddy 覆盖真实来源 IP 与协议头。一次性 `migrate` 服务用 owner 角色迁移并限制审计权限；常驻 Web 服务只获得 runtime 数据库密码，不获得 owner 密码。初始化 SQL 只在新数据库卷运行，现有数据库迁移需先创建相应角色和权限，切勿为重建角色删除业务卷。

未来更换代理时，只有隔离且会**覆盖** `X-Real-IP` 的可信代理网段才能设置 `TRUSTED_PROXY_CIDRS`。不要相信客户端传来的 `X-Forwarded-For`。`TRUST_PROXY=1` 也只可用于协议头被可信代理覆盖且后端不可直连的环境。

每天运行并监控备份、验证恢复；每天清理过期限速和 session：

```bash
docker compose exec app python manage.py cleanup_security
docker compose exec app python manage.py clearsessions
```

备份数据库与密钥到分开、受限的位置。`DATA_KEY` 丢失会导致已有账户标识和 TOTP 无法解密；更换 `VOUCHER_PEPPER` 会让现有卡密、幂等校验摘要不可用，不可直接重生成。

## 验证

```bash
.venv/bin/python manage.py test tests
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py check
node --check static/app.js
```

测试覆盖人工履约、毛利、价格篡改、重复发卡/核销/流水、事务回滚、账户绑定、过期/重置/退款、每日额度、并发兑换、越权、CSRF、限速、MFA、密钥加密与数据库约束。`.github/workflows/test.yml` 将同一套测试接到 PostgreSQL，包括并发测试；只有 CI 实际执行成功后才可声称 PostgreSQL 验证通过。

2026-11-17 验证结果：45 项自动化测试通过，新增 GPT/Claude 范围限制、未定价草稿、跨平台卡密校验与旧订单保留验证。此前生产模式 `check --deploy --fail-level WARNING` 无告警，`pip-audit` 对锁定依赖查询后未发现已知漏洞；依赖本次未变更。该结果仅表示扫描时的公开漏洞匹配情况，不等于没有安全风险。可定期联网复查：`uv tool run --from pip-audit pip-audit --disable-pip --no-deps -r requirements.txt`。

首页已重新设计为两个 AI 服务入口，旧的通用商品、侧栏、个人统计面板和首页订单表格均不再展示。升级迁移会保留历史商品与资金记录，规范 GPT / Claude 别名，并停止其他平台的新销售；不会删除已付款订单或卡密。

简化版浏览器验证已完成：桌面 1280px 与手机 390px 布局无横向溢出；未开放的 GPT / Claude 咨询入口可用；使用隔离数据库中的虚构方案与账号走通了选择方案、登录后继续购卡、查看购卡记录、选择错误平台时保留输入、切回正确平台兑换成功、查看充值进度。控制台未出现警告或错误。测试中发现的弹窗接续问题已修复；开发静态资源禁用缓存并开启自动刷新，生产缓存策略仍按原配置使用。

另使用隔离 SQLite 数据库与本地真实 HTTP 服务验证了 CSRF、用户登录、绑定卡密核销、订单查询、管理员 MFA、开始履约、登记成本和完成状态，示例实收 ¥99 / 成本 ¥80 时报告毛利 ¥19。全程使用虚构账号与流水，没有实际收款或刷卡。

接口说明：[docs/API.md](docs/API.md)。

## 目录

```text
config/                  Django 设置、路由与 WSGI
recharge/models.py       商品、购卡申请、卡密、订单、限速与审计
recharge/services.py     事务、核销、发卡、履约与退款状态机
recharge/views.py        鉴权后的同源 JSON API
recharge/security.py     加密、摘要、TOTP、限速与输入校验
recharge/management/     初始化管理员、商品及生产数据库
templates/index.html     前端页面外壳
static/                  响应式中文页面、样式与交互
tests/                   业务与安全回归测试
deploy/                  HTTPS 代理与数据库初始化
```

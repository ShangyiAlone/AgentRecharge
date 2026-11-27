# 当前 API

所有写接口使用 POST JSON、同源 session cookie、`X-CSRFToken`。先 `GET /api/session` 获取 CSRF；后台登录会更新 token。接口错误为 `{"error":"中文提示"}`，不回显原始输入。用户不注册、不登录本系统。

## 用户端（商品首页与卡密兑换）

| 路径 | 方法与请求 |
| --- | --- |
| `/api/session` | GET：CSRF、公开客服文字、当前后台身份（如有） |
| `/api/redemption/verify` | POST：`code`，验证未使用卡密，浏览器获得 10 分钟提交许可 |
| `/api/redemption/preview` | POST：`session_json`，需要上述许可，返回邮箱/账户 ID/套餐/登录类型；不存储、不消耗卡密、不向官方发请求 |
| `/api/redemption/submit` | POST：`session_json`、`consent:true`、UUID `request_key`；核销并建单，返回脱敏结果 |
| `/api/redemption/state` | GET：本浏览器的已验证卡或订单状态，无 Session 凭证 |
| `/api/redemption/reset` | POST：清除此浏览器的卡密许可与查询入口 |

提交时可从 Session JSON 提取登录环境元数据：优先读官方自带的 `statsigContext`（`ip`、`userAgent`、`country`、`region`、`regionCode`，记录获取该 Session 时的真实环境），缺失的字段由「卖号工具」夹带的顶层 `ip`/`ua`/`country`/`region`/`area` 补齐。有效值只在管理员订单资料的 `session_regions` 中返回，供参考。历史订单或缺少这些字段的订单返回空对象。粘贴内容前后夹带的非 JSON 文本（如翻译插件输出）会被自动忽略。

JSON 需包含 `user.email`、UUID `account.id`、有效格式 `accessToken`、未来且带时区的 `expires`。可选 `sessionToken` 是网页登录 Cookie，不能用 accessToken 代替。只解析格式，不认证签名或令牌有效性。Cookie 与必要元数据在最终提交后加密保存，accessToken 不保存。

同一建单请求网络重试复用 UUID；卡密不能生成多单。所有详情查询绑定浏览器 session，不接受 URL 中指定用户订单。

## 代理后台（`/agent`）

代理通过管理员生成的一次性邀请码开通，不开放自由注册。代理接口使用同源 session cookie 与 CSRF，但只允许 `Agent.status=active` 的账号；停用后立即失去访问权限。

| 路径 | 方法与请求 |
| --- | --- |
| `/agent/join/{token}` | GET：一次性邀请码开通页面 |
| `/api/agent/join` | POST：`token`、`username`、`password`（至少 12 位）、`name`、可选 `contact`；邀请码只能使用一次 |
| `/api/agent/session` | GET：CSRF 与当前代理身份 |
| `/api/agent/login` | POST：`username`、`password`；停用账号拒绝登录 |
| `/api/agent/logout` | POST：清除会话 |
| `/api/agent/cards` | GET：只返回本代理支付卡及统计；POST：新增支付卡，卡号/CVV 加密保存 |
| `/api/agent/cards/{id}` | POST：修改本代理未使用的支付卡 |
| `/api/agent/cards/{id}/reveal` | POST：显示本代理卡号/CVV/账单地址，限速并记审计 |
| `/api/agent/cards/{id}/status` | POST：`action=disable|enable` |
| `/api/agent/redeem-cards` | GET：本代理卡密；POST：`request_key`、`plan`、`face_cents`、`valid_days`，明文只返回一次 |
| `/api/agent/redeem-cards/{id}/revoke` | POST：只能作废本代理未使用卡密 |
| `/api/agent/orders` | GET：只返回本代理卡密产生的订单，客户邮箱已打码，不返回主站成本或支付流水 |

管理员接口：`GET /api/ops/agents`（代理列表与统计）、`GET|POST /api/ops/agents/invites`（邀请码）、`POST /api/ops/agents/{id}/status`（`suspend|activate`）。页面入口为 `/admin/agents`。

## 博客管理

文章保存、发布、撤回和图片上传都会通过 GitHub Contents API 提交到配置的仓库；未配置 `GITHUB_BLOG_REPO`/`GITHUB_BLOG_TOKEN` 时降级为只写数据库。公开图片通过 `/blog/asset/blog/<slug>/<file>` 读取，可在只读的生产容器中从 GitHub 回源并缓存。管理页的「从 GitHub 同步」调用 `POST /admin/blog/sync`。

## 管理员（独立 `/admin`）

管理员网页和本地助手登录后的验证有效期均为 24 小时。

| 路径 | 方法与请求 |
| --- | --- |
| `/api/admin/login` | POST：`username`、`password`、`totp`；只允许管理员 |
| `/api/admin/logout` | POST |
| `/api/ops/dashboard` | GET：分页订单、分页卡密、统计与本账号助手在线状态；query `page`、`cards_page`、`status` |
| `/api/ops/cards/generate` | GET：可发卡的已上架 GPT 商品。POST：UUID `product_id`、确认的人民币价格 `sale_cents`（整数分）、`valid_days`（1–365）、UUID `request_key`。名称及面值由服务端按商品获取，明文卡密仅此响应可见 |
| `/api/ops/cards/{id}/revoke` | POST：仅作废未兑换卡密 |
| `/api/ops/orders/{id}` | GET：完整账户邮箱及处理信息，不返回令牌 |
| `/api/ops/orders/{id}/address` | GET：获取 Oregon 地址，仅返回街道、城市、州及邮编；来源暂不可用时返回 502，可重试 |
| `/api/ops/orders/{id}/geoip` | GET：查询订单 `session_regions.ip` 的归属地（国家/地区/城市/ISP，仅发送该 IP）；无 IP 返回 `geo:null`，来源暂不可用时返回 502，可重试 |
| `/api/ops/orders/{id}/transition` | POST：`action`、整数 `version`、`confirmed:true` 与相应流水/金额/原因 |
| `/api/ops/orders/batch-close` | POST：`orders:[{id,version},…]`、`confirmed:true`，最多 200 单。返回 `closed`、`failed` 及逐单 `results` |
| `/api/ops/orders/{id}/launch` | POST：`version`、UUID `request_key`；需有会话 Cookie、有效资料和同账号在线助手 |

订单从 `queued` 接手后进入 `processing`。未完成的订单可关闭为 `closed`，也可以进入 `refund_pending` 并在确认退款后转为 `refunded`。`complete` 需正整数分 `cost_cents` 和真实唯一支付 `reference`。`set_cost` 用于修正已完成订单的成本，缺少有效支付流水时需一并补录。`refund` 需用户可见 `note`，`confirm_refund` 需真实唯一退款 `reference`。每次变更检查并更新版本，已接手订单仅所属管理员能继续变更。批量关闭逐单校验版本和状态，保留记录并清理会话。

## 本地浏览器助手

每个接口都要求 session 登录 + 新鲜 MFA + CSRF，不使用长期 API key。本机助手支持默认临时模式与可选 `--browser-mode payment`；付款模式一次领取一单，使用现有接口，Google 账号和付款资料不经这些接口传输。

- `POST /api/ops/browser/register`：建立绑定到当前 session 的 `agent_id`。
- `POST /api/ops/browser/heartbeat`：携带 `agent_id` 保持在线。
- `POST /api/ops/browser/claim`：携带 `agent_id`，同账号、同 session 才能一次领取待打开任务。仅此响应下发固定目标所需的单次会话 Cookie，不给网页导出文件。
- `POST /api/ops/browser/report`：`agent_id`、`launch_id`、`status`（opened / failed / closed），报告窗口处理，不代表支付。

网页发起任务有效期 60 秒，领取后校验/打开有效期 180 秒。过期、转退款、已完成或凭证过期时禁止继续下发。助手按实际官方返回的邮箱与账户 ID 双重核对，再打开固定账单地址，不执行用户提供的任何 URL。

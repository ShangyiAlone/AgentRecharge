# 同源 JSON API

所有接口相对站点根路径，返回 JSON。写请求必须为 `POST`、`Content-Type: application/json`，携带 session cookie 与 `X-CSRFToken`。先请求 `GET /api/session` 获取 CSRF token；登录、注册和退出后使用响应返回的新 token。不要将 token、卡密或账号写进 URL。

错误格式：`{"error":"可展示的中文提示"}`。主要状态码：400 输入或业务校验失败；401 未登录/后台验证过期；403 越权/CSRF；409 重复记录或版本冲突；413 请求过大；415 类型错误；429 限速；503 数据库繁忙。未知程序错误返回通用服务器错误，不把内部异常暴露给前端。

## 用户

| 接口 | 用途 |
| --- | --- |
| `GET /api/session` | 当前账号、角色、CSRF、客服说明 |
| `POST /api/register` | `username`、`password`；用户名转小写，密码至少 12 位 |
| `POST /api/login` | `username`、`password`；管理员额外提供 `totp` |
| `POST /api/logout` | 退出，清理 session |
| `GET /api/catalog` | 仅 GPT / Claude 的已上架方案，售价单位为整数分 |
| `GET /api/purchases?page=1` | 当前用户购卡申请，分页 |
| `POST /api/purchases` | `product_id`、UUID `request_key`，价格以服务器为准 |
| `POST /api/redeem` | `code`、公开 `account`、`platform`（GPT / Claude）、`acknowledged: true`、UUID `request_key` |
| `GET /api/orders?page=1` | 当前用户充值订单与统计，分页 |

每次新的购卡或兑换生成新的 UUID `request_key`；相同业务的网络重试复用同一 UUID 与完全相同的业务内容。相同 key 配不同用户、商品、卡密或账户会拒绝。所有单笔数据通过当前用户过滤，无法从 URL 访问他人订单。

兑换的 `account` 仅支持 3–128 位英文、数字、`@._+-`，不支持链接或控制字符。格式校验不等于账户真实性校验，运营人员仍需核实目标平台与账户。

分页返回 `items`、`page`、`pages`、`total`，每页 15 条。订单额外返回 `stats`。

## 运营（需要 staff + 最近 15 分钟内完成 MFA）

| 接口 | 请求内容 / 用途 |
| --- | --- |
| `GET /api/ops/dashboard` | 汇总、商品、分页申请、分页订单、最近 20 条审计 |
| `POST /api/ops/products` | 新建 / 更新商品；更新携带 UUID `id` |
| `POST /api/ops/purchases/{id}/issue` | `payment_reference`、整数 `received_cents`、`confirmed: true` |
| `POST /api/ops/purchases/{id}/reissue` | `confirmed: true`，重置未核销卡密 |
| `POST /api/ops/purchases/{id}/close` | 关闭未付申请；已发卡退款还需 `reference`、`confirmed: true` |
| `POST /api/ops/orders/{id}/transition` | `action`、整数 `version`、`confirmed: true`，以及对应的成本/流水/原因 |

后台列表 query 参数：`orders_page`、`purchases_page`、`order_status`、`purchase_status`。

商品字段：`name`、`platform`、`description`、`target_label`、`target_help`、`sale_cents`、布尔 `active`。平台仅支持 GPT / Claude；ChatGPT、OpenAI、Anthropic 等别名在写入时规范为 GPT / Claude。下架草稿允许 `sale_cents: null`，上架必须设置有效整数售价，不接受浮点、负值、零售价或布尔值。

兑换请求中的平台必须与卡密所属的原购卡申请一致；不一致时不会核销。为兼容已有客户端，未提供 `platform` 的旧请求仍以卡密绑定的服务为准。历史商品或已付款记录不会被删除，其他平台的新商品不会出现在目录中，也无法提交新的购卡申请。

### 充值状态机

```text
queued → processing → succeeded
   │          │
   └──────────┴──→ refund_pending → refunded
```

- `start`：仅 `queued` → `processing`。
- `complete`：仅 `processing` → `succeeded`，提供正整数 `cost_cents` 和平台唯一流水 `reference`。
- `refund`：仅 `queued` / `processing` → `refund_pending`，提供用户可见的 `note`。
- `confirm_refund`：仅 `refund_pending` → `refunded`，提供真实唯一退款流水 `reference`。
- 每次变更携带上次查询到的 `version`，成功后版本加 1。版本过期返回 409，必须刷新检查，不能盲目重试实际支付。
- 成功充值不允许再次开始、再次完成或通过此状态机退款；需要付款后的争议处理时应先核实平台真实账单，另行扩展售后流程。

`issue` 和 `reissue` 成功响应包含一次性的完整 `code`。API 不提供找回完整卡密的接口。响应未知时先查申请状态，避免重复收款。

`GET /healthz` 只报告进程存活，不包含用户、数据库连接或配置，不是数据库就绪检查。

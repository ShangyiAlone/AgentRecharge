import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q


class BlogPost(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=80, unique=True, blank=True, default='')
    title = models.CharField(max_length=160)
    summary = models.CharField(max_length=300, blank=True)
    body = models.TextField(max_length=30000, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['-published_at', '-id'], name='blog_publication_idx')]

    def save(self, *args, **kwargs):
        # slug 必须唯一；未显式填写时生成一个，避免空字符串撞唯一约束。
        if not self.slug:
            self.slug = f'post-{uuid.uuid4().hex[:10]}'
        super().save(*args, **kwargs)


class Agent(models.Model):
    """下游经销商。代理拥有独立账号、独立支付卡池和独立卡密，不接触主站资源。"""
    class Status(models.TextChoices):
        ACTIVE = 'active', '正常'
        SUSPENDED = 'suspended', '已停用'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name='agent_profile')
    name = models.CharField(max_length=60)
    contact = models.CharField(max_length=120, blank=True, default='')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    note = models.CharField(max_length=240, blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='created_agents')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['status', '-created_at'])]


class AgentInvite(models.Model):
    """一次性代理邀请码。明文只在创建时显示一次，库里只存摘要。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token_digest = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=60, blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name='agent_invites')
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    used_by = models.OneToOneField(Agent, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='invite')

    class Meta:
        indexes = [models.Index(fields=['expires_at', 'used_at'])]


class Product(models.Model):
    PHYSICAL_PLATFORMS = ('eSIM 空白卡', 'eSIM 读卡器')
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80)
    platform = models.CharField(max_length=40)
    description = models.CharField(max_length=240)
    details = models.TextField(max_length=4000, blank=True, default='')
    target_label = models.CharField(max_length=40, default='平台公开账号 ID')
    target_help = models.CharField(max_length=200, default='仅填写可用于官方赠送或代充的公开账号标识。不要填写密码、Cookie 或 Token。')
    sale_cents = models.PositiveIntegerField(null=True, blank=True)
    usdt_cents = models.PositiveIntegerField(null=True, blank=True)
    stock = models.PositiveIntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_physical(self):
        return self.platform in self.PHYSICAL_PLATFORMS

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(Q(sale_cents__isnull=False, sale_cents__gt=0) | Q(sale_cents__isnull=True, active=False)
                       | Q(platform__in=['eSIM 空白卡', 'eSIM 读卡器'], sale_cents__isnull=True, usdt_cents__gt=0)),
            name='valid_product_price_for_availability')]


class Purchase(models.Model):
    class State(models.TextChoices):
        UNPAID = 'unpaid', '待确认收款'
        ISSUED = 'issued', '已发卡'
        CLOSED = 'closed', '已关闭'
        REFUNDED = 'refunded', '已线下退款'
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    product_name = models.CharField(max_length=80)
    platform = models.CharField(max_length=40)
    sale_cents = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=State.choices, default=State.UNPAID)
    request_key = models.UUIDField(unique=True)
    payment_reference = models.CharField(max_length=120, blank=True, unique=True, null=True)
    refund_reference = models.CharField(max_length=120, blank=True, unique=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['buyer', '-created_at']), models.Index(fields=['status', '-created_at'])]
        constraints = [
            models.CheckConstraint(condition=Q(sale_cents__gt=0), name='positive_purchase_price'),
            models.CheckConstraint(condition=Q(status__in=['unpaid', 'issued', 'closed', 'refunded']), name='valid_purchase_state'),
            models.CheckConstraint(condition=~Q(status__in=['issued', 'refunded']) | Q(payment_reference__isnull=False), name='paid_purchase_has_receipt'),
            models.CheckConstraint(condition=~Q(status='refunded') | Q(refund_reference__isnull=False), name='refunded_purchase_has_receipt'),
        ]


class Voucher(models.Model):
    class State(models.TextChoices):
        ACTIVE = 'active', '可使用'
        REDEEMED = 'redeemed', '已使用'
        REVOKED = 'revoked', '已作废'
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purchase = models.OneToOneField(Purchase, on_delete=models.PROTECT)
    digest = models.CharField(max_length=64, unique=True)
    hint = models.CharField(max_length=8)
    status = models.CharField(max_length=12, choices=State.choices, default=State.ACTIVE)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status__in=['active', 'redeemed', 'revoked']), name='valid_voucher_state')]


class Order(models.Model):
    class State(models.TextChoices):
        QUEUED = 'queued', '待处理'
        PROCESSING = 'processing', '充值中'
        SUCCEEDED = 'succeeded', '已完成'
        REFUND_PENDING = 'refund_pending', '待退款'
        REFUNDED = 'refunded', '已线下退款'
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    voucher = models.OneToOneField(Voucher, on_delete=models.PROTECT)
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    account_encrypted = models.TextField()
    account_digest = models.CharField(max_length=64)
    session_encrypted = models.TextField(blank=True)
    session_exported_at = models.DateTimeField(null=True, blank=True)
    request_key = models.UUIDField(unique=True)
    status = models.CharField(max_length=20, choices=State.choices, default=State.QUEUED)
    cost_cents = models.PositiveIntegerField(null=True)
    fulfillment_reference = models.CharField(max_length=120, blank=True, unique=True, null=True)
    refund_reference = models.CharField(max_length=120, blank=True, unique=True, null=True)
    note = models.CharField(max_length=240, blank=True)
    version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['buyer', '-created_at']), models.Index(fields=['status', '-created_at'])]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=['queued', 'processing', 'succeeded', 'refund_pending', 'refunded']), name='valid_order_state'),
            models.CheckConstraint(condition=~Q(status='succeeded') | Q(cost_cents__isnull=False, cost_cents__gt=0, fulfillment_reference__isnull=False), name='successful_order_has_cost_and_receipt'),
            models.CheckConstraint(condition=~Q(status='refunded') | Q(refund_reference__isnull=False), name='refunded_order_has_receipt'),
        ]


class OperatorSecurity(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE)
    totp_encrypted = models.TextField()
    last_counter = models.BigIntegerField(default=-1)


class AuditEvent(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    object_id = models.CharField(max_length=64)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class RateBucket(models.Model):
    key = models.CharField(primary_key=True, max_length=64)
    count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)


class DailyExposure(models.Model):
    day = models.DateField(unique=True)
    redeemed_cents = models.PositiveBigIntegerField(default=0)


class RedeemCard(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    agent = models.ForeignKey('Agent', null=True, blank=True, on_delete=models.PROTECT,
                              related_name='redeem_cards')
    issue_key = models.UUIDField(unique=True)
    code_digest = models.CharField(max_length=64, unique=True)
    hint = models.CharField(max_length=6)
    plan = models.CharField(max_length=80)
    face_cents = models.PositiveIntegerField()
    status = models.CharField(max_length=12, default='active', choices=[('active', '未使用'), ('redeemed', '已兑换'), ('revoked', '已作废')])
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['status', '-created_at']), models.Index(fields=['agent', 'status'])]
        constraints = [models.CheckConstraint(condition=Q(face_cents__gt=0), name='redeem_card_positive_value'),
                       models.CheckConstraint(condition=Q(status__in=['active', 'redeemed', 'revoked']), name='redeem_card_valid_state')]


class RedemptionOrder(models.Model):
    STATUS_CHOICES = [*Order.State.choices, ('closed', '已关闭')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    card = models.OneToOneField(RedeemCard, on_delete=models.PROTECT)
    agent = models.ForeignKey('Agent', null=True, blank=True, on_delete=models.PROTECT,
                              related_name='orders')
    request_key = models.UUIDField(unique=True)
    email_encrypted = models.TextField()
    identity_digest = models.CharField(max_length=64)
    session_encrypted = models.TextField(blank=True)
    credential_expires_at = models.DateTimeField()
    login_mode = models.CharField(max_length=16, choices=[('cookie', '可尝试恢复'), ('access_token', '仅账户资料')])
    plan_type = models.CharField(max_length=40, blank=True)
    billing_region = models.CharField(max_length=80, blank=True, default='')
    session_regions = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, default='queued', choices=STATUS_CHOICES)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=0)
    browser_status = models.CharField(max_length=20, blank=True)
    browser_verified_at = models.DateTimeField(null=True, blank=True)
    proxy = models.ForeignKey('ProxyEndpoint', null=True, blank=True, on_delete=models.PROTECT,
                              related_name='orders')
    proxy_assigned_at = models.DateTimeField(null=True, blank=True)
    cost_cents = models.PositiveIntegerField(null=True, blank=True)
    payment_reference = models.CharField(max_length=120, null=True, blank=True, unique=True)
    refund_reference = models.CharField(max_length=120, null=True, blank=True, unique=True)
    note = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['status', '-created_at']), models.Index(fields=['agent', 'status'])]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=[*Order.State.values, 'closed']), name='redemption_valid_state'),
            models.CheckConstraint(condition=~Q(status='succeeded') | Q(cost_cents__isnull=False), name='redemption_paid_has_cost'),
        ]


class BrowserAgent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    # NULL for pre-pairing legacy rows: they can never authenticate again.
    token_hash = models.CharField(max_length=64, unique=True, null=True)
    last_seen_at = models.DateTimeField(auto_now=True)


class BrowserPairing(models.Model):
    """Pending assistant pairing: the local device shows the code, an operator
    approves it in the admin UI, and the token is delivered to the device once."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=6)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE)
    token_encrypted = models.CharField(max_length=512, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    approved_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)


class BlockedIP(models.Model):
    address = models.GenericIPAddressField(unique=True, unpack_ipv4=True)
    reason = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)


class USDTCheckout(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    product_name = models.CharField(max_length=80)
    fulfillment = models.CharField(max_length=12, default='digital', choices=[('digital', '卡密'), ('physical', '实物')])
    shipping_encrypted = models.TextField(blank=True)
    stock_reserved = models.BooleanField(default=False)
    carrier = models.CharField(max_length=60, blank=True)
    tracking_number = models.CharField(max_length=100, blank=True)
    shipped_at = models.DateTimeField(null=True, blank=True)
    face_cents = models.PositiveIntegerField()
    network = models.CharField(max_length=20)
    address = models.CharField(max_length=44)
    contract = models.CharField(max_length=44)
    micro_amount = models.PositiveBigIntegerField()
    email_encrypted = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    txid = models.CharField(max_length=64, null=True, blank=True)
    candidate_txid = models.CharField(max_length=64, blank=True)
    check_at = models.DateTimeField(null=True, db_index=True)
    payment_mismatch = models.BooleanField(default=False)
    card = models.OneToOneField(RedeemCard, null=True, on_delete=models.PROTECT)
    code_encrypted = models.TextField(blank=True)
    confirmed_at = models.DateTimeField(null=True)
    mail_template_version = models.PositiveSmallIntegerField(default=0)
    mail_started_at = models.DateTimeField(null=True)
    mail_retry_at = models.DateTimeField(null=True, db_index=True)
    mail_id = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['network', 'address', 'contract', 'micro_amount'], name='usdt_unique_quote'),
            models.UniqueConstraint(fields=['network', 'txid'], name='usdt_unique_transaction'),
        ]


class PaymentCard(models.Model):
    """一次性支付卡。卡号/CVV 加密保存，标记使用后立即擦除，只保留尾号与使用记录。

    一张卡只能绑定一个订单，因为发卡行会把已用卡保留在客户账单中；补录使用时间
    是为了日后对账，确认哪张卡在什么时间出现在哪个账户的账单里。
    """
    class State(models.TextChoices):
        AVAILABLE = 'available', '可用'
        RESERVED = 'reserved', '已预留'
        USED = 'used', '已使用'
        DISABLED = 'disabled', '已停用'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    agent = models.ForeignKey('Agent', null=True, blank=True, on_delete=models.PROTECT,
                              related_name='payment_cards')
    label = models.CharField(max_length=60)
    brand = models.CharField(max_length=16, default='other')
    number_encrypted = models.TextField(blank=True, default='')
    last4 = models.CharField(max_length=4)
    fingerprint = models.CharField(max_length=64, unique=True)
    exp_month = models.PositiveSmallIntegerField()
    exp_year = models.PositiveSmallIntegerField()
    cvv_encrypted = models.TextField(blank=True, default='')
    holder_encrypted = models.TextField(blank=True, default='')
    billing_country = models.CharField(max_length=2, default='')
    billing_encrypted = models.TextField(blank=True, default='')
    currency = models.CharField(max_length=3, default='PHP')
    balance_cents = models.PositiveBigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=State.choices, default=State.AVAILABLE)
    order = models.OneToOneField(RedemptionOrder, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='payment_card')
    reserved_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    used_account_masked = models.CharField(max_length=120, blank=True, default='')
    charged_cents = models.PositiveIntegerField(null=True, blank=True)
    charge_reference = models.CharField(max_length=120, blank=True, default='')
    secrets_wiped_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=240, blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['status', '-created_at']),
                   models.Index(fields=['agent', 'status']),
                   models.Index(fields=['billing_country', 'status'])]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=['available', 'reserved', 'used', 'disabled']),
                                   name='payment_card_valid_state'),
            models.CheckConstraint(
                condition=(Q(status='available', order__isnull=True, used_at__isnull=True)
                           | Q(status='reserved', order__isnull=False, used_at__isnull=True)
                           | Q(status='used', order__isnull=False, used_at__isnull=False)
                           | Q(status='disabled', order__isnull=True, used_at__isnull=True)),
                name='payment_card_state_consistent'),
            models.CheckConstraint(condition=Q(exp_month__gte=1, exp_month__lte=12), name='payment_card_valid_month'),
        ]

    @property
    def has_number(self):
        return bool(self.number_encrypted)

    @property
    def has_cvv(self):
        return bool(self.cvv_encrypted)


class ProxyEndpoint(models.Model):
    """按国家/城市维护的出口代理。订单会租用一条代理，同一时间只给一单使用。"""
    PROTOCOLS = [('http', 'HTTP'), ('https', 'HTTPS'), ('socks5', 'SOCKS5')]
    STATES = [('active', '可用'), ('paused', '已暂停')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(max_length=60)
    protocol = models.CharField(max_length=8, choices=PROTOCOLS, default='http')
    host = models.CharField(max_length=120)
    port = models.PositiveIntegerField()
    username_encrypted = models.TextField(blank=True, default='')
    password_encrypted = models.TextField(blank=True, default='')
    country = models.CharField(max_length=2, blank=True, default='')
    city = models.CharField(max_length=60, blank=True, default='')
    provider = models.CharField(max_length=60, blank=True, default='')
    status = models.CharField(max_length=8, choices=STATES, default='active')
    max_concurrency = models.PositiveSmallIntegerField(default=1)
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_check_ok = models.BooleanField(null=True, blank=True)
    last_check_message = models.CharField(max_length=120, blank=True, default='')
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    note = models.CharField(max_length=240, blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['status', 'country'])]
        constraints = [
            models.CheckConstraint(condition=Q(port__gte=1, port__lte=65535), name='proxy_valid_port'),
            models.CheckConstraint(condition=Q(max_concurrency__gte=1, max_concurrency__lte=10),
                                   name='proxy_valid_concurrency'),
            models.CheckConstraint(condition=Q(status__in=['active', 'paused']), name='proxy_valid_state'),
        ]


class ProxyLease(models.Model):
    """一条代理的租用记录：订单开始履约时占用，结束或失败时释放。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    proxy = models.ForeignKey(ProxyEndpoint, on_delete=models.PROTECT, related_name='leases')
    order = models.ForeignKey(RedemptionOrder, on_delete=models.PROTECT, related_name='proxy_leases')
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    assigned_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=12, blank=True, default='active')
    error = models.CharField(max_length=240, blank=True, default='')

    class Meta:
        indexes = [models.Index(fields=['proxy', 'released_at']), models.Index(fields=['order', 'released_at'])]


class BrowserLaunch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(RedemptionOrder, on_delete=models.PROTECT)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    agent = models.ForeignKey(BrowserAgent, null=True, on_delete=models.SET_NULL)
    request_key = models.UUIDField(unique=True)
    status = models.CharField(max_length=12, default='pending')
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

class BlogImage(models.Model):
    """博客配图存放在数据库，避免生产容器只读文件系统导致上传丢失。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey(BlogPost, null=True, blank=True, on_delete=models.CASCADE, related_name='images')
    filename = models.CharField(max_length=120)
    content_type = models.CharField(max_length=40)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64, db_index=True)
    data = models.BinaryField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['post', '-created_at'])]

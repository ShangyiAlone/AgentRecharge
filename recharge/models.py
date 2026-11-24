import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q


class BlogPost(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=160)
    summary = models.CharField(max_length=300, blank=True)
    body = models.TextField(max_length=30000, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['-published_at', '-id'], name='blog_publication_idx')]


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
    issue_key = models.UUIDField(unique=True)
    code_digest = models.CharField(max_length=64, unique=True)
    hint = models.CharField(max_length=6)
    plan = models.CharField(max_length=80)
    face_cents = models.PositiveIntegerField()
    status = models.CharField(max_length=12, default='active', choices=[('active', '未使用'), ('redeemed', '已兑换'), ('revoked', '已作废')])
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['status', '-created_at'])]
        constraints = [models.CheckConstraint(condition=Q(face_cents__gt=0), name='redeem_card_positive_value'),
                       models.CheckConstraint(condition=Q(status__in=['active', 'redeemed', 'revoked']), name='redeem_card_valid_state')]


class RedemptionOrder(models.Model):
    STATUS_CHOICES = [*Order.State.choices, ('closed', '已关闭')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    card = models.OneToOneField(RedeemCard, on_delete=models.PROTECT)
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
    cost_cents = models.PositiveIntegerField(null=True, blank=True)
    payment_reference = models.CharField(max_length=120, null=True, blank=True, unique=True)
    refund_reference = models.CharField(max_length=120, null=True, blank=True, unique=True)
    note = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['status', '-created_at'])]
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


class BrowserLaunch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(RedemptionOrder, on_delete=models.PROTECT)
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    agent = models.ForeignKey(BrowserAgent, null=True, on_delete=models.SET_NULL)
    request_key = models.UUIDField(unique=True)
    status = models.CharField(max_length=12, default='pending')
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

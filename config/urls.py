from django.urls import path
from recharge import guest_views as views
from recharge.views import health, ops_products
from recharge import catalog_views as catalog
from recharge import ip_blocks, usdt_views

urlpatterns = [
    path('', catalog.catalog, name='home'),
    path('redeem', views.index, name='redeem'),
    path('products', catalog.catalog, name='catalog'),
    path('products/services/<slug:platform>', catalog.service_detail, name='service-detail'),
    path('products/<uuid:pk>', catalog.detail, name='product-detail'),
    path('products/<uuid:pk>/usdt', usdt_views.checkout, name='usdt-checkout'),
    path('api/usdt/products/<uuid:pk>', usdt_views.create),
    path('api/usdt/orders/<uuid:pk>', usdt_views.order_status),
    path('admin/ip-blocks', ip_blocks.manage),
    path('api/ops/ip-blocks', ip_blocks.entries),
    path('admin/products', catalog.manage, name='products-admin'),
    path('api/ops/products', ops_products),
    path('admin', views.admin), path('admin/', views.admin), path('healthz', health),
    path('api/session', views.session),
    path('api/admin/login', views.admin_login), path('api/admin/logout', views.admin_logout),
    path('api/redemption/state', views.state), path('api/redemption/verify', views.verify),
    path('api/redemption/preview', views.preview), path('api/redemption/submit', views.submit),
    path('api/redemption/reset', views.reset),
    path('api/ops/dashboard', views.dashboard), path('api/ops/cards/generate', views.generate),
    path('api/ops/cards/<uuid:pk>/revoke', views.revoke),
    path('api/ops/orders/<uuid:pk>', views.detail),
    path('api/ops/orders/<uuid:pk>/address', views.order_address),
    path('api/ops/orders/<uuid:pk>/geoip', views.order_geoip),
    path('api/ops/orders/<uuid:pk>/transition', views.transition),
    path('api/ops/orders/batch-close', views.batch_close),
    path('api/ops/orders/<uuid:pk>/launch', views.launch),
    path('api/ops/browser/register', views.agent_register),
    path('api/ops/browser/heartbeat', views.agent_heartbeat),
    path('api/ops/browser/claim', views.agent_claim), path('api/ops/browser/report', views.agent_report),
    path('api/ops/browser/pair/start', views.pair_start), path('api/ops/browser/pair/wait', views.pair_wait),
    path('api/ops/browser/pair/list', views.pair_list), path('api/ops/browser/pair/approve', views.pair_approve),
]

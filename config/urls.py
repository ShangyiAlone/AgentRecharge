from django.urls import path
from recharge import guest_views as views
from recharge.views import health

urlpatterns = [
    path('', views.index), path('admin', views.admin), path('admin/', views.admin), path('healthz', health),
    path('api/session', views.session),
    path('api/admin/login', views.admin_login), path('api/admin/logout', views.admin_logout),
    path('api/redemption/state', views.state), path('api/redemption/verify', views.verify),
    path('api/redemption/preview', views.preview), path('api/redemption/submit', views.submit),
    path('api/redemption/reset', views.reset),
    path('api/ops/dashboard', views.dashboard), path('api/ops/cards/generate', views.generate),
    path('api/ops/cards/<uuid:pk>/revoke', views.revoke),
    path('api/ops/orders/<uuid:pk>', views.detail),
    path('api/ops/orders/<uuid:pk>/address', views.order_address),
    path('api/ops/orders/<uuid:pk>/transition', views.transition),
    path('api/ops/orders/<uuid:pk>/launch', views.launch),
    path('api/ops/browser/register', views.agent_register),
    path('api/ops/browser/heartbeat', views.agent_heartbeat),
    path('api/ops/browser/claim', views.agent_claim), path('api/ops/browser/report', views.agent_report),
]

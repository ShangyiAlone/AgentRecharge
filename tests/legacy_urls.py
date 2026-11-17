from django.urls import path
from recharge import views

urlpatterns = [
    path('', views.index),
    path('healthz', views.health),
    path('admin', views.admin_page),
    path('api/session', views.session),
    path('api/register', views.register),
    path('api/login', views.sign_in),
    path('api/logout', views.sign_out),
    path('api/catalog', views.catalog),
    path('api/purchases', views.purchases),
    path('api/orders', views.orders),
    path('api/redeem', views.redeem),
    path('api/ops/dashboard', views.ops_dashboard),
    path('api/ops/products', views.ops_products),
    path('api/ops/purchases/<uuid:pk>/issue', views.ops_issue),
    path('api/ops/purchases/<uuid:pk>/close', views.ops_close),
    path('api/ops/purchases/<uuid:pk>/reissue', views.ops_reissue),
    path('api/ops/orders/<uuid:pk>/transition', views.ops_transition),
    path('api/ops/orders/<uuid:pk>/session', views.ops_order_session),
]

from django.urls import path
from . import views

urlpatterns = [
    path('tariffs/', views.tariffs_view, name='tariffs'),
    path('deposit/', views.deposit_view, name='deposit'),
    path('toggle-autopay/', views.toggle_autopay_view, name='toggle_autopay'),
    path('promo/activate/', views.activate_promo_view, name='billing_activate_promo'),
    # bePaid (РБ — временно закомментировано)
    # path('bepaid/checkout/', views.bepaid_checkout_view, name='bepaid_checkout'),
    # path('bepaid/webhook/', views.bepaid_webhook_view, name='bepaid_webhook'),
    # path('bepaid/mock-pay/<str:order_id>/', views.bepaid_mock_pay_view, name='bepaid_mock_pay'),
    # Cent.app (временно закомментировано до прохождения модерации)
    # path('cent/create/', views.cent_create_payment_view, name='cent_create'),
    # path('cent/success/', views.cent_success_view, name='cent_success'),
    # path('cent/fail/', views.cent_fail_view, name='cent_fail'),
    # path('cent/webhook/', views.cent_webhook_view, name='cent_webhook'),
    # path('cent/refund/', views.cent_refund_view, name='cent_refund'),
    # path('cent/chargeback/', views.cent_chargeback_view, name='cent_chargeback'),
    path('legal/', views.legal_view, name='legal'),
    path('requisites/', views.legal_view, name='requisites'),
    path('terms/', views.legal_view, name='terms'),
]

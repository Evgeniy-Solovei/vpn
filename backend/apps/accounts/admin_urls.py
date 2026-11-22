from django.urls import path
from . import admin_views

urlpatterns = [
    path('', admin_views.admin_dashboard_view, name='admin_dashboard'),
    path('users/<int:user_id>/add-days/', admin_views.admin_add_days_view, name='admin_add_days'),
    path('users/<int:user_id>/set-balance/', admin_views.admin_set_balance_view, name='admin_set_balance'),
    path('users/<int:user_id>/reissue-key/', admin_views.admin_reissue_key_view, name='admin_reissue_key'),
    path('users/<int:user_id>/toggle-active/', admin_views.admin_toggle_user_active_view, name='admin_toggle_user_active'),
    path('users/<int:user_id>/reset-devices/', admin_views.admin_reset_devices_view, name='admin_reset_devices'),
    path('users/<int:user_id>/details/', admin_views.admin_user_details_view, name='admin_user_details'),
    path('sync-all-keys/', admin_views.admin_sync_all_keys_view, name='admin_sync_all_keys'),
    path('ping-servers/', admin_views.admin_ping_servers_view, name='admin_ping_servers'),
]

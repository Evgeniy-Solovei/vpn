import os
import json
import uuid
import datetime
import logging
from decimal import Decimal
from urllib.parse import quote

from django.conf import settings
from django.http import JsonResponse, HttpResponseRedirect
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from apps.accounts.models import CustomUser, ErrorIncident
from apps.vpn.models import VPNKey, VPNServer, VPNDevice, UserConnectionLog
from apps.billing.models import Transaction

logger = logging.getLogger('accounts')


def superuser_required(view_func):
    """Decorator ensuring only active superusers or staff can access the admin control panel."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            next_url = quote(request.get_full_path())
            return HttpResponseRedirect(f"/auth/login/?next={next_url}")
        if not (request.user.is_superuser or request.user.is_staff):
            return HttpResponseRedirect("/dashboard/")
        return view_func(request, *args, **kwargs)
    return wrapper


def get_user_domain_history(user=None, max_entries=60, limit=None):
    """
    Parses recent destination domains and targets from Xray access log
    for a specific user or globally across all users.
    """
    if limit is not None:
        max_entries = limit
    log_file = '/var/log/x-ui/xray-access.log'
    if not os.path.exists(log_file):
        return []

    results = []
    user_email_tag = f"email: {user.username}_{user.id}" if user else None

    try:
        with open(log_file, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()[-3000:]

        for line in reversed(lines):
            if user_email_tag and user_email_tag not in line:
                continue
            if " accepted " in line:
                try:
                    parts = line.split(" accepted ")
                    time_part = parts[0].strip().split()
                    time_str = " ".join(time_part[0:2]) if len(time_part) >= 2 else ""
                    rest = parts[1].strip()
                    target_part = rest.split()[0]  # e.g. tcp:www.instagram.com:443

                    dest = target_part.split(':')
                    if len(dest) == 3:
                        domain = dest[1]
                        proto = dest[0]
                    elif len(dest) == 2:
                        domain = dest[0]
                        proto = "tcp"
                    else:
                        domain = target_part
                        proto = "tcp"

                    email = ""
                    if "email: " in rest:
                        email = rest.split("email: ")[1].strip().split()[0]

                    results.append({
                        'domain': domain,
                        'target': target_part,
                        'protocol': proto.upper(),
                        'time': time_str,
                        'email': email
                    })
                    if len(results) >= max_entries:
                        break
                except Exception:
                    continue
    except Exception as e:
        logger.debug(f"Error reading access log: {e}")

    return results


@superuser_required
def admin_dashboard_view(request):
    """
    Master Cyber Admin Dashboard for the service owner.
    Provides real-time user management, traffic auditing, domain tracking,
    latency monitor, disconnect diagnosis, and 1-click key/config reissuing.
    """
    from apps.vpn.services import sync_traffic_from_3xui

    # Sync traffic from 3X-UI SQLite on load if available
    try:
        sync_traffic_from_3xui()
    except Exception:
        pass

    users_qs = CustomUser.objects.all().prefetch_related(
        'vpn_keys__server',
        'vpn_devices',
        'connection_logs'
    ).order_by('-created_at')

    users_data = []
    total_traffic_bytes = 0

    for u in users_qs:
        key = u.vpn_keys.first()
        traffic_bytes = key.used_traffic_bytes if key else 0
        total_traffic_bytes += traffic_bytes

        # Devices list
        devs = list(u.vpn_devices.all())
        dev_icons = [d.icon for d in devs] if devs else ['—']

        # Determine last active time
        last_active = None
        if devs:
            last_active = max([d.last_active_at for d in devs if d.last_active_at], default=None)
        if not last_active:
            latest_log = u.connection_logs.first()
            if latest_log:
                last_active = latest_log.created_at

        # Count incidents / disconnects for this user in last 7 days
        recent_cutoff = timezone.now() - datetime.timedelta(days=7)
        incident_count = u.connection_logs.filter(
            event_type__in=['traffic_stall', 'stale_config', 'complaint'],
            created_at__gte=recent_cutoff
        ).count()

        users_data.append({
            'user': u,
            'key': key,
            'traffic_bytes': traffic_bytes,
            'traffic_display': key.traffic_display if key else "0 МБ",
            'traffic_percent': key.traffic_percent if key else 0,
            'devices_count': len(devs),
            'device_icons': dev_icons,
            'last_active': last_active,
            'incident_count': incident_count,
            'has_active_sub': u.has_active_subscription,
            'days_left': u.days_left,
            'direct_zones': key.get_direct_zones() if key else ['ru', 'by'],
            'custom_whitelist_count': len(key.get_custom_domains()) if key else 0,
            'custom_proxy_count': len(key.get_custom_proxy_domains()) if key else 0,
        })

    # KPIs
    total_users = len(users_data)
    active_users = sum(1 for item in users_data if item['has_active_sub'])
    expired_users = total_users - active_users
    total_traffic_gb = round(total_traffic_bytes / (1024 ** 3), 2)
    total_balance_sum = sum(item['user'].balance for item in users_data)

    # Active Servers
    servers = list(VPNServer.objects.filter(is_active=True).order_by('order', 'id'))
    online_servers = sum(1 for s in servers if s.health_status == 'online')

    # Connection Disconnects & Incidents (last 50)
    incident_logs = list(UserConnectionLog.objects.select_related('user', 'server').filter(
        event_type__in=['traffic_stall', 'stale_config', 'complaint', 'server_failover']
    ).order_by('-created_at')[:40])

    recent_24h = timezone.now() - datetime.timedelta(hours=24)
    disconnects_24h = UserConnectionLog.objects.filter(
        event_type__in=['traffic_stall', 'stale_config'],
        created_at__gte=recent_24h
    ).count()

    # Recent System Errors (500)
    system_errors = list(ErrorIncident.objects.select_related('user').order_by('-created_at')[:15])

    # Visited domains (global recent feed)
    recent_domains = get_user_domain_history(limit=30)

    admin_path = getattr(settings, 'ADMIN_URL_PATH', 'management-hq').strip('/')

    context = {
        'users_data': users_data,
        'total_users': total_users,
        'active_users': active_users,
        'expired_users': expired_users,
        'total_traffic_gb': total_traffic_gb,
        'total_balance_sum': total_balance_sum,
        'servers': servers,
        'online_servers': online_servers,
        'incident_logs': incident_logs,
        'disconnects_24h': disconnects_24h,
        'system_errors': system_errors,
        'recent_domains': recent_domains,
        'admin_path': admin_path,
        'now': timezone.now(),
    }
    return render(request, 'accounts/admin_dashboard.html', context)


@csrf_exempt
@superuser_required
def admin_add_days_view(request, user_id):
    """Adds specified number of days to user balance and instantly provisions VPN if expired."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = get_object_or_404(CustomUser, id=user_id)
    days = 1
    try:
        if request.content_type == 'application/json' and request.body:
            body = json.loads(request.body.decode('utf-8'))
            days = int(body.get('days', 1))
        else:
            days = int(request.POST.get('days', 1))
    except (ValueError, TypeError):
        days = 1

    if days <= 0:
        return JsonResponse({'success': False, 'error': 'Количество дней должно быть больше 0'}, status=400)

    daily_rate = user.daily_deduction or Decimal('3.50')
    if daily_rate <= Decimal('0.00'):
        daily_rate = Decimal('3.50')

    charge_amount = Decimal(str(days)) * daily_rate
    user.balance = (user.balance or Decimal('0.00')) + charge_amount
    user.save(update_fields=['balance', 'updated_at'])

    # Activate key and sync with 3X-UI servers
    for key in user.vpn_keys.all():
        if not key.is_active:
            key.is_active = True
            key.save(update_fields=['is_active'])

    user.sync_vpn_access()

    # Record Transaction
    Transaction.objects.create(
        user=user,
        amount=charge_amount,
        payment_method='admin',
        status='completed',
        description=f"Начисление администратором: +{days} дн. (+{charge_amount:.2f} ₽)"
    )

    return JsonResponse({
        'success': True,
        'user_id': user.id,
        'days_added': days,
        'amount_added': str(charge_amount),
        'new_balance': str(user.balance),
        'days_left': user.days_left,
        'has_active_sub': user.has_active_subscription,
        'message': f"Успешно начислено +{days} дн. (+{charge_amount:.2f} ₽) для {user.username}!"
    })


@csrf_exempt
@superuser_required
def admin_set_balance_view(request, user_id):
    """Sets exact balance for user."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = get_object_or_404(CustomUser, id=user_id)
    try:
        if request.content_type == 'application/json' and request.body:
            body = json.loads(request.body.decode('utf-8'))
            new_balance = Decimal(str(body.get('balance', 0)))
        else:
            new_balance = Decimal(str(request.POST.get('balance', 0)))
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Некорректная сумма: {e}'}, status=400)

    user.balance = max(Decimal('0.00'), new_balance)
    user.save(update_fields=['balance', 'updated_at'])
    user.sync_vpn_access()

    return JsonResponse({
        'success': True,
        'user_id': user.id,
        'new_balance': str(user.balance),
        'days_left': user.days_left,
        'has_active_sub': user.has_active_subscription,
        'message': f"Баланс пользователя {user.username} установлен на {user.balance:.2f} ₽ ({user.days_left} дн.)"
    })


@csrf_exempt
@superuser_required
def admin_reissue_key_view(request, user_id):
    """
    Reissues UUID and regenerates configuration for user across all remote nodes.
    Resets old device limits and establishes clean crypto session.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = get_object_or_404(CustomUser, id=user_id)
    key = user.vpn_keys.first()

    if not key:
        default_server = VPNServer.objects.filter(is_active=True).first()
        if not default_server:
            return JsonResponse({'success': False, 'error': 'Нет доступных активных серверов'}, status=400)
        key = VPNKey.objects.create(user=user, server=default_server)

    old_uuid = str(key.key_uuid)
    new_uuid = uuid.uuid4()
    key.key_uuid = new_uuid
    key.is_active = True
    key.save(update_fields=['key_uuid', 'is_active', 'updated_at'])

    # Reset device bindings so user's client binds cleanly
    VPNDevice.objects.filter(user=user).delete()

    # Push to all active 3X-UI nodes
    from apps.vpn.services import ensure_key_in_all_active_servers
    synced_nodes = ensure_key_in_all_active_servers(key)

    # Log action
    UserConnectionLog.objects.create(
        user=user,
        server=key.server,
        event_type='server_failover',
        details=f"⚡ Администратор перевыпустил сертификат/UUID ({old_uuid[:8]}… -> {str(new_uuid)[:8]}…) и синхронизировал {synced_nodes} нод."
    )

    return JsonResponse({
        'success': True,
        'user_id': user.id,
        'username': user.username,
        'new_uuid': str(new_uuid),
        'vless_url': key.get_vless_url(),
        'sub_url': key.get_sub_url(),
        'incy_url': key.get_incy_url(),
        'synced_nodes': synced_nodes,
        'message': f"Конфиг и сертификат для {user.username} успешно перевыпущены и синхронизированы на {synced_nodes} серверах!"
    })


@csrf_exempt
@superuser_required
def admin_toggle_user_active_view(request, user_id):
    """Freezes or unfreezes user account and cuts off 3X-UI connection immediately if banned."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = get_object_or_404(CustomUser, id=user_id)
    if user.is_superuser:
        return JsonResponse({'success': False, 'error': 'Нельзя заблокировать суперпользователя'}, status=400)

    user.is_active = not user.is_active
    user.save(update_fields=['is_active', 'updated_at'])

    for key in user.vpn_keys.all():
        key.is_active = user.is_active
        key.save(update_fields=['is_active'])

    user.sync_vpn_access()

    status_str = "активирован" if user.is_active else "заблокирован"
    return JsonResponse({
        'success': True,
        'user_id': user.id,
        'is_active': user.is_active,
        'message': f"Пользователь {user.username} успешно {status_str}."
    })


@csrf_exempt
@superuser_required
def admin_reset_devices_view(request, user_id):
    """Clears all device session slots for user."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = get_object_or_404(CustomUser, id=user_id)
    from apps.vpn.services import reset_user_devices
    count = reset_user_devices(user)

    return JsonResponse({
        'success': True,
        'user_id': user.id,
        'deleted_count': count,
        'message': f"Сброшено {count} устройств для пользователя {user.username}."
    })


@superuser_required
def admin_user_details_view(request, user_id):
    """Returns detailed user diagnostics, visited domains, routing rules, and device list in JSON."""
    user = get_object_or_404(CustomUser, id=user_id)
    key = user.vpn_keys.first()

    devs = list(user.vpn_devices.all().values(
        'id', 'device_name', 'platform', 'client_type', 'ip_address', 'last_active_at', 'is_active'
    ))

    # Visited domains from Xray access log
    user_domains = get_user_domain_history(user=user, max_entries=40)

    # Logs
    recent_logs = []
    for l in user.connection_logs.select_related('server').all()[:20]:
        recent_logs.append({
            'event_type': l.get_event_type_display(),
            'server_name': l.server.clean_name if l.server else '—',
            'server_flag': l.server.flag if l.server else '🌐',
            'up_display': l.up_display,
            'down_display': l.down_display,
            'details': l.details,
            'created_at': l.created_at.strftime('%d.%m %H:%M') if l.created_at else ''
        })

    transactions = []
    for tx in user.transactions.all()[:10]:
        transactions.append({
            'amount': str(tx.amount),
            'payment_method': tx.payment_method,
            'status': tx.status,
            'description': tx.description,
            'created_at': tx.created_at.strftime('%d.%m.%Y %H:%M') if tx.created_at else ''
        })

    return JsonResponse({
        'success': True,
        'user': {
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'telegram_id': user.telegram_id,
            'telegram_username': user.telegram_username,
            'balance': str(user.balance),
            'daily_deduction': str(user.daily_deduction),
            'days_left': user.days_left,
            'is_active': user.is_active,
            'created_at': user.created_at.strftime('%Y-%m-%d %H:%M') if user.created_at else "—",
        },
        'key': {
            'uuid': str(key.key_uuid) if key else "",
            'sub_url': key.get_sub_url() if key else "",
            'vless_url': key.get_vless_url() if key else "",
            'incy_url': key.get_incy_url() if key else "",
            'routing_url': key.get_incy_routing_deeplink() if key else "",
            'traffic_used_display': key.traffic_display if key else "0 МБ",
            'traffic_limit_gb': key.traffic_limit_gb if key else 150,
            'direct_zones': key.get_direct_zones() if key else [],
            'custom_whitelist': key.get_custom_domains() if key else [],
            'custom_proxy': key.get_custom_proxy_domains() if key else [],
        } if key else None,
        'devices': devs,
        'domains': user_domains,
        'recent_logs': recent_logs,
        'transactions': transactions,
    })


@csrf_exempt
@superuser_required
def admin_sync_all_keys_view(request):
    """Pushes all active client keys to remote 3X-UI servers."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    from apps.vpn.services import sync_all_keys_to_panel
    synced = sync_all_keys_to_panel()
    return JsonResponse({
        'success': True,
        'synced_count': synced,
        'message': f"Синхронизировано {synced} ключей на всех активных серверах!"
    })


@csrf_exempt
@superuser_required
def admin_ping_servers_view(request):
    """Performs real-time latency and connectivity checks on all active servers."""
    from apps.vpn.services import check_server_health

    servers_qs = VPNServer.objects.filter(is_active=True).order_by('order', 'id')
    results = []

    for s in servers_qs:
        health_data = check_server_health(s)
        results.append({
            'id': s.id,
            'name': s.clean_name,
            'flag': s.flag,
            'ip': s.ip,
            'port': s.port,
            'ping_ms': s.ping_ms,
            'health_status': s.health_status,
            'load_percent': s.load_percent,
            'rkn_result': s.rkn_check_result or 'handshake OK',
        })

    return JsonResponse({
        'success': True,
        'servers': results,
        'message': f"Проверено {len(results)} серверов."
    })

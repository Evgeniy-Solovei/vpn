import uuid
import json
import base64
import hmac
import hashlib
import logging
import httpx
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse, HttpResponse
from django.contrib import messages
from django.conf import settings
from apps.accounts.models import CustomUser
from .models import TariffPlan, SubscriptionPackage, Transaction, PromoCode, PaymentOrder, CentOrder, TryBitOrder

logger = logging.getLogger(__name__)

def tariffs_view(request):
    plans = TariffPlan.objects.filter(is_active=True)
    if not plans.exists():
        # Seed initial plans if empty
        TariffPlan.objects.create(
            name="BLACKROCK",
            code="blackrock",
            daily_price=Decimal("4.50"),
            speed_mbps=500,
            description="500 Мб/с пропускной канал. Комфортные сервера, 2 страны на выбор.",
            is_featured=True
        )
        TariffPlan.objects.create(
            name="BLACKEASY",
            code="blackeasy",
            daily_price=Decimal("2.40"),
            speed_mbps=50,
            description="50 Мб/с пропускной канал. Доступ к популярным сервисам.",
            is_featured=False
        )
        plans = TariffPlan.objects.filter(is_active=True)

    packages = SubscriptionPackage.get_active_packages()

    if request.headers.get('Accept') == 'application/json' or request.GET.get('format') == 'json':
        return JsonResponse({
            'success': True,
            'plans': [
                {
                    'id': p.id,
                    'name': p.name,
                    'code': p.code,
                    'daily_price': float(p.daily_price),
                    'speed_mbps': p.speed_mbps,
                    'description': p.description,
                    'is_featured': p.is_featured,
                }
                for p in plans
            ],
            'packages': [
                {
                    'id': pkg.id,
                    'name': pkg.name,
                    'days': pkg.days,
                    'price_rub': float(pkg.price_rub),
                    'price_byn': float(pkg.price_byn),
                    'daily_rub': float(pkg.daily_rub),
                    'badge': pkg.badge,
                    'is_featured': pkg.is_featured,
                }
                for pkg in packages
            ]
        })

    user = request.user if request.user.is_authenticated else None
    return render(request, 'billing/tariffs.html', {'plans': plans, 'packages': packages, 'user': user})


def _legal_context():
    return {
        'inn': '971305191960',
        'unp': 'CB0827449',
        'fio': 'Соловей Евгений Викторович',
        'status': 'Плательщик налога на профессиональный доход (Самозанятый РФ)',
        'support_email': getattr(settings, 'EMAIL_HOST_USER', 'live-dev@mail.ru') or 'live-dev@mail.ru',
        'bot_username': getattr(settings, 'BOT_USERNAME', 'live_vpn_bot'),
        'site_url': getattr(settings, 'SITE_URL', 'https://vpn.live-dev.by'),
        'packages': SubscriptionPackage.get_active_packages(),
    }


def legal_view(request):
    """Public legal information page: Merchant details, Public Offer, and Refund policy."""
    return render(request, 'billing/legal.html', _legal_context())


def privacy_view(request):
    """Dedicated Privacy Policy page."""
    return render(request, 'billing/privacy.html', _legal_context())


def terms_view(request):
    """Dedicated User Agreement / Public Offer page."""
    return render(request, 'billing/terms.html', _legal_context())


def contacts_view(request):
    """Dedicated Contacts, Requisites, and Feedback Form page."""
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        contact = request.POST.get('contact', '').strip()
        msg_text = request.POST.get('message', '').strip()
        if name and contact and msg_text:
            logger.info("Contact form submission from %s (%s): %s", name, contact, msg_text[:300])
            messages.success(request, "Спасибо! Ваше сообщение отправлено. Поддержка ответит в ближайшее время.")
            return redirect('contacts')
    return render(request, 'billing/contacts.html', _legal_context())


@login_required
def deposit_view(request):
    if request.method == 'POST':
        try:
            amount = Decimal(request.POST.get('amount', '100'))
            payment_method = request.POST.get('payment_method', 'sbp')
            
            if amount < Decimal('10'):
                messages.error(request, "Минимальная сумма пополнения — 10 ₽")
                return redirect('tariffs')

            tx = Transaction.objects.create(
                user=request.user,
                amount=amount,
                payment_method=payment_method,
                status='pending',
                description=f"Пополнение баланса через {payment_method.upper()}"
            )

            # Auto-complete for MVP / instant testing
            tx.complete()
            messages.success(request, f"Баланс успешно пополнен на {amount} ₽!")
            return redirect('dashboard')

        except Exception as e:
            messages.error(request, f"Ошибка при создании платежа: {e}")
            return redirect('tariffs')

    return redirect('tariffs')


@login_required
def toggle_autopay_view(request):
    if request.method == 'POST':
        user = request.user
        user.autopay = not user.autopay
        user.save()
        return JsonResponse({'success': True, 'autopay': user.autopay})
    return JsonResponse({'success': False}, status=400)


@csrf_exempt
def activate_promo_view(request):
    """
    Activate promo code (3, 5, 10 days free).
    Supports AJAX JSON from web/MiniApp and Telegram Bot.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    try:
        user = None
        code_str = ""

        if request.body:
            try:
                data = json.loads(request.body.decode('utf-8'))
                code_str = data.get('code', '').strip().upper()
                if data.get('telegram_id'):
                    user = CustomUser.objects.filter(telegram_id=str(data.get('telegram_id'))).first()
                elif data.get('user_id'):
                    user = CustomUser.objects.filter(id=data.get('user_id')).first()
            except Exception:
                pass

        if not code_str:
            code_str = request.POST.get('code', '').strip().upper()

        if not user and request.user.is_authenticated:
            user = request.user

        if not user:
            return JsonResponse({'success': False, 'error': 'Требуется авторизация'}, status=401)

        if not code_str:
            return JsonResponse({'success': False, 'error': 'Введите промокод'}, status=400)

        promo = PromoCode.objects.filter(code__iexact=code_str).first()
        if not promo:
            return JsonResponse({'success': False, 'error': f'Промокод «{code_str}» не найден'}, status=404)

        can_use, reason = promo.can_be_used_by(user)
        if not can_use:
            return JsonResponse({'success': False, 'error': reason}, status=400)

        bonus_rub = promo.activate_for(user)

        return JsonResponse({
            'success': True,
            'message': f'🎉 Промокод активирован! Вам начислено +{promo.days} дн. бесплатно (+{bonus_rub} ₽)',
            'bonus_days': promo.days,
            'bonus_rub': float(bonus_rub),
            'new_balance': float(user.balance),
            'days_left': user.days_left
        })
    except Exception as e:
        logger.exception("Error activating promo code: %s", e)
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@csrf_exempt
def bepaid_checkout_view(request):
    """
    Creates bePaid payment session (Customer to Point / Checkout API)
    for Belarus cards, Belkart, ERIP, MIR.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    user = None
    if request.user.is_authenticated:
        user = request.user
    else:
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
            if data.get('telegram_id'):
                user = CustomUser.objects.filter(telegram_id=str(data.get('telegram_id'))).first()
            elif data.get('user_id'):
                user = CustomUser.objects.filter(id=data.get('user_id')).first()
        except Exception:
            pass

    if not user:
        return JsonResponse({'error': 'Пользователь не найден'}, status=404)

    shop_id = getattr(settings, 'BEPAID_SHOP_ID', '4225')
    secret_key = getattr(settings, 'BEPAID_SECRET_KEY', '3834fbef1fe6ea024ef77f5c79ec7ff1ba710ea6241c08c2f341afda8af4c1c4')
    test_mode = getattr(settings, 'BEPAID_TEST_MODE', True)
    checkout_api_url = getattr(settings, 'BEPAID_CHECKOUT_URL', 'https://checkout.bepaid.by/ctp/api/checkouts')

    order_id = f"LD-{uuid.uuid4().hex[:10].upper()}"

    # Dynamic package extraction from SubscriptionPackage
    packages = SubscriptionPackage.get_active_packages()
    package_id = None
    days_req = None
    if request.content_type == 'application/json' and request.body:
        try:
            req_data = json.loads(request.body.decode('utf-8'))
            package_id = req_data.get('package_id')
            days_req = req_data.get('days')
        except Exception:
            pass
    else:
        package_id = request.POST.get('package_id')
        days_req = request.POST.get('days')

    pkg = None
    if package_id:
        pkg = packages.filter(id=package_id).first()
    elif days_req:
        pkg = packages.filter(days=days_req).first()

    if not pkg:
        pkg = packages.filter(is_featured=True).first() or packages.first()

    if pkg:
        days = pkg.days
        amount_byn = pkg.price_byn
        amount_rub = pkg.price_rub
    else:
        days = 30
        amount_byn = Decimal('5.00')
        amount_rub = Decimal('150.00')

    amount_cents = int(amount_byn * 100)

    site_url = getattr(settings, 'SITE_URL', 'http://vpn.live-dev.by').rstrip('/')
    notification_url = f"{site_url}/billing/bepaid/webhook/"
    return_url = f"{site_url}/dashboard/?payment=success&order={order_id}"

    payload = {
        "checkout": {
            "test": test_mode,
            "transaction_type": "payment",
            "attempts": 3,
            "version": 2,
            "order": {
                "amount": amount_cents,
                "currency": "BYN",
                "description": f"VPN live-dev: Подписка на {days} дней ({user.username})",
                "tracking_id": order_id,
            },
            "customer": {
                "email": user.email or f"{user.username}@live-dev.by",
                "first_name": user.username,
            },
            "settings": {
                "auto_return": 3,
                "return_url": return_url,
                "success_url": return_url,
                "decline_url": f"{site_url}/dashboard/?payment=failed",
                "fail_url": f"{site_url}/dashboard/?payment=failed",
                "cancel_url": f"{site_url}/dashboard/?payment=cancelled",
                "notification_url": notification_url,
                "button_text": "Вернуться в Личный кабинет",
                "language": "ru",
            },
            "payment_method": {
                "types": ["credit_card", "erip"]
            }
        }
    }

    checkout_url = ""
    bepaid_token = ""

    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            resp = client.post(
                checkout_api_url,
                json=payload,
                auth=(str(shop_id), str(secret_key)),
                headers={'Accept': 'application/json', 'Content-Type': 'application/json'}
            )
            if resp.status_code in (200, 201):
                res_data = resp.json().get('checkout', {})
                bepaid_token = res_data.get('token', '')
                checkout_url = res_data.get('redirect_url', '')
            else:
                logger.error("bePaid error: %s - %s", resp.status_code, resp.text)
    except Exception as e:
        logger.exception("bePaid API connection exception: %s", e)

    # If test mode and offline or API unavailable, provide fallback mock URL
    if not checkout_url:
        checkout_url = f"{site_url}/billing/bepaid/mock-pay/{order_id}/"

    order = PaymentOrder.objects.create(
        order_id=order_id,
        user=user,
        amount_byn=amount_byn,
        amount_rub=amount_rub,
        days=days,
        status=PaymentOrder.Status.PENDING,
        bepaid_checkout_url=checkout_url,
        bepaid_token=bepaid_token
    )

    return JsonResponse({
        'success': True,
        'order_id': order.order_id,
        'amount_byn': str(order.amount_byn),
        'amount_rub': str(order.amount_rub),
        'days': order.days,
        'checkout_url': checkout_url
    })


@csrf_exempt
def bepaid_webhook_view(request):
    """
    bePaid Webhook Callback handler.
    Called by bePaid server upon successful payment.
    """
    if request.method != 'POST':
        return HttpResponse('Method not allowed', status=405)

    shop_id = str(getattr(settings, 'BEPAID_SHOP_ID', '') or '')
    secret_key = str(getattr(settings, 'BEPAID_SECRET_KEY', '') or '')

    # Optional Basic Auth check if provided
    auth_header = request.headers.get('Authorization', '')
    if auth_header and secret_key:
        expected = 'Basic ' + base64.b64encode(f'{shop_id}:{secret_key}'.encode()).decode()
        if not hmac.compare_digest(auth_header, expected):
            logger.warning("Invalid bePaid webhook credentials")
            return HttpResponse('Unauthorized', status=401)

    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
        transaction = data.get('transaction', {})
        order_id = transaction.get('tracking_id') or data.get('order_id')
        status = transaction.get('status') or data.get('status')

        if not order_id:
            return HttpResponse('order_id missing', status=400)

        order = PaymentOrder.objects.filter(order_id=order_id).first()
        if not order:
            logger.warning("bePaid order not found: %s", order_id)
            return HttpResponse('Order not found', status=404)

        if status in ('successful', 'paid'):
            order.complete_payment()
            logger.info("Order %s successfully paid and activated", order_id)
            return HttpResponse('OK', status=200)

        return HttpResponse('Ignored', status=200)
    except Exception as e:
        logger.exception("bePaid webhook exception: %s", e)
        return HttpResponse('Internal error', status=500)


@login_required
def bepaid_mock_pay_view(request, order_id):
    """Mock payment page for instant testing in local environment."""
    order = get_object_or_404(PaymentOrder, order_id=order_id, user=request.user)
    if request.method == 'POST':
        order.complete_payment()
        messages.success(request, f"🎉 Тестовая оплата {order.amount_byn} BYN успешно проведена! Баланс пополнен на {order.amount_rub} ₽.")
        return redirect('dashboard')

    return render(request, 'billing/bepaid_mock.html', {'order': order})


# ==========================================
# TRYBIT PAYMENT GATEWAY (app.trybit.com / API v2)
# ==========================================

def _verify_trybit_jwt(token_str: str, secret_key: str) -> dict | None:
    """
    Verifies HS256 JWT token sent by TryBit in callback requests using TRYBIT_SECRET_KEY.
    Returns decoded payload dict if valid, None otherwise.
    """
    if not token_str or not secret_key:
        return None
    try:
        parts = str(token_str).strip().split('.')
        if len(parts) != 3:
            return None
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode('utf-8')
        expected_sig = hmac.new(secret_key.encode('utf-8'), signing_input, hashlib.sha256).digest()
        expected_b64 = base64.urlsafe_b64encode(expected_sig).rstrip(b'=').decode('utf-8')
        if not hmac.compare_digest(expected_b64, sig_b64):
            return None
        padded = payload_b64 + '=' * (-len(payload_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(padded).decode('utf-8'))
    except Exception:
        return None


@csrf_exempt
def trybit_create_payment_view(request):
    """
    Creates an invoice via TryBit POST /v2/invoice/create.
    Supports web form POST and AJAX/Bot JSON requests.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = None
    if request.user.is_authenticated:
        user = request.user
    else:
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
            if data.get('telegram_id'):
                user = CustomUser.objects.filter(telegram_id=str(data.get('telegram_id'))).first()
            elif data.get('user_id'):
                user = CustomUser.objects.filter(id=data.get('user_id')).first()
        except Exception:
            pass

    if not user:
        if request.headers.get('Accept') == 'application/json' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'error': 'Пользователь не найден'}, status=404)
        messages.error(request, "Для пополнения необходимо авторизоваться")
        return redirect('login')

    is_json = (
        request.headers.get('Accept') == 'application/json' or
        request.content_type == 'application/json' or
        request.headers.get('X-Requested-With') == 'XMLHttpRequest' or
        request.POST.get('format') == 'json'
    )

    package_id = None
    days_req = None
    amount_str = None

    if request.content_type == 'application/json' and request.body:
        try:
            payload_data = json.loads(request.body.decode('utf-8'))
            package_id = payload_data.get('package_id')
            days_req = payload_data.get('days')
            amount_str = payload_data.get('amount')
        except Exception:
            pass
    else:
        package_id = request.POST.get('package_id')
        days_req = request.POST.get('days')
        amount_str = request.POST.get('amount')

    packages = SubscriptionPackage.get_active_packages()
    pkg = None
    if package_id:
        pkg = packages.filter(id=package_id).first()
    elif days_req:
        pkg = packages.filter(days=days_req).first()

    if pkg:
        amount_rub = pkg.price_rub
        days = pkg.days
    elif amount_str:
        try:
            amount_rub = Decimal(str(amount_str))
            if amount_rub < Decimal('10'):
                amount_rub = Decimal('10.00')
        except Exception:
            amount_rub = Decimal('190.00')
        daily_price = user.daily_deduction or Decimal('6.33')
        days = max(1, int(amount_rub / daily_price))
    else:
        pkg = packages.filter(is_featured=True).first() or packages.first()
        if pkg:
            amount_rub = pkg.price_rub
            days = pkg.days
        else:
            amount_rub = Decimal('190.00')
            days = 30

    shop_id = getattr(settings, 'TRYBIT_SHOP_ID', 'ObCl9Z1l9zcskGZf')
    api_key = getattr(settings, 'TRYBIT_API_KEY', '')
    api_url = getattr(settings, 'TRYBIT_API_URL', 'https://api.trybit.com/v2').rstrip('/')

    if not api_key or not shop_id:
        msg = "Платёжный шлюз TryBit не настроен."
        if is_json:
            return JsonResponse({'success': False, 'error': msg}, status=503)
        messages.error(request, msg)
        return redirect('tariffs')

    order_id = f"LD-TB-{uuid.uuid4().hex[:10].upper()}"
    payload = {
        'amount': float(amount_rub),
        'shop_id': shop_id,
        'currency': 'RUB',
        'order_id': order_id,
    }
    if user.email:
        payload['email'] = user.email

    try:
        with httpx.Client(timeout=12.0, trust_env=False) as client:
            resp = client.post(
                f"{api_url}/invoice/create",
                json=payload,
                headers={
                    'Authorization': f"Token {api_key}",
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                }
            )
            res_json = resp.json() if resp.content else {}
            result = res_json.get('result') or {}
            pay_url = result.get('link', '')
            invoice_uuid = result.get('uuid', '')

            if resp.status_code in (200, 201) and res_json.get('status') == 'success' and pay_url:
                order = TryBitOrder.objects.create(
                    order_id=order_id,
                    invoice_uuid=invoice_uuid,
                    user=user,
                    amount_rub=amount_rub,
                    days=days,
                    status=TryBitOrder.Status.PENDING,
                    pay_url=pay_url,
                )
                if is_json:
                    return JsonResponse({
                        'success': True,
                        'order_id': order.order_id,
                        'invoice_uuid': order.invoice_uuid,
                        'amount_rub': f"{order.amount_rub:.2f}",
                        'days': order.days,
                        'checkout_url': order.pay_url,
                    })
                return redirect(order.pay_url)
            else:
                logger.error("TryBit invoice/create error %s: %s", resp.status_code, resp.text)
                err_msg = "Ошибка создания счёта в TryBit. Попробуйте позже."
    except Exception as e:
        logger.exception("TryBit invoice/create exception: %s", e)
        err_msg = "Не удалось соединиться с платёжным шлюзом TryBit."

    if is_json:
        return JsonResponse({'success': False, 'error': err_msg}, status=502)
    messages.error(request, err_msg)
    return redirect('tariffs')


@csrf_exempt
def trybit_success_view(request):
    """URL успешной оплаты для TryBit."""
    if request.user.is_authenticated:
        messages.success(request, "🎉 Оплата прошла успешно! Подписка и баланс активированы.")
        return redirect('dashboard')
    return redirect('/dashboard/?payment=success')


@csrf_exempt
def trybit_fail_view(request):
    """URL неудачной оплаты для TryBit."""
    if request.user.is_authenticated:
        messages.warning(request, "Платёж был отменён или не завершён. Средства не списаны.")
        return redirect('dashboard')
    return redirect('/dashboard/?payment=fail')


@csrf_exempt
def trybit_webhook_view(request):
    """
    URL для уведомлений (Callback) от TryBit.
    Verifies HS256 JWT token using TRYBIT_SECRET_KEY.
    """
    if request.method != 'POST':
        return HttpResponse('Method not allowed', status=405)

    params = {}
    if request.POST:
        params = request.POST
    elif request.body:
        try:
            params = json.loads(request.body.decode('utf-8'))
        except Exception:
            params = {}

    status_val = str(params.get('status', '')).lower()
    invoice_id = str(params.get('invoice_id', '')).strip()
    order_id = str(params.get('order_id', '')).strip()
    token_str = str(params.get('token', '')).strip()

    logger.info("TryBit callback received: status=%s invoice_id=%s order_id=%s", status_val, invoice_id, order_id)

    secret_key = getattr(settings, 'TRYBIT_SECRET_KEY', '')
    if secret_key and token_str:
        decoded = _verify_trybit_jwt(token_str, secret_key)
        if decoded is None:
            logger.warning("TryBit callback invalid JWT signature for order_id=%s invoice_id=%s", order_id, invoice_id)
            return HttpResponse('Invalid signature', status=403)

    if not order_id and not invoice_id:
        return HttpResponse('OK', status=200)

    order = TryBitOrder.objects.filter(order_id=order_id).first() if order_id else None
    if not order and invoice_id:
        inv_variants = [invoice_id, f"INV-{invoice_id}"] if not invoice_id.startswith("INV-") else [invoice_id, invoice_id[4:]]
        order = TryBitOrder.objects.filter(invoice_uuid__in=inv_variants).first()

    if not order:
        logger.info("TryBit callback for unknown/test invoice: order_id=%s invoice_id=%s", order_id, invoice_id)
        return HttpResponse('OK', status=200)

    if status_val == 'success':
        order.complete_payment(invoice_uuid=invoice_id)
        logger.info("TryBit order %s (%s ₽) marked PAID", order.order_id, order.amount_rub)

    return HttpResponse('OK', status=200)


def _extract_cent_params(request):
    """Extracts parameters from application/x-www-form-urlencoded POST, JSON body, or GET."""
    if request.POST:
        return request.POST
    if request.body:
        try:
            data = json.loads(request.body.decode('utf-8'))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return request.GET


def _verify_cent_md5(parts: list, received_sig: str, api_token: str) -> bool:
    """Computes strtoupper(md5(part1:part2:...:api_token)) and compares in constant time."""
    if not api_token or not received_sig:
        return False
    raw = ":".join([str(p) for p in parts] + [str(api_token)])
    expected = hashlib.md5(raw.encode('utf-8')).hexdigest().upper()
    return hmac.compare_digest(expected, str(received_sig).strip().upper())


@csrf_exempt
def cent_create_payment_view(request):
    """
    Creates a bill via Cent.app POST /api/v1/bill/create.
    Supports web form POST and AJAX/Bot JSON requests.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    user = None
    if request.user.is_authenticated:
        user = request.user
    else:
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
            if data.get('telegram_id'):
                user = CustomUser.objects.filter(telegram_id=str(data.get('telegram_id'))).first()
            elif data.get('user_id'):
                user = CustomUser.objects.filter(id=data.get('user_id')).first()
        except Exception:
            pass

    if not user:
        if request.headers.get('Accept') == 'application/json' or request.content_type == 'application/json':
            return JsonResponse({'success': False, 'error': 'Пользователь не найден'}, status=404)
        messages.error(request, "Для пополнения необходимо авторизоваться")
        return redirect('login')

    is_json = (
        request.headers.get('Accept') == 'application/json' or
        request.content_type == 'application/json' or
        request.headers.get('X-Requested-With') == 'XMLHttpRequest' or
        request.POST.get('format') == 'json'
    )

    package_id = None
    days_req = None
    amount_str = None
    payment_method = ''

    if request.content_type == 'application/json' and request.body:
        try:
            payload_data = json.loads(request.body.decode('utf-8'))
            package_id = payload_data.get('package_id')
            days_req = payload_data.get('days')
            amount_str = payload_data.get('amount')
            payment_method = payload_data.get('payment_method', '')
        except Exception:
            pass
    else:
        package_id = request.POST.get('package_id')
        days_req = request.POST.get('days')
        amount_str = request.POST.get('amount')
        payment_method = request.POST.get('payment_method', '')

    packages = SubscriptionPackage.get_active_packages()
    pkg = None
    if package_id:
        pkg = packages.filter(id=package_id).first()
    elif days_req:
        pkg = packages.filter(days=days_req).first()

    if pkg:
        amount_rub = pkg.price_rub
        days = pkg.days
    elif amount_str:
        try:
            amount_rub = Decimal(str(amount_str))
            if amount_rub < Decimal('10'):
                amount_rub = Decimal('10.00')
        except Exception:
            amount_rub = Decimal('190.00')
        daily_price = user.daily_deduction or Decimal('6.33')
        days = max(1, int(amount_rub / daily_price))
    else:
        pkg = packages.filter(is_featured=True).first() or packages.first()
        if pkg:
            amount_rub = pkg.price_rub
            days = pkg.days
        else:
            amount_rub = Decimal('190.00')
            days = 30

    shop_id = getattr(settings, 'CENT_SHOP_ID', '4ovyrrDme8')
    api_token = getattr(settings, 'CENT_API_TOKEN', '')
    api_url = getattr(settings, 'CENT_API_URL', 'https://cent.app/api/v1').rstrip('/')
    site_url = getattr(settings, 'SITE_URL', 'https://vpn.live-dev.by').rstrip('/')

    if not api_token:
        msg = "Платёжный шлюз Cent.app проходит модерацию. Для пополнения напишите @livedev_by."
        if is_json:
            return JsonResponse({'success': False, 'error': msg}, status=503)
        messages.info(request, msg)
        return redirect('tariffs')

    order_id = f"LD-CENT-{uuid.uuid4().hex[:10].upper()}"
    form_data = {
        'amount': f"{amount_rub:.2f}",
        'shop_id': shop_id,
        'order_id': order_id,
        'description': f"VPN live-dev: Подписка {days} дн. ({user.username})"[:255],
        'type': 'normal',
        'locale': 'ru',
        'currency_in': 'RUB',
        'account_currency': 'RUB',
        'custom': str(user.id),
        'name': f"Подписка VPN live-dev ({days} дн.)",
        'ttl': '1800',
        'return_url': f"{site_url}/dashboard/",
        'success_url': f"{site_url}/billing/cent/success/",
        'fail_url': f"{site_url}/billing/cent/fail/",
    }
    if payment_method in ('SBP', 'BANK_CARD'):
        form_data['payment_method'] = payment_method
    if user.email:
        form_data['payer_data[email]'] = user.email

    try:
        with httpx.Client(timeout=12.0, trust_env=False) as client:
            resp = client.post(
                f"{api_url}/bill/create",
                data=form_data,
                headers={'Authorization': f"Bearer {api_token}", 'Accept': 'application/json'}
            )
            res_json = resp.json() if resp.content else {}
            is_ok = str(res_json.get('success', '')).lower() == 'true' or res_json.get('success') is True
            if resp.status_code in (200, 201) and is_ok and res_json.get('link_page_url'):
                order = CentOrder.objects.create(
                    order_id=order_id,
                    bill_id=res_json.get('bill_id', ''),
                    user=user,
                    amount_rub=amount_rub,
                    days=days,
                    payment_method=payment_method or 'ALL',
                    status=CentOrder.Status.PENDING,
                    link_page_url=res_json.get('link_page_url', ''),
                    link_url=res_json.get('link_url', ''),
                )
                if is_json:
                    return JsonResponse({
                        'success': True,
                        'order_id': order.order_id,
                        'bill_id': order.bill_id,
                        'amount_rub': f"{order.amount_rub:.2f}",
                        'days': order.days,
                        'checkout_url': order.link_page_url,
                        'link_url': order.link_url,
                    })
                return redirect(order.link_page_url)
            else:
                logger.error("Cent.app bill/create error %s: %s", resp.status_code, resp.text)
                err_msg = "Ошибка создания счёта в платёжной системе. Попробуйте позже."
    except Exception as e:
        logger.exception("Cent.app bill/create exception: %s", e)
        err_msg = "Не удалось соединиться с платёжным шлюзом."

    if is_json:
        return JsonResponse({'success': False, 'error': err_msg}, status=502)
    messages.error(request, err_msg)
    return redirect('tariffs')


@csrf_exempt
def cent_success_view(request):
    """
    Success URL redirect target (Cent.app sends POST with InvId, OutSum, CurrencyIn, custom).
    Checks bill status via GET /api/v1/bill/status if webhook hasn't arrived yet.
    """
    params = _extract_cent_params(request)
    inv_id = params.get('InvId') or params.get('order_id')

    if inv_id:
        order = CentOrder.objects.filter(order_id=inv_id).first()
        if order and order.status == CentOrder.Status.PENDING and order.bill_id:
            api_token = getattr(settings, 'CENT_API_TOKEN', '')
            api_url = getattr(settings, 'CENT_API_URL', 'https://cent.app/api/v1').rstrip('/')
            if api_token:
                try:
                    with httpx.Client(timeout=5.0, trust_env=False) as client:
                        resp = client.get(
                            f"{api_url}/bill/status",
                            params={'id': order.bill_id},
                            headers={'Authorization': f"Bearer {api_token}", 'Accept': 'application/json'}
                        )
                        if resp.status_code == 200:
                            status_val = str(resp.json().get('status', '')).upper()
                            if status_val in ('SUCCESS', 'OVERPAID'):
                                order.complete_payment()
                except Exception as e:
                    logger.warning("Cent.app bill/status check failed on success redirect: %s", e)

    if request.user.is_authenticated:
        messages.success(request, "🎉 Оплата прошла успешно! Подписка и баланс активированы.")
        return redirect('dashboard')
    return redirect('/dashboard/?payment=success')


@csrf_exempt
def cent_fail_view(request):
    """Fail URL redirect target (Cent.app sends POST or GET)."""
    params = _extract_cent_params(request)
    inv_id = params.get('InvId') or params.get('order_id')
    if inv_id:
        CentOrder.objects.filter(order_id=inv_id, status=CentOrder.Status.PENDING).update(status=CentOrder.Status.CANCELED)

    if request.user.is_authenticated:
        messages.warning(request, "Платёж был отменён или не завершён. Средства не списаны.")
        return redirect('dashboard')
    return redirect('/dashboard/?payment=fail')


@csrf_exempt
def cent_webhook_view(request):
    """
    Result URL (Payment postback) for Cent.app.
    Signature: strtoupper(md5($OutSum . ":" . $InvId . ":" . $apiToken))
    """
    if request.method != 'POST':
        return HttpResponse('Method not allowed', status=405)

    params = _extract_cent_params(request)
    inv_id = params.get('InvId', '')
    out_sum = params.get('OutSum', '')
    status_val = str(params.get('Status', '')).upper()
    trs_id = params.get('TrsId', '')
    sig = params.get('SignatureValue', '')

    api_token = getattr(settings, 'CENT_API_TOKEN', '')
    if api_token and inv_id:
        if not _verify_cent_md5([out_sum, inv_id], sig, api_token):
            logger.warning("Cent.app Payment postback invalid signature for InvId=%s", inv_id)
            return HttpResponse('Invalid signature', status=403)

    if not inv_id:
        logger.info("Cent.app Result webhook ping received (no InvId)")
        return HttpResponse('OK', status=200)

    order = CentOrder.objects.filter(order_id=inv_id).first()
    if not order:
        logger.warning("Cent.app Payment postback order not found: InvId=%s", inv_id)
        return HttpResponse('Order not found', status=404)

    if status_val in ('SUCCESS', 'OVERPAID'):
        order.complete_payment(trs_id=trs_id)
        logger.info("Cent.app order %s (%s ₽) marked PAID (TrsId=%s)", order.order_id, order.amount_rub, trs_id)
    elif status_val == 'FAIL':
        if order.status == CentOrder.Status.PENDING:
            order.status = CentOrder.Status.CANCELED
            order.save(update_fields=['status'])
            logger.info("Cent.app order %s marked CANCELED", order.order_id)

    return HttpResponse('OK', status=200)


@csrf_exempt
def cent_refund_view(request):
    """
    Refund postback handler for Cent.app.
    Signature: strtoupper(md5($Amount . ":" . $Currency . ":" . $BillId . ":" . $PaymentId . ":" . $Id . ":" . $apiToken))
    """
    if request.method != 'POST':
        return HttpResponse('Method not allowed', status=405)

    params = _extract_cent_params(request)
    refund_id = params.get('Id', '')
    amount_str = params.get('Amount', '')
    currency = params.get('Currency', '')
    status_val = str(params.get('Status', '')).upper()
    inv_id = params.get('InvId', '')
    bill_id = params.get('BillId', '')
    payment_id = params.get('PaymentId', '')
    sig = params.get('SignatureValue', '')

    api_token = getattr(settings, 'CENT_API_TOKEN', '')
    if api_token and refund_id:
        if not _verify_cent_md5([amount_str, currency, bill_id, payment_id, refund_id], sig, api_token):
            logger.warning("Cent.app Refund postback invalid signature for Id=%s, InvId=%s", refund_id, inv_id)
            return HttpResponse('Invalid signature', status=403)

    if status_val == 'SUCCESS':
        order = CentOrder.objects.filter(order_id=inv_id).first() if inv_id else None
        if not order and bill_id:
            order = CentOrder.objects.filter(bill_id=bill_id).first()
        if order:
            try:
                refund_amt = Decimal(str(amount_str)) if amount_str else None
            except Exception:
                refund_amt = None
            order.revert_payment(reason='refund', amount=refund_amt)
            logger.info("Cent.app Refund processed for order %s (amount=%s)", order.order_id, amount_str)

    return HttpResponse('OK', status=200)


@csrf_exempt
def cent_chargeback_view(request):
    """
    Chargeback postback handler for Cent.app.
    Signature: strtoupper(md5($BillId . ":" . $PaymentId . ":" . $Id . ":" . $apiToken))
    """
    if request.method != 'POST':
        return HttpResponse('Method not allowed', status=405)

    params = _extract_cent_params(request)
    cb_id = params.get('Id', '')
    status_val = str(params.get('Status', '')).upper()
    inv_id = params.get('InvId', '')
    bill_id = params.get('BillId', '')
    payment_id = params.get('PaymentId', '')
    sig = params.get('SignatureValue', '')

    api_token = getattr(settings, 'CENT_API_TOKEN', '')
    if api_token and cb_id:
        if not _verify_cent_md5([bill_id, payment_id, cb_id], sig, api_token):
            logger.warning("Cent.app Chargeback postback invalid signature for Id=%s, InvId=%s", cb_id, inv_id)
            return HttpResponse('Invalid signature', status=403)

    if status_val == 'SUCCESS':
        order = CentOrder.objects.filter(order_id=inv_id).first() if inv_id else None
        if not order and bill_id:
            order = CentOrder.objects.filter(bill_id=bill_id).first()
        if order:
            order.revert_payment(reason='chargeback')
            logger.info("Cent.app Chargeback processed for order %s", order.order_id)

    return HttpResponse('OK', status=200)





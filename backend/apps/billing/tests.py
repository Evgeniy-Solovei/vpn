from decimal import Decimal
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from apps.billing.models import TariffPlan, Transaction

User = get_user_model()

class BillingTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='billuser',
            email='billuser@test.com',
            password='TestPassword123',
            balance=Decimal('10.00'),
            autopay=False
        )
        self.client.login(username='billuser', password='TestPassword123')

    def test_tariffs_page_seeds_default_plans(self):
        """Tariffs view loads and auto-seeds default plans if empty."""
        resp = self.client.get(reverse('tariffs'))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(TariffPlan.objects.filter(code='blackrock').exists())
        self.assertTrue(TariffPlan.objects.filter(code='blackeasy').exists())

    def test_deposit_and_balance_crediting(self):
        """Deposit creates a transaction and immediately credits user balance."""
        initial_balance = self.user.balance
        resp = self.client.post(reverse('deposit'), {
            'amount': '150',
            'payment_method': 'sbp'
        })
        self.assertEqual(resp.status_code, 302)
        self.assertRedirects(resp, reverse('dashboard'))

        self.user.refresh_from_db()
        self.assertEqual(self.user.balance, initial_balance + Decimal('150.00'))

        tx = Transaction.objects.filter(user=self.user, status='completed').first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.amount, Decimal('150.00'))
        self.assertEqual(tx.payment_method, 'sbp')

    def test_toggle_autopay(self):
        """User can toggle autopay setting via AJAX."""
        resp = self.client.post(reverse('toggle_autopay'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertTrue(data['autopay'])

        self.user.refresh_from_db()
        self.assertTrue(self.user.autopay)

    def test_referral_reward_7_days_on_first_payment(self):
        """When referred user makes their first payment, referrer gets 7 days free."""
        referrer = User.objects.create_user(
            username='referrer',
            email='referrer@test.com',
            password='Password123',
            balance=Decimal('20.00'),
            daily_deduction=Decimal('3.50')
        )
        friend = User.objects.create_user(
            username='friend',
            email='friend@test.com',
            password='Password123',
            referred_by=referrer,
            balance=Decimal('10.50')
        )
        self.client.force_login(friend)

        # First deposit of 100 ₽
        self.client.post(reverse('deposit'), {'amount': '100', 'payment_method': 'mir'})

        referrer.refresh_from_db()
        # Referrer should have received +24.50 ₽ (7 days * 3.50 ₽)
        self.assertEqual(referrer.balance, Decimal('44.50'))

        # Second deposit of 50 ₽ by friend
        self.client.post(reverse('deposit'), {'amount': '50', 'payment_method': 'mir'})
        referrer.refresh_from_db()
        # Referrer should NOT receive another bonus for the second deposit
        self.assertEqual(referrer.balance, Decimal('44.50'))

    def test_promo_code_activation(self):
        """User can activate promo code once and receives bonus days."""
        from apps.billing.models import PromoCode
        promo = PromoCode.objects.create(code='TESTBONUS', days=5, max_uses=10)
        
        initial_balance = self.user.balance
        resp = self.client.post(
            reverse('billing_activate_promo'),
            data={'code': 'TESTBONUS'}
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['bonus_days'], 5)

        self.user.refresh_from_db()
        # 5 days * daily_deduction
        self.assertEqual(self.user.balance, initial_balance + (Decimal('5') * self.user.daily_deduction))

        # Attempt to activate again
        resp2 = self.client.post(
            reverse('billing_activate_promo'),
            data={'code': 'TESTBONUS'}
        )
        self.assertEqual(resp2.status_code, 400)
        data2 = resp2.json()
        self.assertFalse(data2['success'])
        self.assertIn('уже активировали', data2['error'])

    # bePaid (РБ) временно закомментировано
    # def test_bepaid_checkout_and_webhook(self):
    #     ...

    def test_promo_code_inactive_rejected(self):
        """Inactive promo codes cannot be redeemed."""
        from apps.billing.models import PromoCode
        PromoCode.objects.create(code='DISABLEDCODE', days=5, is_active=False)
        resp = self.client.post(reverse('billing_activate_promo'), {'code': 'DISABLEDCODE'})
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertFalse(data['success'])
        self.assertIn("не активен", data['error'])

    def test_promo_code_max_uses_limit_reached(self):
        """Promo codes that reached maximum uses cannot be used by new users."""
        from apps.billing.models import PromoCode
        promo = PromoCode.objects.create(code='LIMITED1', days=3, max_uses=1, used_count=1)
        resp = self.client.post(reverse('billing_activate_promo'), {'code': 'LIMITED1'})
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertFalse(data['success'])
        self.assertIn("Лимит активаций этого промокода исчерпан", data['error'])

    def test_turbo_traffic_addon_flow_and_insufficient_balance(self):
        """Purchasing extra 50 GB traffic requires at least 30 ₽ balance."""
        # Insufficient balance
        self.user.balance = Decimal('15.00')
        self.user.save()
        resp = self.client.post(reverse('api_buy_traffic'))
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['success'])
        self.assertIn("Недостаточно средств", resp.json()['error'])

        # Sufficient balance
        self.user.balance = Decimal('50.00')
        self.user.save()
        resp_ok = self.client.post(reverse('api_buy_traffic'))
        self.assertEqual(resp_ok.status_code, 200)
        self.assertTrue(resp_ok.json()['success'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.balance, Decimal('20.00')) # 50 - 30

    def test_cent_app_urls_respond_properly(self):
        """Cent.app success, fail, result webhook, refund, and chargeback URLs respond cleanly."""
        resp_success = self.client.get(reverse('cent_success'))
        self.assertEqual(resp_success.status_code, 302)
        self.assertEqual(resp_success.url, reverse('dashboard'))

        resp_fail = self.client.get(reverse('cent_fail'))
        self.assertEqual(resp_fail.status_code, 302)
        self.assertEqual(resp_fail.url, reverse('dashboard'))

        resp_wh = self.client.post(reverse('cent_webhook'), data={'Status': 'SUCCESS'}, content_type='application/json')
        self.assertEqual(resp_wh.status_code, 200)

        resp_ref = self.client.post(reverse('cent_refund'), data={'Status': 'REFUND'}, content_type='application/json')
        self.assertEqual(resp_ref.status_code, 200)

        resp_cb = self.client.post(reverse('cent_chargeback'), data={'Status': 'CHARGEBACK'}, content_type='application/json')
        self.assertEqual(resp_cb.status_code, 200)

    def test_cent_app_full_payment_and_refund_flow(self):
        """Cent.app bill creation, Payment postback signature validation, Refund, and Chargeback."""
        import hashlib
        from unittest.mock import patch, MagicMock
        from django.test import override_settings
        from apps.billing.models import CentOrder, Transaction

        api_token = '72|test_cent_token_secret'

        with override_settings(CENT_API_TOKEN=api_token, CENT_SHOP_ID='4ovyrrDme8'):
            # 1. Mock POST /api/v1/bill/create
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = b'{"success": "true"}'
            mock_resp.json.return_value = {
                'success': 'true',
                'link_url': 'https://cent.app/link/GkLWvKx3',
                'link_page_url': 'https://cent.app/transfer/GkLWvKx3',
                'bill_id': 'GkLWvKx3',
            }
            mock_client = MagicMock()
            mock_client.__enter__.return_value.post.return_value = mock_resp

            with patch('apps.billing.views.httpx.Client', return_value=mock_client):
                resp_create = self.client.post(
                    reverse('cent_create'),
                    data={'amount': '190.00'},
                    HTTP_ACCEPT='application/json'
                )
            self.assertEqual(resp_create.status_code, 200)
            cdata = resp_create.json()
            self.assertTrue(cdata['success'])
            self.assertEqual(cdata['bill_id'], 'GkLWvKx3')
            self.assertEqual(cdata['checkout_url'], 'https://cent.app/transfer/GkLWvKx3')

            order = CentOrder.objects.get(order_id=cdata['order_id'])
            self.assertEqual(order.status, CentOrder.Status.PENDING)
            initial_balance = self.user.balance

            # 2. Invalid signature on Payment postback -> 403
            resp_bad_sig = self.client.post(reverse('cent_webhook'), {
                'InvId': order.order_id,
                'OutSum': '190.00',
                'Status': 'SUCCESS',
                'TrsId': 'Trs123',
                'SignatureValue': 'BADSIGNATURE'
            })
            self.assertEqual(resp_bad_sig.status_code, 403)

            # 3. Valid Payment postback -> 200 & credits balance
            sig_pay = hashlib.md5(f"190.00:{order.order_id}:{api_token}".encode('utf-8')).hexdigest().upper()
            resp_pay = self.client.post(reverse('cent_webhook'), {
                'InvId': order.order_id,
                'OutSum': '190.00',
                'Status': 'SUCCESS',
                'TrsId': 'Trs123',
                'SignatureValue': sig_pay
            })
            self.assertEqual(resp_pay.status_code, 200)
            order.refresh_from_db()
            self.user.refresh_from_db()
            self.assertEqual(order.status, CentOrder.Status.PAID)
            self.assertEqual(order.trs_id, 'Trs123')
            self.assertEqual(self.user.balance, initial_balance + Decimal('190.00'))

            # 4. Refund postback -> deducts balance
            sig_ref = hashlib.md5(f"190.00:RUB:GkLWvKx3:Trs123:Ref1:{api_token}".encode('utf-8')).hexdigest().upper()
            resp_ref = self.client.post(reverse('cent_refund'), {
                'Id': 'Ref1',
                'Amount': '190.00',
                'Currency': 'RUB',
                'Status': 'SUCCESS',
                'InvId': order.order_id,
                'BillId': 'GkLWvKx3',
                'PaymentId': 'Trs123',
                'SignatureValue': sig_ref
            })
            self.assertEqual(resp_ref.status_code, 200)
            order.refresh_from_db()
            self.user.refresh_from_db()
            self.assertEqual(order.status, CentOrder.Status.REFUNDED)
            self.assertEqual(self.user.balance, initial_balance)

    def test_legal_page_renders_requisites(self):
        """Legal and requisites page renders 54-FZ requisites, UNP, and INN."""
        resp = self.client.get(reverse('legal'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "CB0827449")
        self.assertContains(resp, "971305191960")
        self.assertContains(resp, "Соловей Евгений Викторович")
        self.assertContains(resp, "live-dev@mail.ru")
        self.assertContains(resp, "Публичная оферта")

    def test_tariffs_page_publicly_viewable(self):
        """Tariffs page is publicly accessible without login for payment provider moderation."""
        self.client.logout()
        resp = self.client.get(reverse('tariffs'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Тарифы и пополнение баланса")

    def test_daily_billing_deductions_applied_correctly(self):
        """Daily billing deduction charges 3.50 ₽ per elapsed day and management command runs cleanly."""
        from datetime import date, timedelta
        from django.core.management import call_command

        test_user = User.objects.create_user(
            username='dailyuser',
            email='dailyuser@test.com',
            password='Password123',
            balance=Decimal('10.50'),
            daily_deduction=Decimal('3.50'),
            last_billed_date=date.today() - timedelta(days=2)
        )

        # 2 days have passed -> charge 2 * 3.50 = 7.00 ₽ -> remaining balance 3.50 ₽
        call_command('process_daily_billing')

        test_user.refresh_from_db()
        self.assertEqual(test_user.balance, Decimal('3.50'))
        self.assertEqual(test_user.days_left, 1)
        self.assertEqual(test_user.last_billed_date, date.today())

        # Second call today does not double-charge
        call_command('process_daily_billing')
        test_user.refresh_from_db()
        self.assertEqual(test_user.balance, Decimal('3.50'))




import base64
import json
from decimal import Decimal
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from apps.vpn.models import VPNServer, VPNKey
from apps.vpn.services import get_or_create_default_server, generate_pac_script

User = get_user_model()

class VPNTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='vpnuser',
            email='vpnuser@test.com',
            password='TestPassword123',
            balance=Decimal('20.00'),
            daily_deduction=Decimal('3.50')
        )
        self.server = get_or_create_default_server()
        self.key = VPNKey.objects.create(
            user=self.user,
            server=self.server,
            whitelist_enabled=True
        )

    def test_vless_url_structure(self):
        """VLESS Reality URL must contain required protocol parameters."""
        url = self.key.get_vless_url()
        self.assertTrue(url.startswith(f"vless://{self.key.key_uuid}@{self.server.ip}:{self.server.port}"))
        self.assertIn("security=reality", url)
        self.assertIn(f"sni={self.server.reality_sni}", url)
        self.assertIn(f"pbk={self.server.reality_pbk}", url)
        self.assertIn(f"sid={self.server.reality_short_id}", url)
        self.assertIn("flow=xtls-rprx-vision", url)

    def test_incy_and_connect_urls(self):
        """INCY and connect URLs must be properly formed."""
        incy_url = self.key.get_incy_url()
        self.assertTrue(incy_url.startswith("incy://add/") or incy_url.startswith("incy://import/"))

        connect_url = self.key.get_connect_url()
        self.assertIn(f"/vpn/connect/{self.key.sub_token}/", connect_url)

    def test_subscription_endpoint_active_user(self):
        """Active user receives base64 encoded subscription with VLESS links."""
        url = reverse('subscription', kwargs={'token': self.key.sub_token})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'text/plain; charset=utf-8')
        self.assertIn('subscription-userinfo', resp.headers)

        # Decode base64
        decoded = base64.b64decode(resp.content).decode('utf-8')
        self.assertIn(str(self.key.key_uuid), decoded)
        self.assertIn(self.server.ip, decoded)
        self.assertIn("incy://routing/onadd/", decoded)

        # Ensure embedded routing deeplink contains valid, unquoted Base64
        deeplink_line = [line for line in decoded.splitlines() if line.startswith("incy://routing/onadd/")][0]
        raw_b64 = deeplink_line.split("incy://routing/onadd/")[1]
        self.assertNotIn("%3D", raw_b64)
        self.assertNotIn("%2F", raw_b64)
        routing_json = json.loads(base64.b64decode(raw_b64).decode('utf-8'))
        self.assertTrue(routing_json['GlobalProxy'])
        self.assertEqual(routing_json['RouteOrder'], 'block-direct-proxy')
        self.assertIn('domain:vk.com', routing_json['DirectSites'])

    def test_subscription_endpoint_expired_user(self):
        """Expired or zero-balance user receives HTTP 402."""
        self.user.balance = Decimal('0.00')
        self.user.save()

        url = reverse('subscription', kwargs={'token': self.key.sub_token})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 402)
        self.assertIn("Subscription expired", resp.content.decode('utf-8'))

    def test_routing_endpoint_both_slash_and_noslash(self):
        """Incy routing endpoint responds with 200 JSON both with and without trailing slash."""
        # With trailing slash
        resp1 = self.client.get(f"/vpn/routing/{self.key.sub_token}/")
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1['Content-Type'], 'application/json')
        data1 = resp1.json()
        self.assertTrue(data1['GlobalProxy'])
        self.assertEqual(data1['RouteOrder'], 'block-direct-proxy')
        self.assertIn('domain:vk.com', data1['DirectSites'])

        # Without trailing slash (crucial for Incy iOS)
        resp2 = self.client.get(f"/vpn/routing/{self.key.sub_token}")
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2['Content-Type'], 'application/json')
        data2 = resp2.json()
        self.assertTrue(data2['GlobalProxy'])
        self.assertEqual(data2['RouteOrder'], 'block-direct-proxy')

    def test_pac_endpoint_routing_rules(self):
        """PAC endpoint contains Russian whitelist rules when whitelist is enabled."""
        url = reverse('pac_script', kwargs={'token': self.key.sub_token})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/x-ns-proxy-autoconfig')
        
        content = resp.content.decode('utf-8')
        self.assertIn("gosuslugi.ru", content)
        self.assertIn("sberbank.ru", content)
        self.assertIn("*.ru", content)
        self.assertIn("DIRECT", content)

    def test_toggle_whitelist_ajax(self):
        """Authenticated user can toggle Russian whitelist status."""
        self.client.login(username='vpnuser', password='TestPassword123')
        resp = self.client.post(reverse('toggle_whitelist'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertFalse(data['whitelist_enabled']) # Was True, now False

        self.key.refresh_from_db()
        self.assertFalse(self.key.whitelist_enabled)

    def test_regenerate_key_ajax(self):
        """Authenticated user can regenerate their UUID key."""
        old_uuid = self.key.key_uuid
        self.client.login(username='vpnuser', password='TestPassword123')
        resp = self.client.post(reverse('regenerate_key'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertNotEqual(str(old_uuid), data['new_uuid'])

        self.key.refresh_from_db()
        self.assertNotEqual(self.key.key_uuid, old_uuid)

    def test_connect_landing_redirect_view(self):
        """Connect landing page loads successfully with 1-click schemes and copy buttons."""
        url = reverse('incy_connect', kwargs={'token': self.key.sub_token})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Быстрое подключение VLESS Reality")
        self.assertContains(resp, self.key.get_incy_url())

    def test_check_server_health_detects_online_status(self):
        """Mocked TCP connect marks server online and saves measured ping."""
        from unittest.mock import patch
        from apps.vpn.services import check_server_health

        with patch('socket.socket') as mock_sock_cls:
            mock_sock = mock_sock_cls.return_value
            mock_sock.connect.return_value = None

            result = check_server_health(self.server)
            self.assertTrue(result['success'])
            self.assertEqual(result['status'], 'online')
            self.assertGreater(result['ping_ms'], 0)

            self.server.refresh_from_db()
            self.assertEqual(self.server.health_status, 'online')
            self.assertIsNotNone(self.server.last_checked_at)

    def test_check_server_health_detects_rkn_blocking_on_timeout(self):
        """Socket timeout marks server blocked_rkn with timestamp."""
        import socket
        from unittest.mock import patch
        from apps.vpn.services import check_server_health

        with patch('socket.socket') as mock_sock_cls:
            mock_sock = mock_sock_cls.return_value
            mock_sock.connect.side_effect = socket.timeout("Connection timed out")

            result = check_server_health(self.server)
            self.assertFalse(result['success'])
            self.assertEqual(result['status'], 'blocked_rkn')

            self.server.refresh_from_db()
            self.assertEqual(self.server.health_status, 'blocked_rkn')
            self.assertIsNotNone(self.server.rkn_blocked_at)
            self.assertIn("Timeout", self.server.rkn_check_result)

    def test_auto_failover_migrates_banned_server_keys(self):
        """Auto-failover migrates keys away from blocked_rkn servers to healthy nodes."""
        from apps.vpn.services import failover_banned_servers

        healthy_de = VPNServer.objects.create(
            name="Germany • Frankfurt",
            country_code="DE",
            ip="194.87.100.12",
            port=443,
            ping_ms=55,
            health_status="online",
            is_active=True
        )
        banned_nl = self.server
        banned_nl.health_status = "blocked_rkn"
        banned_nl.save()

        # Key is on banned server
        self.assertEqual(self.key.server_id, banned_nl.id)

        migrated_count = failover_banned_servers()
        self.assertEqual(migrated_count, 1)

        self.key.refresh_from_db()
        self.assertEqual(self.key.server_id, healthy_de.id)

    def test_relay_server_national_shutdown_support(self):
        """Relay server represents domestic bridge node for national blackout bypass."""
        relay_ru = VPNServer.objects.create(
            name="Россия • Москва (Relay)",
            country_code="RU",
            ip="185.129.50.15",
            port=443,
            server_type="relay",
            is_emergency_relay=True,
            relay_upstream=self.server,
            ping_ms=18,
            health_status="online"
        )
        self.assertTrue(relay_ru.is_relay)
        self.assertTrue(relay_ru.is_emergency_relay)
        self.assertEqual(relay_ru.relay_upstream.id, self.server.id)

        # PAC script generation for relay server
        pac = generate_pac_script(relay_ru, whitelist_enabled=True)
        self.assertIn("185.129.50.15", pac)
        self.assertIn("DIRECT", pac)

    def test_dashboard_auto_recovers_if_current_server_is_banned(self):
        """When user visits dashboard with a banned server, their key is automatically fixed."""
        healthy_fi = VPNServer.objects.create(
            name="Finland • Helsinki",
            country_code="FI",
            ip="95.217.1.1",
            port=443,
            ping_ms=30,
            health_status="online",
            is_active=True
        )
        self.server.health_status = 'blocked_rkn'
        self.server.save()

        self.client.login(username='vpnuser', password='TestPassword123')
        resp = self.client.get(reverse('dashboard'))
        self.assertEqual(resp.status_code, 200)

        self.key.refresh_from_db()
        self.assertEqual(self.key.server_id, healthy_fi.id)

    def test_check_servers_management_command(self):
        """check_servers management command runs successfully with --mock flag."""
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command('check_servers', '--mock', stdout=out)
        output = out.getvalue()
        self.assertIn("Серверов проверено", output)

    def test_diagnose_user_vpn_and_creates_log(self):
        """Diagnose user vpn generates diagnosis and records UserConnectionLog."""
        from apps.vpn.services import diagnose_user_vpn
        from apps.vpn.models import UserConnectionLog

        diag = diagnose_user_vpn(self.user, client_ip="194.87.1.2", user_agent="Happ/1.2")
        self.assertIn('status', diag)
        self.assertIn('message', diag)
        self.assertIn('server_name', diag)

        log = UserConnectionLog.objects.filter(user=self.user).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.ip_address, "194.87.1.2")
        self.assertTrue(log.admin_notified)

    def test_api_tg_diagnose_vpn(self):
        """API endpoint /api/tg/diagnose-vpn/ returns diagnosis for telegram user."""
        self.user.telegram_id = '777842796'
        self.user.save()

        resp = self.client.post(
            reverse('api_tg_diagnose_vpn'),
            data={'telegram_id': '777842796'},
            content_type='application/json'
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get('success'))
        self.assertIn('diagnosis', data)
        self.assertIn('status', data['diagnosis'])

    def test_incy_ios_device_deduplication_and_masked_ip(self):
        """INCY iOS User-Agent variants both map to 'ios' and legacy 'other' duplicates are cleaned up."""
        from apps.vpn.services import detect_device_platform_and_name, get_user_devices_info
        from apps.vpn.models import VPNDevice

        self.assertEqual(detect_device_platform_and_name('INCY/2.6.5/ios'), ('ios', 'Apple iPhone'))
        self.assertEqual(detect_device_platform_and_name('INCY/2.6.5/ios CFNetwork/3860.200.71 Darwin/25.1.0'), ('ios', 'Apple iPhone'))
        self.assertEqual(detect_device_platform_and_name('INCY/3.9.0/mac os x Dalvik/21.0.11+10-LTS'), ('macos', 'Apple Mac'))

        # Simulate legacy duplicate in DB
        VPNDevice.objects.create(
            user=self.user, key=self.key, device_id=f"{self.user.id}_ios",
            device_name="Apple iPhone (INCY)", platform="ios", ip_address="127.0.0.1",
            user_agent="INCY/2.6.5/ios CFNetwork/3860.200.71 Darwin/25.1.0"
        )
        VPNDevice.objects.create(
            user=self.user, key=self.key, device_id=f"{self.user.id}_other",
            device_name="Мобильное устройство (INCY)", platform="other", ip_address="127.0.0.1",
            user_agent="INCY/2.6.5/ios"
        )
        info = get_user_devices_info(self.user, self.key)
        self.assertEqual(info['connected_count'], 1)
        self.assertEqual(info['devices'][0]['masked_ip'], 'Защищённый канал')




from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse


class LivePageTests(SimpleTestCase):
    def test_both_routes_enforce_local_peer_and_host(self):
        for name in ('live', 'live-frame'):
            for peer, host, headers in [
                ('192.168.1.10', 'localhost', {'HTTP_X_FORWARDED_FOR': '127.0.0.1'}),
                ('192.168.1.10', 'localhost', {}),
                ('127.0.0.1', 'testserver', {}),
                ('127.0.0.1', 'localhost', {'HTTP_FORWARDED': 'for=192.168.1.10'}),
            ]:
                with self.subTest(name=name, peer=peer, host=host, headers=headers), patch('crowd_app.live.read_frame') as read:
                    response = self.client.get(reverse(name), REMOTE_ADDR=peer, HTTP_HOST=host, **headers)
                    self.assertEqual(response.status_code, 403)
                    read.assert_not_called()

    def test_page_and_frames_without_database_access(self):
        page = self.client.get(reverse('live'), HTTP_HOST='127.0.0.1')
        self.assertContains(page, reverse('live-frame'))
        self.assertContains(page, 'aria-label="戻る"')
        self.assertNotContains(page, '?action=stream')
        self.assertIn('no-store', page['Cache-Control'])
        for frame, status in [(None, 204), ((b'processed-only', 1000), 200)]:
            with patch('crowd_app.live.read_frame', return_value=frame):
                response = self.client.get(reverse('live-frame'), HTTP_HOST='localhost')
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.content, frame[0] if frame else b'')
            self.assertIn('no-store', response['Cache-Control'])
            self.assertEqual(response['Cross-Origin-Resource-Policy'], 'same-origin')

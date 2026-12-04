from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from .models import LocationMaster


class LivePageTests(TestCase):
    def test_remote_students_receive_only_the_selected_relay(self):
        first = LocationMaster.objects.create(name='East', capacity=10)
        second = LocationMaster.objects.create(name='West', capacity=20)
        page = self.client.get(reverse('live'), {'location': second.pk}, REMOTE_ADDR='192.168.1.20')
        self.assertContains(page, f'data-frame-url="/live/frame/?location={second.pk}"')
        self.assertNotContains(page, '?action=stream')
        with patch('crowd_app.live.read_frame', side_effect=[(b'mosaic', 1000), None]) as read:
            for location, status in [(first, 200), (second, 204)]:
                response = self.client.get(reverse('live-frame'), {'location': location.pk})
                self.assertEqual(response.status_code, status)
                read.assert_called_with(location.pk)
                self.assertIn('no-store', response['Cache-Control'])
                self.assertEqual(response['Cross-Origin-Resource-Policy'], 'same-origin')
            self.assertEqual(self.client.get(reverse('live-frame'), {'location': '99999'}).status_code, 404)
            self.assertEqual(read.call_count, 2)

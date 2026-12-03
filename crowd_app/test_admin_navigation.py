from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import CameraInfo, DeviceInfo, LocationMaster


class AdminNavigationTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.admin = get_user_model().objects.create_superuser('camera-admin')
        self.client.force_login(self.admin)
        self.index = reverse('admin:index')
        self.list_url = reverse('admin:crowd_app_camerainfo_changelist')
        self.add = reverse('admin:crowd_app_camerainfo_add')
        self.form = dict(camera_id='cam-1', name='確認カメラ', camera_type=2,
                         location=LocationMaster.objects.create(name='試験室', capacity=40).pk,
                         device=DeviceInfo.objects.create(name='試験PC').pk,
                         installed_at_0='2026-12-03', installed_at_1='09:00')

    def themed(self, url):
        response = self.client.get(url)
        self.assertContains(response, 'crowd_app/admin-design.css', count=1)
        self.assertNotContains(response, 'id="nav-sidebar"')
        self.assertContains(response, f'href="{self.index}">← 管理トップへ戻る')
        return response

    def test_camera_journey(self):
        index = self.client.get(self.index)
        self.assertContains(index, f'href="{self.list_url}"')
        self.assertContains(index, f'href="{self.add}"')
        self.assertContains(self.themed(self.list_url), self.add)
        form = self.themed(self.add)
        for field in ('device', 'location'):
            for action in ('add', 'change'):
                self.assertContains(form, f'id="{action}_id_{field}"')
        self.assertEqual(self.client.post(self.add, self.form).status_code, 403)
        token = self.client.cookies['csrftoken'].value
        invalid = self.client.post(self.add, {'csrfmiddlewaretoken': token})
        self.assertContains(invalid, 'class="errorlist"')
        self.assertContains(invalid, 'crowd_app/admin-design.css')
        self.assertFalse(CameraInfo.objects.exists())
        payload = dict(self.form, csrfmiddlewaretoken=token)
        saved = self.client.post(self.add, {**payload, '_save': '1'}, follow=True)
        self.assertEqual(saved.redirect_chain, [(self.list_url, 302)])
        self.assertContains(saved, 'class="success"')
        edit = reverse('admin:crowd_app_camerainfo_change', args=['cam-1'])
        self.assertContains(saved, edit)
        self.themed(edit)
        self.assertRedirects(self.client.post(edit, {**payload, 'name': '変更後', '_continue': '1'}), edit)
        self.assertEqual(CameraInfo.objects.get().name, '変更後')
        self.assertRedirects(self.client.post(edit, {**payload, '_addanother': '1'}), self.add)

    def test_shared_theme_and_popup_permissions(self):
        for model in ('locationmaster', 'deviceinfo'):
            for action in ('add', 'changelist'):
                self.themed(reverse(f'admin:crowd_app_{model}_{action}'))
        popup = self.client.get(reverse('admin:crowd_app_locationmaster_add'), {'_popup': '1'})
        self.assertContains(popup, 'name="_popup"')
        self.assertNotContains(popup, '管理トップへ戻る')
        self.client.force_login(get_user_model().objects.create_user('viewer', is_staff=True))
        self.assertEqual(self.client.get(self.add).status_code, 403)

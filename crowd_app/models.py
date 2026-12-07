from django.core.validators import MinValueValidator
from django.db import models
from .calculations import calculate_crowd_rate


# 1. 管理者情報テーブル (admin_info)
class AdminInfo(models.Model):
    admin_id = models.AutoField(primary_key=True, verbose_name="管理者ID")
    username = models.CharField(max_length=150, unique=True, verbose_name="ユーザー名")
    password = models.CharField(max_length=128, verbose_name="パスワード")
    
    ROLE_CHOICES = (
        (0, '管理者'),
        (1, '共同研究者'),
    )
    role = models.IntegerField(choices=ROLE_CHOICES, verbose_name="管理者区分")

    class Meta:
        db_table = 'admin_info'
        verbose_name = '管理者情報'

    def __str__(self):
        return self.username


# 2. 場所マスターテーブル (location_master)
class LocationMaster(models.Model):
    location_id = models.AutoField(primary_key=True, verbose_name="場所ID")
    name = models.CharField(max_length=100, verbose_name="場所名")
    capacity = models.IntegerField(verbose_name="最大定員")

    class Meta:
        db_table = 'location_master'
        verbose_name = '場所マスター'

    def __str__(self):
        return f"{self.name} (定員: {self.capacity}名)"


# 3. 端末情報テーブル (device_info)
class DeviceInfo(models.Model):
    device_id = models.AutoField(primary_key=True, verbose_name="端末ID")
    name = models.CharField(max_length=100, verbose_name="端末名")
    cpu_usage = models.FloatField(null=True, editable=False, verbose_name="CPU使用率(%)")
    storage_usage = models.FloatField(null=True, editable=False, verbose_name="ストレージ使用率(%)")
    
    NETWORK_CHOICES = (
        (0, '接続'),
        (1, '切断'),
    )
    network_status = models.IntegerField(choices=NETWORK_CHOICES, null=True, editable=False, verbose_name="ネットワーク状態")
    checked_at = models.DateTimeField(null=True, editable=False, verbose_name="確認日時")

    class Meta:
        db_table = 'device_info'
        verbose_name = '端末情報'

    def __str__(self):
        return self.name


# 4. カメラ情報テーブル (camera_info)
class CameraInfo(models.Model):
    camera_id = models.CharField(max_length=50, primary_key=True, verbose_name="カメラID")
    location = models.ForeignKey(
        LocationMaster, on_delete=models.CASCADE, db_column='location_id', verbose_name="場所ID"
    )
    device = models.ForeignKey(
        DeviceInfo, on_delete=models.CASCADE, db_column='device_id', verbose_name="端末ID"
    )
    name = models.CharField(max_length=100, verbose_name="カメラ名")
    
    TYPE_CHOICES = (
        (0, 'Raspberry Pi Camera'),
        (1, 'USB Webcam'),
        (2, 'IP Camera / RTSP'),
        (3, 'Video File (Test)'),
    )
    camera_type = models.IntegerField(choices=TYPE_CHOICES, verbose_name="カメラ種類")
    
    STATUS_CHOICES = (
        (0, '正常'),
        (1, '異常'),
        (2, '不通'),
    )
    status = models.IntegerField(choices=STATUS_CHOICES, null=True, editable=False, verbose_name="稼働状態")
    installed_at = models.DateTimeField(verbose_name="設置日時")

    class Meta:
        db_table = 'camera_info'
        verbose_name = 'カメラ情報'

    def __str__(self):
        return f"{self.name} [{self.get_camera_type_display()}]"


# 5. 混雑状況記録テーブル (crowd_log)
class CrowdLog(models.Model):
    SOURCE_CHOICES = (
        ('unknown', '未確認'),
        ('camera', 'カメラ実測'),
        ('dummy', 'ダミー'),
    )
    log_id = models.AutoField(primary_key=True, verbose_name="記録ID")
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default='unknown', editable=False,
                              db_index=True, verbose_name='記録元')
    location = models.ForeignKey(
        LocationMaster, on_delete=models.CASCADE, db_column='location_id', verbose_name="場所ID"
    )
    user_count = models.IntegerField(
        verbose_name="利用者数",
        validators=[MinValueValidator(0, message="利用者人数は0以上で入力してください。")],
    )
    crowd_rate = models.FloatField(verbose_name="混雑率(%)", null=True, blank=True, editable=False)
    recorded_at = models.DateTimeField(verbose_name="記録日時")

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and not update_fields:
            return
        previous = None
        if not self._state.adding:
            previous = type(self).objects.using(kwargs.get('using') or self._state.db).filter(
                pk=self.pk,
            ).values('user_count', 'location_id', 'crowd_rate').first()
        changes_inputs = previous is None or (
            (update_fields is None or 'user_count' in update_fields)
            and previous['user_count'] != self.user_count
        ) or (
            (update_fields is None or 'location' in update_fields or 'location_id' in update_fields)
            and previous['location_id'] != self.location_id
        )
        if changes_inputs:
            count = self.user_count if update_fields is None or previous is None or 'user_count' in update_fields else previous['user_count']
            location_id = self.location_id if update_fields is None or previous is None or {'location', 'location_id'} & set(update_fields) else previous['location_id']
            capacity = LocationMaster.objects.using(kwargs.get('using') or self._state.db).values_list('capacity', flat=True).get(pk=location_id)
            rate = calculate_crowd_rate(count, capacity)
            self.crowd_rate = float(rate) if rate is not None else None
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'crowd_rate'}
        elif previous is not None:
            self.crowd_rate = previous['crowd_rate']
        super().save(*args, **kwargs)

    class Meta:
        db_table = 'crowd_log'
        verbose_name = '混雑状況記録'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(user_count__gte=0),
                name='crowd_log_user_count_nonnegative',
            ),
        ]


# 6. 混雑予測情報テーブル (crowd_prediction)
class PredictionRun(models.Model):
    location = models.ForeignKey(LocationMaster, on_delete=models.CASCADE)
    run_key = models.CharField(max_length=100)
    generated_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['location', 'run_key'], name='unique_location_prediction_run')]


class CrowdPrediction(models.Model):
    prediction_id = models.AutoField(primary_key=True, verbose_name="予測ID")
    location = models.ForeignKey(
        LocationMaster, on_delete=models.CASCADE, db_column='location_id', verbose_name="場所ID"
    )
    expected_count = models.DecimalField(max_digits=12, decimal_places=1, verbose_name="予測利用者数")
    predicted_at = models.DateTimeField(verbose_name="予測対象の開始日時")
    run = models.ForeignKey(PredictionRun, null=True, editable=False, on_delete=models.CASCADE)

    class Meta:
        db_table = 'crowd_prediction'
        constraints = [models.UniqueConstraint(fields=['run', 'predicted_at'], name='unique_prediction_run_target')]
        verbose_name = '混雑予測情報'


# 7. 週間集計ログテーブル (weekly_summary_log)
class WeeklySummaryLog(models.Model):
    weekly_log_id = models.AutoField(primary_key=True, verbose_name="週間集計ID")
    location = models.ForeignKey(
        LocationMaster, on_delete=models.CASCADE, db_column='location_id', verbose_name="場所ID"
    )
    start_at = models.DateTimeField(verbose_name="集計開始日時")
    end_at = models.DateTimeField(verbose_name="集計終了日時")
    avg_count = models.FloatField(verbose_name="平均利用者数")
    max_count = models.IntegerField(verbose_name="最大利用者数")
    executed_at = models.DateTimeField(verbose_name="集計実行日時")

    class Meta:
        db_table = 'weekly_summary_log'
        verbose_name = '週間集計ログ'


# 8. 曜日別集計ログテーブル (day_of_week_summary_log)
class DayOfWeekSummaryLog(models.Model):
    dow_log_id = models.AutoField(primary_key=True, verbose_name="曜日集計ID")
    location = models.ForeignKey(
        LocationMaster, on_delete=models.CASCADE, db_column='location_id', verbose_name="場所ID"
    )
    summary_month = models.DateTimeField(verbose_name="集計対象月")
    
    DOW_CHOICES = (
        (0, '日曜日'), (1, '月曜日'), (2, '火曜日'), 
        (3, '水曜日'), (4, '木曜日'), (5, '金曜日'), (6, '土曜日'),
    )
    day_of_week = models.IntegerField(choices=DOW_CHOICES, verbose_name="曜日")
    avg_count = models.FloatField(verbose_name="平均利用者数")
    executed_at = models.DateTimeField(verbose_name="集計実行日時")

    class Meta:
        db_table = 'day_of_week_summary_log'
        verbose_name = '曜日別集計ログ'


# 9. 月次レポートテーブル (monthly_report)
class MonthlyReport(models.Model):
    report_id = models.AutoField(primary_key=True, verbose_name="レポートID")
    location = models.ForeignKey(
        LocationMaster, on_delete=models.CASCADE, db_column='location_id', verbose_name="場所ID"
    )
    admin = models.ForeignKey(
        AdminInfo, on_delete=models.CASCADE, db_column='admin_id', verbose_name="管理者ID", null=True, blank=True
    )
    summary_month = models.DateTimeField(verbose_name="集計対象月")
    avg_utilization = models.FloatField(verbose_name="平均利用率(%)", null=True)
    report_month = models.DateField(null=True, editable=False)
    daily_averages = models.JSONField(null=True, editable=False)
    generated_at = models.DateTimeField(null=True, editable=False)
    generated_by = models.ForeignKey('auth.User', null=True, editable=False, on_delete=models.SET_NULL)
    max_users = models.IntegerField(verbose_name="最大利用者数")
    total_creations = models.IntegerField(default=1, verbose_name="総作成回数")

    class Meta:
        db_table = 'monthly_report'
        constraints = [models.UniqueConstraint(fields=['location', 'report_month'], name='unique_saved_monthly_report')]
        verbose_name = '月次レポート'


class ForecastSummary(models.Model):
    fingerprint = models.CharField(max_length=64, primary_key=True)
    target_date = models.DateField(db_index=True)
    choices = models.JSONField()
    result = models.TextField(default='')
    available_at = models.DateTimeField(db_index=True)


class DeviceReport(models.Model):
    device = models.OneToOneField(DeviceInfo, primary_key=True, related_name='report', on_delete=models.CASCADE)
    reported_at = models.DateTimeField()
    cpu = models.FloatField(null=True)
    drive = models.CharField(max_length=8, blank=True)
    storage = models.FloatField(null=True)


class CameraReport(models.Model):
    camera = models.OneToOneField(CameraInfo, primary_key=True, related_name='report', on_delete=models.CASCADE)
    device = models.ForeignKey(DeviceInfo, on_delete=models.CASCADE)
    location = models.ForeignKey(LocationMaster, on_delete=models.CASCADE)
    started_at = models.DateTimeField()
    frame_at = models.DateTimeField(null=True)

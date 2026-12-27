"""Explicit illustrative catalog only; never fabricate visitors or business activity."""
NOTICE = 'این فضای آزمایشی خصوصی است. فقط خدمات، قیمت‌ها، ساعت کاری و همکار با برچسب نمونه آماده شده‌اند؛ مشتری، گفتگو، رزرو و فروش از پیش ساخته نداریم؛ با دکمهٔ «افزودن اطلاعات نمونه» می‌توانید نمونه‌های ساختگی بسازید. اطلاعات حداکثر ۲۴ ساعت قابل استفاده‌اند.'


def seed(store):
    store.update_settings({'salon_name': 'سالن آزمایشی شما', 'business_hours_confirmed': True,
                           'work_days': list(range(7)), 'opening_time': '09:00', 'closing_time': '20:00',
                           'booking_policy': 'رزرو آزمایشی است و تعهد واقعی ایجاد نمی‌کند. ثبت فقط پس از تأیید نهایی انجام می‌شود.'})
    for service_id, name, minutes, price in (
        ('haircut', 'کوتاهی و براشینگ نمونه', 60, 400000),
        ('hair_color', 'رنگ و لایت نمونه', 180, 1500000),
        ('nails', 'مانیکور نمونه', 90, 500000),
        ('facial', 'پاکسازی پوست نمونه', 60, 600000),
        ('makeup', 'میکاپ نمونه', 90, 1000000),
    ):
        store.upsert_service({'id': service_id, 'name': name, 'duration_minutes': minutes,
                              'price_toman': price, 'description': 'خدمت و قیمت صرفاً نمونه برای آزمایش سامانه است.'})
    store.upsert_staff({'id': 'demo-staff', 'name': 'همکار نمونه', 'role': 'پذیرش آزمایشی'})

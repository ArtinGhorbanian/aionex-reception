"""Operational handoff evidence, without sentiment inference or paid calls."""
import unittest

from salon.handoff import HANDOFF_NOTICE, detect_handoff


FALLBACK = "برای این سؤال، پاسخ دقیق و تأییدشده‌ای در راهنمای من نیست و نمی‌خواهم حدس بزنم."


def message(role, text, status="sent"):
    return {"role": role, "text": text, "delivery_status": status}


class HandoffTests(unittest.TestCase):
    def test_explicit_person_requests_have_short_literal_evidence(self):
        for text in ("/support", "پشتیبانی", "میخوام با مدیر حرف بزنم", "اپراتور میخوام", "منو به مدیر وصل کن", "با یه نفر واقعی صحبت کنم", "اگر میشه با مدیر صحبت کنم", "اگه امکانش هست به مدیر وصل کن"):
            with self.subTest(text=text):
                decision = detect_handoff(text)
                self.assertEqual(decision.reason, "customer_requested_human")
                self.assertLessEqual(len(decision.evidence), 180)

    def test_concrete_current_service_complaint(self):
        for text in ("کارتون افتضاح بود موهامو خراب کردین", "از خدماتتون شدیداً ناراضی هستم", "میخوام شکایت کنم", "پولمو پس بدید"):
            with self.subTest(text=text):
                self.assertEqual(detect_handoff(text).reason, "service_complaint")

    def test_strong_current_frustration_has_its_own_operational_reason(self):
        for text in ("از جوابتون واقعا عصبانیم", "این بات اعصابم رو خرد کرده"):
            with self.subTest(text=text):
                self.assertEqual(detect_handoff(text).reason, "strong_frustration")

    def test_single_feeling_or_negated_hypothetical_third_person_is_not_evidence(self):
        for text in ("ناراحت", "عصبانی", "خیلی عصبانیم", "اگر بخوام با مدیر صحبت کنم چطور؟", "نمیخوام با مدیر حرف بزنم", "به مدیر وصل نکن", "اگر رنگ مو خراب شد چی؟", "از خدماتتون ناراضی نیستم", "کارتون افتضاح نبود", "مشتریم از خدماتتون شدیدا ناراضی هست", "دوستم میخواد با مدیر صحبت کنه", "اگر از این بات خیلی عصبانی شدم چی؟"):
            with self.subTest(text=text):
                self.assertIsNone(detect_handoff(text))

    def test_negated_other_clause_does_not_hide_real_human_request(self):
        decision = detect_handoff("از خدماتتون ناراضی نیستم اما میخوام با مدیر صحبت کنم")
        self.assertEqual(decision.reason, "customer_requested_human")

    def test_past_or_negated_support_statements_do_not_request_a_new_handoff(self):
        for text in ("دیروز با مدیر صحبت کردم", "قبلاً با پشتیبان حرف زدم", "با مدیر صحبت نمی کنم",
                     "میخوام با مدیر حرف نزنم", "با مسئول صحبت نکنم بهتره", "با مدیر صحبت نکردم"):
            with self.subTest(text=text):
                self.assertIsNone(detect_handoff(text))
        self.assertEqual(detect_handoff("دیروز با مدیر حرف زدم اما الان به پشتیبان وصل کن").reason,
                         "customer_requested_human")

    def test_repeated_unrelated_feelings_do_not_imply_dissatisfaction_with_this_chat(self):
        history = [message("customer", "خیلی عصبانیم"), message("bot", "درباره خدمات چه کمکی کنم؟")]
        self.assertIsNone(detect_handoff("خیلی ناراحتم", history))

    def test_repeated_discontent_counts_current_only_once(self):
        current = "این جواب من نیست"
        self.assertIsNone(detect_handoff(current, [message("customer", current)]))
        history = [message("customer", "پاسخ شما کمک نکرد"), message("bot", "دربارهٔ خدمت بپرسید"), message("customer", current)]
        self.assertEqual(detect_handoff(current, history).reason, "repeated_unhelpful_exchange")

    def test_only_consecutive_delivered_fallbacks_trigger(self):
        for status in ("pending", "failed", "unknown"):
            self.assertIsNone(detect_handoff("باز سوال دارم", [message("bot", FALLBACK), message("bot", FALLBACK, status)]))
        history = [message("bot", FALLBACK), message("customer", "میشه بیشتر بگی؟"), message("bot", FALLBACK)]
        self.assertEqual(detect_handoff("", history).reason, "repeated_fallback")
        history.append(message("bot", "ساعت کاری از ۹ تا ۲۰ است."))
        self.assertIsNone(detect_handoff("", history))

    def test_only_sent_manager_intervention_resets_evidence(self):
        history = [message("bot", FALLBACK), message("manager", "پیگیری می‌کنم", "failed"), message("bot", FALLBACK)]
        self.assertEqual(detect_handoff("", history).reason, "repeated_fallback")
        history[1]["delivery_status"] = "sent"
        self.assertIsNone(detect_handoff("", history))

    def test_supported_urgent_topic_precedes_regular_handoff(self):
        result = detect_handoff("بعد رنگ نفسم بالا نمیاد", urgent_topic="urgent_allergic_reaction")
        self.assertEqual(result.reason, "urgent_service_concern")
        self.assertIn("نفسم", result.evidence)

    def test_notice_does_not_promise_staff_online_or_instant_reply(self):
        self.assertIn("تأخیر", HANDOFF_NOTICE)
        self.assertNotIn("آنلاین", HANDOFF_NOTICE)
        self.assertNotIn("بلافاصله", HANDOFF_NOTICE)


if __name__ == "__main__":
    unittest.main()

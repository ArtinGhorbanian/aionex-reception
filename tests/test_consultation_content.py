"""Validate the editorial content boundary, independent of the chat router."""
import re
from collections import Counter
import unittest
from urllib.parse import urlsplit

from salon.consultation_content import CONTENT_SCOPE, FAQ_BY_ID, FAQ_CARDS
from salon.knowledge import normalize


class ConsultationContentTests(unittest.TestCase):
    def test_cards_have_stable_unique_ids_and_concise_persian_copy(self):
        self.assertGreaterEqual(len(FAQ_CARDS), 12)
        self.assertLessEqual(len(FAQ_CARDS), 18)
        self.assertEqual(len(FAQ_BY_ID), len(FAQ_CARDS))
        self.assertEqual(CONTENT_SCOPE, "general_beauty_guidance")
        for card in FAQ_CARDS:
            with self.subTest(card=card["id"]):
                self.assertRegex(card["id"], r"^[a-z][a-z_]+$")
                self.assertTrue(card["title"])
                self.assertGreaterEqual(len(card["answer"]), 120)
                self.assertLessEqual(len(card["answer"]), 420)
                self.assertRegex(card["answer"], r"[آ-ی]")
                self.assertIn(card["severity"], {"general", "medical", "urgent"})

    def test_all_provenance_uses_specific_authoritative_primary_pages(self):
        for card in FAQ_CARDS:
            with self.subTest(card=card["id"]):
                self.assertTrue(card["sources"])
                for source in card["sources"]:
                    parts = urlsplit(source["url"])
                    self.assertEqual(parts.scheme, "https")
                    self.assertIn(parts.hostname, {"www.aad.org", "www.fda.gov", "www.nhs.uk"})
                    self.assertGreater(len(parts.path.strip("/")), 8)
                    self.assertTrue(source["name"])
                    self.assertFalse(parts.query)

    def test_keywords_are_normalized_topic_phrases_not_one_word_categories(self):
        forbidden = {"رنگ", "مو", "ناخن", "مژه", "پوست", "آسیب", "حساسیت", "خدمات", "سلام"}
        for card in FAQ_CARDS:
            with self.subTest(card=card["id"]):
                self.assertGreaterEqual(len(card["keywords"]), 4)
                self.assertEqual(len(set(card["keywords"])), len(card["keywords"]))
                for phrase in card["keywords"]:
                    self.assertEqual(phrase, normalize(phrase).lower())
                    self.assertGreaterEqual(len(phrase.split()), 2)
                    self.assertNotIn(phrase, forbidden)

    def test_general_cards_do_not_embed_live_salon_facts_or_prescriptions(self):
        for card in FAQ_CARDS:
            with self.subTest(card=card["id"]):
                answer = card["answer"]
                self.assertNotRegex(answer, r"[0-9۰-۹٠-٩]")
                for forbidden in ("تومان", "شماره تماس ما", "آدرس سالن", "تخفیف داریم", "انجام می‌دهیم", "آنتی بیوتیک", "کورتون", "اکسیدان", "میلی گرم", "میلی‌گرم"):
                    self.assertNotIn(forbidden, answer)
                self.assertNotIn("http", answer)

    def test_general_answers_help_without_guaranteeing_safety(self):
        damage = FAQ_BY_ID["hair_color_damage"]
        self.assertIn("خشکی", damage["answer"])
        self.assertIn("شکنندگی", damage["answer"])
        self.assertIn("بی‌ضرر نیست", damage["answer"])
        self.assertIn("دکلره", damage["followup"])
        keratin = FAQ_BY_ID["keratin_safety"]
        self.assertIn("بعضی", keratin["answer"])
        self.assertIn("فرمالدهید", keratin["answer"])
        self.assertIn("تهویه", keratin["answer"])

    def test_red_flags_refer_to_clinicians_and_do_not_delay_with_followups(self):
        for card_id in ("scalp_reaction", "nail_warning_signs", "urgent_allergic_reaction", "urgent_eye_symptoms"):
            card = FAQ_BY_ID[card_id]
            self.assertIn(card["severity"], {"medical", "urgent"})
            self.assertIsNone(card["followup"])
            self.assertRegex(card["answer"], r"پزشک|اورژانس")
        for card_id in ("urgent_allergic_reaction", "urgent_eye_symptoms"):
            self.assertIn("همین حالا", FAQ_BY_ID[card_id]["answer"])
            self.assertEqual(FAQ_BY_ID[card_id]["severity"], "urgent")

    def test_general_followups_ask_only_one_focused_question(self):
        for card in FAQ_CARDS:
            if card["severity"] == "general":
                self.assertIsInstance(card["followup"], str)
                self.assertEqual(card["followup"].count("؟"), 1)
                self.assertLessEqual(len(card["followup"]), 110)

    def test_source_summaries_remain_short_across_all_cards(self):
        # Conservative accounting: attribute the whole answer and original
        # follow-up question to every attached source, including shared pages.
        per_source = Counter()
        total = 0
        for card in FAQ_CARDS:
            words = len((card["answer"] + " " + (card["followup"] or "")).split())
            total += words
            for source in card["sources"]:
                per_source[source["url"]] += words
        self.assertLessEqual(total, 1200)
        self.assertGreaterEqual(len(per_source), 6)
        for url, count in per_source.items():
            with self.subTest(source=url):
                self.assertLessEqual(count, 200)


if __name__ == "__main__":
    unittest.main()

from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from salon.training import anonymize, prepare_dataset, submit_training, validate_example, validate_jsonl


def examples(count=16):
    return [{"reviewed": True, "sensitive_values": ["مریم رضایی"], "messages": [{"role": "user", "content": f"من مریم رضایی هستم. خدمت شماره {i} چه کاربردی دارد؟"}, {"role": "assistant", "content": "برای انتخاب خدمت لطفاً نتیجهٔ دلخواه را بگویید."}]} for i in range(count)]


class TrainingTests(unittest.TestCase):
    def test_redaction_catches_credentials_contacts_and_explicit_names(self):
        text = "مریم رضایی ۰۹۱۲۳۴۵۶۷۸۹ user@example.com @someone sk-AbCdEf1234567890"
        safe = anonymize(text, ["مریم رضایی"])
        for secret in ("مریم", "۰۹۱۲", "example.com", "@someone", "sk-"):
            self.assertNotIn(secret, safe)

    def test_requires_review(self):
        rows = examples()
        rows[0]["reviewed"] = False
        with tempfile.TemporaryDirectory() as temp, self.assertRaisesRegex(ValueError, "reviewed"):
            prepare_dataset(rows, temp)

    def test_does_not_teach_model_to_claim_completed_bookings(self):
        rows = examples()
        rows[0]["messages"][-1]["content"] = "نوبت شما ثبت شد."
        with tempfile.TemporaryDirectory() as temp, self.assertRaisesRegex(ValueError, "completed actions"):
            prepare_dataset(rows, temp)

    def test_invalid_order_and_structures_rejected(self):
        for item in ({"messages": ["bad", {}]}, {"messages": [{"role": "assistant", "content": "x"}, {"role": "user", "content": "y"}]}):
            self.assertTrue(validate_example(item))

    def test_export_is_deduplicated_anonymized_and_separate_eval(self):
        with tempfile.TemporaryDirectory() as temp:
            data = examples()
            result = prepare_dataset(data + [data[0]], temp)
            self.assertEqual(result["report"]["duplicates_removed"], 1)
            self.assertEqual(result["report"]["status"], "prepared_not_trained")
            train = Path(result["training_file"]).read_text(encoding="utf-8")
            valid = Path(result["validation_file"]).read_text(encoding="utf-8")
            self.assertNotIn("مریم رضایی", train + valid)
            self.assertFalse(set(train.splitlines()) & set(valid.splitlines()))
            self.assertTrue(validate_jsonl(result["training_file"])["valid"])
            self.assertTrue(validate_jsonl(result["validation_file"], min_examples=2)["valid"])
            first = json.loads(train.splitlines()[0])
            response = json.loads(first["messages"][-1]["content"])
            self.assertIn("answer", response)
            self.assertEqual(first["messages"][0]["role"], "system")

    def test_submit_cannot_run_without_explicit_flags(self):
        with self.assertRaisesRegex(ValueError, "consent"):
            submit_training({}, "missing.jsonl", model="some-model", reviewed_sha256="x")

    def test_submit_cannot_run_changed_unreviewed_export(self):
        with tempfile.TemporaryDirectory() as temp:
            result = prepare_dataset(examples(), temp)
            with self.assertRaisesRegex(ValueError, "changed"):
                submit_training({"openai_api_key": "test"}, result["training_file"], model="explicit-model", reviewed_sha256="wrong", confirm_paid=True, acknowledge_access=True)

    def test_offline_blocks_submission(self):
        with self.assertRaisesRegex(ValueError, "offline"):
            submit_training({"offline": True}, "missing.jsonl", model="x", reviewed_sha256="x", confirm_paid=True, acknowledge_access=True)


if __name__ == "__main__":
    unittest.main()

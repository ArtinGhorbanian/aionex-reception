"""Reviewed, anonymized training exports. No training happens during application startup.

CLI preparation is local. Submission is a separate explicit command and requires
an account that still has fine-tuning access; provider availability is not assumed.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from .assistant import POLICY, cfg
from .knowledge import normalize

ACCESS_NOTE = "OpenAI is winding down its fine-tuning platform. Access is unavailable to new users; existing-account eligibility must be verified before submission. No model has been trained by this application."


def anonymize(text: str, sensitive_values=()) -> str:
    result = str(text)
    for index, value in enumerate(sorted(set(str(v) for v in sensitive_values if str(v).strip()), key=len, reverse=True), 1):
        result = result.replace(value, f"[PRIVATE_{index}]")
    result = re.sub(r"sk-[A-Za-z0-9_-]{10,}", "[API_KEY]", result)
    result = re.sub(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b", "[BOT_TOKEN]", result)
    result = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[EMAIL]", result)
    result = re.sub(r"(?<!\w)@[A-Za-z0-9_]{3,}", "[USERNAME]", result)
    # Match both Persian and Arabic numerals without changing readable source text.
    digits = "0-9۰-۹٠-٩"
    result = re.sub(r"(?<![" + digits + r"])(?:\+?[" + digits + r"][\s()-]*){10,16}(?![" + digits + r"])", "[PHONE_OR_ID]", result)
    result = re.sub(r"https?://[^\s]+", "[URL]", result)
    # Known name fields can be reliably removed. Free narrative names require the
    # caller's sensitive_values and human review; never claim automatic perfection.
    result = re.sub(r"(?m)(نام و نام خانوادگی|نام مشتری|customer_name|full_name)\s*[:：]\s*[^\n،,]+", r"\1: [NAME]", result)
    return result


def validate_example(example: dict) -> list[str]:
    errors = []
    if not isinstance(example, dict):
        return ["example must be an object"]
    messages = example.get("messages")
    if not isinstance(messages, list) or len(messages) < 2:
        return ["messages must contain user and assistant turns"]
    expected = "user"
    start = 0
    if isinstance(messages[0], dict) and messages[0].get("role") in {"system", "developer"}:
        start = 1
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            errors.append(f"message {i}: object required")
            continue
        if set(message) - {"role", "content"}:
            errors.append(f"message {i}: only role and content supported in this exporter")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            errors.append(f"message {i}: non-empty text required")
        elif len(content) > 16000:
            errors.append(f"message {i}: content too long")
        if i >= start:
            if message.get("role") != expected:
                errors.append(f"message {i}: expected {expected}")
            expected = "assistant" if expected == "user" else "user"
    if not isinstance(messages[-1], dict) or messages[-1].get("role") != "assistant":
        errors.append("last turn must be assistant")
    if sum(len(m.get("content", "")) for m in messages if isinstance(m, dict) and isinstance(m.get("content"), str)) > 40000:
        errors.append("example exceeds export context budget")
    return errors


def prepare_dataset(examples: list[dict], output_dir, *, sensitive_values=(), validation_fraction=0.2) -> dict:
    if not isinstance(examples, list):
        raise ValueError("مجموعهٔ آموزش باید آرایه‌ای از مکالمه‌ها باشد.")
    if not 0.1 <= float(validation_fraction) <= 0.4:
        raise ValueError("سهم ارزیابی باید بین ۱۰ تا ۴۰ درصد باشد.")
    accepted, seen, errors = [], set(), []
    for index, example in enumerate(examples, 1):
        if not isinstance(example, dict) or example.get("reviewed") is not True:
            errors.append(f"example {index}: reviewed:true is required after human review")
            continue
        source_errors = validate_example({"messages": example.get("messages")})
        if source_errors:
            errors.extend(f"example {index}: {e}" for e in source_errors)
            continue
        cleaned = [{"role": "system", "content": POLICY}]
        private = list(sensitive_values) + list(example.get("sensitive_values", []))
        for message in example["messages"]:
            if message["role"] in {"system", "developer"}:
                continue  # only the server-authored policy becomes privileged
            content = anonymize(message["content"], private)
            if message["role"] == "assistant":
                # Match the live assistant's JSON contract even for reviewed
                # plain-text conversations supplied by the manager.
                try:
                    structured = json.loads(content)
                except json.JSONDecodeError:
                    structured = None
                if not (isinstance(structured, dict) and isinstance(structured.get("answer"), str) and isinstance(structured.get("source_ids"), list)):
                    structured = {"answer": content, "source_ids": []}
                if re.search(r"\d|[۰-۹٠-٩]|https?://|@|ثبت شد|رزرو شد|لغو شد|پرداخت شد|تخفیف|بیعانه|قیمت|تومان|شماره تماس|آدرس", structured["answer"]):
                    errors.append(f"example {index}: assistant targets must not invent variable business facts or claim completed actions; use separate deterministic application evaluation fixtures")
                content = json.dumps(structured, ensure_ascii=False)
            cleaned.append({"role": message["role"], "content": content})
        item = {"messages": cleaned}
        digest = sha256(json.dumps(item, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        accepted.append((digest, item))
    if errors:
        raise ValueError("\n".join(errors[:25]))
    if len(accepted) < 13:
        raise ValueError("حداقل ۱۳ مکالمهٔ یکتا و بازبینی‌شده لازم است تا حداقل ۱۰ نمونه برای آموزش و نمونه‌های مستقل برای ارزیابی باقی بماند.")
    accepted.sort(key=lambda x: x[0])
    validation_count = max(2, round(len(accepted) * validation_fraction))
    validation_count = min(validation_count, len(accepted) - 10)
    validation = [x[1] for x in accepted[:validation_count]]
    training = [x[1] for x in accepted[validation_count:]]
    directory = Path(output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    train_path, validation_path = directory / "training.jsonl", directory / "validation.jsonl"
    for path, rows in ((train_path, training), (validation_path, validation)):
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    report = {"status": "prepared_not_trained", "training_count": len(training), "validation_count": len(validation), "duplicates_removed": len(examples) - len(accepted), "training_sha256": sha256(train_path.read_bytes()).hexdigest(), "validation_sha256": sha256(validation_path.read_bytes()).hexdigest(), "availability_note": ACCESS_NOTE, "privacy_note": "Pattern-based redaction does not detect every name or sensitive fact. Review both exports before any upload.", "evaluation_required": ["long conversation role resistance", "retrieval source correctness", "abstention with missing facts", "booking confirmation and no duplicate writes", "private customer data isolation"]}
    (directory / "training_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"training_file": str(train_path), "validation_file": str(validation_path), "report": report}


def validate_jsonl(path, *, min_examples=10):
    rows, errors, fingerprints = [], [], set()
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            errors.append(f"line {line_number}: blank line")
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            errors.append(f"line {line_number}: invalid JSON")
            continue
        errors.extend(f"line {line_number}: {e}" for e in validate_example(row))
        fingerprint = sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if fingerprint in fingerprints:
            errors.append(f"line {line_number}: duplicate example")
        fingerprints.add(fingerprint)
        rows.append(row)
    if len(rows) < min_examples:
        errors.append(f"at least {min_examples} examples required")
    if errors:
        raise ValueError("\n".join(errors[:25]))
    return {"valid": True, "examples": len(rows), "sha256": sha256(Path(path).read_bytes()).hexdigest()}


def submit_training(config, training_file, *, model, validation_file=None, reviewed_sha256, confirm_paid=False, acknowledge_access=False, client=None):
    if not confirm_paid or not acknowledge_access:
        raise ValueError("Submission requires explicit paid-job consent and acknowledgement of restricted fine-tuning access. " + ACCESS_NOTE)
    if cfg(config, "offline", False):
        raise ValueError("Training submission is disabled in offline mode.")
    report = validate_jsonl(training_file)
    if reviewed_sha256 != report["sha256"]:
        raise ValueError("The training file changed or has not been explicitly reviewed; supply its exact SHA-256.")
    if not model or not cfg(config, "openai_api_key"):
        raise ValueError("An explicit eligible base model and the configured OpenAI key are required.")
    if validation_file:
        validate_jsonl(validation_file, min_examples=2)
    if client is None:
        from openai import OpenAI
        client = OpenAI(api_key=cfg(config, "openai_api_key"), base_url=cfg(config, "openai_base_url", "https://api.openai.com/v1"), timeout=60, max_retries=0)
    with open(training_file, "rb") as stream:
        training = client.files.create(file=stream, purpose="fine-tune")
    kwargs = {"model": model, "training_file": training.id, "method": {"type": "supervised"}, "suffix": "salon-receptionist"}
    if validation_file:
        with open(validation_file, "rb") as stream:
            validation = client.files.create(file=stream, purpose="fine-tune")
        kwargs["validation_file"] = validation.id
    job = client.fine_tuning.jobs.create(**kwargs)
    return {"job_id": job.id, "status": job.status, "fine_tuned_model": job.fine_tuned_model, "trained": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Local redaction and train/eval export; no upload")
    prepare.add_argument("input", help="JSON array of reviewed examples")
    prepare.add_argument("output")
    validate = commands.add_parser("validate")
    validate.add_argument("input")
    submit = commands.add_parser("submit", help="Explicit paid external operation, eligible accounts only")
    submit.add_argument("input")
    submit.add_argument("--validation")
    submit.add_argument("--model", required=True)
    submit.add_argument("--reviewed-sha256", required=True)
    submit.add_argument("--confirm-paid", action="store_true")
    submit.add_argument("--acknowledge-restricted-access", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare_dataset(json.loads(Path(args.input).read_text(encoding="utf-8-sig")), args.output)
    elif args.command == "validate":
        result = validate_jsonl(args.input)
    else:
        from .config import load_config
        result = submit_training(load_config(), args.input, model=args.model, validation_file=args.validation, reviewed_sha256=args.reviewed_sha256, confirm_paid=args.confirm_paid, acknowledge_access=args.acknowledge_restricted_access)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

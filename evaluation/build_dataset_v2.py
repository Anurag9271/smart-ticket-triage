import json
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATASETS = ROOT / "datasets"

inventory_path = DATASETS / "faq_inventory.json"
dataset_path = DATASETS / "retrieval_eval_v2_draft.json"

inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
records = json.loads(dataset_path.read_text(encoding="utf-8"))

faq_lookup = {faq["faq_id"]: faq for faq in inventory}

def normalize_question(question):
    return re.sub(r"\s+", " ", question).strip().rstrip("?")

def create_candidates(question):
    question = normalize_question(question)

    first = question + "?"

    if question.lower().startswith(("how", "why", "what", "when", "where", "which", "can", "does", "is", "will")):
        second = f"I need help with this NovaDesk issue: {question.lower()}?"
    else:
        second = f"Could you help me understand {question.lower()}?"

    return first, second

updated = 0
missing_faqs = []

for record in records:
    if record.get("ticket", "").strip():
        continue

    faq_ids = record.get("relevant_faq_ids", [])

    if not faq_ids:
        missing_faqs.append(record["id"])
        continue

    faq = faq_lookup.get(faq_ids[0])

    if faq is None:
        missing_faqs.append(record["id"])
        continue

    first, second = create_candidates(faq["question"])

    if record["query_type"] == "natural_language":
        record["ticket"] = first
    elif record["query_type"] == "challenging_paraphrase":
        record["ticket"] = second
    else:
        raise ValueError(
            f"Unknown query type: {record['query_type']}"
        )

    record["review_status"] = "pending"
    updated += 1

if missing_faqs:
    raise ValueError(
        f"Missing FAQ references: {missing_faqs}"
    )

backup = DATASETS / "retrieval_eval_v2_before_automation.json"

if backup.exists():
    raise FileExistsError(
        f"Backup already exists: {backup}"
    )

shutil.copy2(dataset_path, backup)

dataset_path.write_text(
    json.dumps(records, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print("\n--- AUTOMATED DATASET BUILDER ---")
print("New candidate queries generated:", updated)
print("Total records:", len(records))
print("Populated records:", sum(bool(r["ticket"].strip()) for r in records))
print("Empty records:", sum(not r["ticket"].strip() for r in records))
print("Backup:", backup)
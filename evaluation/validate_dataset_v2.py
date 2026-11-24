import json
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATASETS = ROOT / "datasets"

dataset_path = DATASETS / "retrieval_eval_v2_draft.json"
inventory_path = DATASETS / "faq_inventory.json"
report_path = DATASETS / "retrieval_eval_v2_quality_report.json"

records = json.loads(dataset_path.read_text(encoding="utf-8"))
inventory = json.loads(inventory_path.read_text(encoding="utf-8"))

faq_lookup = {faq["faq_id"]: faq for faq in inventory}


def normalize(text):
    return re.sub(r"\s+", " ", text.lower()).strip()


def similarity(a, b):
    return SequenceMatcher(
        None, normalize(a), normalize(b)
    ).ratio()


issues = []
warnings = []
coverage = Counter()
categories = Counter()
query_groups = defaultdict(list)

for record in records:
    record_id = record["id"]
    ticket = record.get("ticket", "")
    category = record.get("category")

    categories[category] += 1

    if not isinstance(ticket, str) or not ticket.strip():
        issues.append({
            "id": record_id,
            "issue": "empty_ticket"
        })
        continue

    normalized = normalize(ticket)
    query_groups[normalized].append(record_id)

    faq_ids = record.get("relevant_faq_ids", [])

    if not faq_ids:
        issues.append({
            "id": record_id,
            "issue": "missing_relevant_faq"
        })

    for faq_id in faq_ids:
        if faq_id not in faq_lookup:
            issues.append({
                "id": record_id,
                "issue": "invalid_faq_reference",
                "faq_id": faq_id
            })
            continue

        coverage[faq_id] += 1

    if record.get("answerable") is None:
        warnings.append({
            "id": record_id,
            "warning": "answerability_not_reviewed"
        })

    if record.get("requires_escalation") is None:
        warnings.append({
            "id": record_id,
            "warning": "escalation_not_reviewed"
        })

    if faq_ids and faq_ids[0] in faq_lookup:
        faq_question = faq_lookup[faq_ids[0]]["question"]
        score = similarity(ticket, faq_question)

        if score >= 0.80:
            warnings.append({
                "id": record_id,
                "warning": "too_similar_to_faq",
                "similarity": round(score, 3)
            })


for query, ids in query_groups.items():
    if len(ids) > 1:
        warnings.append({
            "warning": "duplicate_queries",
            "ids": ids
        })


missing_faqs = sorted(set(faq_lookup) - set(coverage))

for faq_id in missing_faqs:
    issues.append({
        "issue": "faq_not_covered",
        "faq_id": faq_id
    })


report = {
    "total_queries": len(records),
    "categories": dict(categories),
    "unique_faqs_covered": len(coverage),
    "missing_faqs": missing_faqs,
    "issue_count": len(issues),
    "warning_count": len(warnings),
    "issues": issues,
    "warnings": warnings
}

report_path.write_text(
    json.dumps(report, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

warning_types = Counter(
    warning["warning"] for warning in warnings
)

print("\n--- RAG DATASET QUALITY REPORT ---")
print("Total queries:", len(records))
print("Categories:", dict(categories))
print("Unique FAQs covered:", len(coverage))
print("Missing FAQs:", len(missing_faqs))
print("Structural issues:", len(issues))
print("Warnings:", len(warnings))

print("\nWarning breakdown:")
for warning, count in warning_types.items():
    print(f"  {warning}: {count}")

print("\nReport saved to:", report_path)
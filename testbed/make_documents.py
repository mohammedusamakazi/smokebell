"""Prepares a day's documents, the right answers and the clients who send them.

Runs inside DocChase's own simulator image, because it uses DocChase's synthetic document generator:

    python make_documents.py --count 160 --unusual-share 0.0 --out /work

DocChase ignores a client whose checklist is complete, so every client sends four documents and no more.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any

from evals.generator.documents import make_document, make_gstin  # DocChase v1.1.0

CHECKLIST = ("expense_receipt", "purchase_bill", "sales_invoice", "bank_statement")
REGULAR_SUPPLIERS = 4  # few, so that DocChase gets to know them, as in a real office
LEVELS = {  # as in DocChase's demo: small actions run alone, money still needs a person
    "send_template_reminder": 2, "file_document": 2, "record_promise": 2, "schedule_followup": 2,
    "post_voucher": 1, "record_payment": 1, "waive_item": 1, "change_due_date": 1, "send_freeform_message": 1,
}  # fmt: skip


def plan(number: int, unusual: bool) -> dict[str, Any]:
    """What document `number` is. Unusual ones are scans, first-time suppliers and rare types."""
    kind = CHECKLIST[number % 4]
    if not unusual:
        return {"doc_type": kind, "render": "pdf", "supplier_seed": number // 4 % REGULAR_SUPPLIERS}
    if kind == "expense_receipt":
        return {"doc_type": "ra_bill", "render": "pdf", "supplier_seed": None}
    return {"doc_type": kind, "render": "scan", "supplier_seed": None}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--unusual-share", type=float, default=0.0)
    parser.add_argument("--unusual-from", type=int, default=0, help="keep the first documents ordinary")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rng = random.Random(2026)
    clients, documents, numbers = [], [], set()
    seed = 1000
    for number in range(args.count):
        if number % 4 == 0:
            client = number // 4
            clients.append(
                {
                    "name": f"Client {client:03d}",
                    "ledger_name": f"Client {client:03d}",
                    "kind": "client",
                    "phone": f"+91980100{client:04d}",
                    "language": "en",
                    "gstin": make_gstin(random.Random(9000 + client), "27"),
                }
            )
        owner = clients[-1]
        unusual = number >= args.unusual_from and rng.random() < args.unusual_share
        choice = plan(number, unusual)
        while True:  # DocChase rejects a repeated invoice number, which would not be a healthy day
            seed += 1
            made = make_document(seed=seed, own_gstin=owner["gstin"], own_name=owner["name"], **choice)
            key = made.truth.get("invoice_number")
            if key is None or key not in numbers:
                numbers.add(key)
                break
        filename = f"doc-{number:04d}.{'pdf' if made.media_type == 'application/pdf' else 'jpg'}"
        (args.out / filename).write_bytes(made.data)
        documents.append(
            {
                "filename": filename,
                "media_type": made.media_type,
                "phone": owner["phone"],
                "doc_type": made.doc_type,
                "truth": made.truth,
            }
        )
    (args.out / "documents.json").write_text(json.dumps(documents, indent=1), encoding="utf-8")
    (args.out / "scenario.yaml").write_text(  # JSON is valid YAML
        json.dumps({"counterparties": clients, "autonomy": LEVELS}), encoding="utf-8"
    )
    print(f"{len(documents)} documents from {len(clients)} clients")


if __name__ == "__main__":
    main()

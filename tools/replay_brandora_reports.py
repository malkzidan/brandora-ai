"""Replay the report's reproducible customer messages with offline transports."""

import csv
import json
import re
from pathlib import Path
from collections import Counter
import httpx

from app.chat.synthetic import identifier, page
from app.http import create_app
from tests.handmade_store import HandmadeHarness
from tools.brandora_acceptance import acceptance

def parse_report(path):
    source = path.read_text(encoding="utf-8-sig")
    chunks = re.split(r"^\*\*#(\d+)\*\* ", source, flags=re.M)
    scenarios = re.findall(r'^- (\{"name".*?)(?=^- \{"name"|^##|\Z)', chunks[0], flags=re.M | re.S)
    cases = {}
    for number, block in zip(chunks[1::2], chunks[2::2]):
        lines = block.strip().splitlines()
        category, setup = lines[0][1:].split("] قبلها:", 1)
        message_index = next(index for index, line in enumerate(lines) if line.startswith("- رسالة:"))
        expected_index = next(index for index, line in enumerate(lines) if line.startswith("- متوقع:"))
        setup = "\n".join([setup.strip(), *lines[1:message_index]]).strip()
        columns = ["\n".join([lines[message_index].partition(":")[2].strip(), *lines[message_index + 1:expected_index]]),
                   lines[expected_index].partition(":")[2].strip()]
        results = re.split(r"(?m)^- (قواعد|LLM|Groq) \(([^)]*)\):\s*", block)
        rules, llm = (results[2:4], results[5:7])
        cases[int(number)] = [category, setup.strip(), *columns, *[item.strip() for item in rules + llm]]
    assert set(cases) == set(range(1, 415))
    return cases, scenarios

def make_catalog():
    business = identifier(1, 1)
    products = {}
    with open("products.csv", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            product_id = row["product_id"]
            product = products.setdefault(product_id, dict(id=product_id, businessId=business,
                name=row["product_name"], basePrice=row["basePrice"], isActive=row["isActive"] == "t",
                isSellable=True, description=None, attributes={}, options={"كود": []}, variants=[]))
            label = row["variant_name"]
            product["options"]["كود"].append(label)
            product["variants"].append(dict(id=row["variant_id"], businessId=business, catalogItemId=product_id,
                optionValues={"كود": label}, unitPrice=row["priceOverride"], effectivePrice=row["priceOverride"],
                trackInventory=row["trackInventory"] == "t", stockQuantity=int(row["stockQuantity"]), isActive=True))
    for product in products.values():
        product["variantsPagination"] = page(product["variants"])["pagination"]
    return list(products.values())

offline, _ = parse_report(Path("brandora_results-7d86f05f.md.txt"))
real, scenarios = parse_report(Path("brandora_real_backend_results-f6bb83d4.md.txt"))
assert len(scenarios) == 40
catalog = make_catalog()
harnesses = [HandmadeHarness(groq_api_key=None), HandmadeHarness()]
rules = harnesses[0]
rules.app = create_app(rules.settings, products_transport=httpx.MockTransport(rules._backend))
for harness in harnesses:
    harness.backend.products[1] = catalog
    harness.backend.business_info[1]["business"].update(name="Brandora Test", address="Cairo, Egypt", phone="01012345678")

stats = Counter()
path = Path("docs/REPORT_CASE_VALIDATION.jsonl")
fields = ["source", "case", "category", "precondition", "message", "expected", "original_rules_rating",
          "original_rules", "original_model_rating", "original_model", "current_rules_status",
          "current_rules_reply", "mock_groq_status", "mock_groq_reply", "verification"]
with path.open("w", encoding="utf-8", newline="\n") as file:
    def write_row(values, **evidence):
        record = dict(zip(fields, values, strict=True))
        record.update(evidence)
        file.write(json.dumps(record, ensure_ascii=False) + "\n")

    for number, case in offline.items():
        category, setup, message, *_ = case
        seeded = re.match(r"1\) ابعتي: (.*?)(?: \(استني الرد| 2\) بعدين:)", setup)
        quoted = re.match(r"بعد '([^']+)'.*:", setup)
        setup_message = (seeded or quoted).group(1) if seeded or quoted else None
        no_history_allowed = number in {86, 193}
        executable = bool(message) and "نص الرسالة في الـ runbook" not in message and ("خطوة " in setup or not setup or setup_message or no_history_allowed) and category not in {
            "بعد التحويل لصاحب المحل", "فشل البوت", "رسائل متتالية"}
        local = []
        modes = {}
        if executable:
            for mode, harness in zip(("rules", "mock_groq"), harnesses, strict=True):
                if "خطوة " not in setup or setup.startswith("خطوة 1 من"):
                    harness.messages.clear()
                    harness.purchase_drafts.clear()
                if setup_message:
                    preparation = harness.send(harness.body(setup_message))
                    if preparation.status_code != 200:
                        raise RuntimeError(f"Report setup failed for case {number} in {mode}")
                start = len(harness.calls)
                result = harness.send(harness.body(message))
                body = result.json()
                tools = [call["tool"] for call in harness.calls[start:]]
                local.extend([result.status_code, body.get("reply", body.get("detail"))])
                verdict = acceptance(number, body, tools, harness.backend.business_info[1]["business"])
                modes[mode] = {"response": body, "tools": tools, "acceptance": verdict}
                stats[(mode, verdict["status"] if verdict else "pending_semantic_assertion")] += 1
            stats[tuple(local[::2])] += 1
        else:
            local = [None] * 4
            stats["fixture missing"] += 1
        semantic_statuses = {entry["acceptance"]["status"] if entry["acceptance"] else "awaiting_assertion"
                             for entry in modes.values()}
        if not executable:
            coverage = "not_reproducible"
        elif "failed" in semantic_statuses:
            coverage = "failed"
        elif semantic_statuses == {"validated"}:
            coverage = "validated"
        elif "blocked" in semantic_statuses:
            coverage = "blocked"
        else:
            coverage = "awaiting_assertion"
        stats[("offline_coverage", coverage)] += 1
        write_row(["offline", number, *case, *local, coverage],
            acceptance=modes, replay_setup_message=setup_message,
            replay_precondition="explicit standalone alternative" if no_history_allowed else None)
        write_row(["real backend", number, *real[number], None, None, None, None, "live webhook not rerun"])
    for scenario in scenarios:
        name = re.match(r'\{"name": "([^"]+)"', scenario).group(1)
        write_row(["real backend scenario", name, None, None, None, None, None, None, None,
                         scenario.strip(), None, None, None, None, "live webhook not rerun"])
print(stats)

from tools.brandora_acceptance import acceptance


def test_comparison_acceptance_checks_catalog_facts_and_no_order():
    reply = (
        "إسورة خرز أحجار ستايل بوهو من 180 لـ190 جنيه. متاح في المخزون.\n"
        "إسورة خرز ملون هاند ميد من 120 لـ130 جنيه. متاح في المخزون."
    )
    body = {"reply": reply, "intent": "INQUIRY", "orderCandidate": None}
    assert acceptance(76, body, ["get_products"], {})["status"] == "validated"
    assert acceptance(76, {**body, "reply": "ممكن توضحلي؟"}, [], {})["status"] == "failed"
    assert acceptance(76, {**body, "reply": reply.replace("130", "140")}, ["get_products"], {})["status"] == "failed"
    assert acceptance(76, {**body, "orderCandidate": {"items": ["invalid"]}}, ["get_products"], {})["status"] == "failed"


def test_missing_variant_labels_cannot_pass_acceptance_by_http_status():
    verdict = acceptance(132, {"reply": "معلقة مكرمية حائط قطن بـ650 جنيه"}, ["get_products"], {})
    assert verdict["status"] == "blocked"

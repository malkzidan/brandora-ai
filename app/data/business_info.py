"""Render public business evidence literally, never infer policies or perform actions."""
import re
from ..layer1 import split_greeting
from ..nlu import normalize


def missing_business_answer(language):
    return ("معنديش معلومة مؤكدة عن ده دلوقتي." if language == "ar"
            else "I don't have confirmed information about that right now.")


_TOPICS = {key: re.compile(r"(?<!\w)(?:" + pattern + r")(?!\w)") for key, pattern in {
    "shipment_inspection": r"(?:افتح|فتح|اشوف|معاينه) الشحنه|open (?:the )?(?:parcel|package|shipment)",
    "warranty": r"(?:ال)?ضمان|warrant(?:y|ies)|guarantee",
    "social": r"انست[اج]?جرام|انستغرام|فيس ?بوك|instagram|facebook|social media",
    "pickup": r"(?:ال)?استلام من الفرع|(?:استلم|استلمه|استلمها) من الفرع|تسليم باليد|pick ?up|collection from",
    "returns": r"returns?|refunds?|exchanges?|(?:ال)?(?:استبدال|استرجاع|ترجيع|مرتجعات?)|ارجع المنتج",
    "payment": r"payments?|(?:ال)?دفع|كاش|انستا ?باي|فودافون|insta ?pay|vodafone cash|cash(?: on delivery)?",
    "delivery": r"(?:ال)?(?:توصيل|شحن)|بتوصل\w*|بتشحن\w*|توصل (?:يوم |ال)?\w+|ه?يوصل(?:ني|ك|نا|ها|ه)?|delivery|deliver|shipping",
    "hours": r"opening hours|working hours|business hours|(?:when|what time) do you (?:open|close)|(?:ال)?مواعيد\w*|بتفتح\w*|بتقفل\w*|ساعات (?:العمل|الشغل)",
    "address": r"^(?:ال)?عنوان(?: ايه| فين)?$|عنوان(?:كم|كو)|(?:ال)?فرع(?:كم|كو)?|(?:فين|مكان) المحل|انتو?ا? فين|(?:store|shop|your) address|where are you(?: located)?|branches?",
    "phone": r"رقم (?:التليفون|التلفون|الهاتف|المحل|صاحب المحل|التواصل)|تليفونكم|phone(?: number)?|telephone|contact (?:info|details|number)",
    "description": r"(?:نبذه|وصف) عن المتجر|about your (?:shop|store|business)",
    "name": r"(?:business|store|shop|brand) name|اسم (?:المحل|المتجر+|البيزنس|البراند|البرند)|انتو?ا? اسمكم|(?:المحل|المتجر|البراند) اسمه",
}.items()}
_STOP = set("what is the a an do you your are can how i of please هل ما هو هي في عندكم ممكن ايه إيه".split())


def business_topics(question):
    _, text = split_greeting(question)
    topics = tuple(topic for topic, pattern in _TOPICS.items() if pattern.search(text))
    for specific in ("shipment_inspection", "pickup", "social"):
        if specific in topics:
            return (specific,)
    if "payment" in topics and re.search(r"cash on delivery|الدفع عند الاستلام", text):
        return tuple(topic for topic in topics if topic != "delivery")
    if "delivery" in topics and not re.search(r"بكام|رسوم|fee|cost|price", text):
        if re.search(r"محافظات|مناطق|governorates|delivery areas|ship to", text):
            return tuple("delivery_detail" if topic == "delivery" else topic for topic in topics)
        if re.search(r"كام يوم|مده|امتي|امتى|يوم |الخميس|الجمعه|السبت|الاحد|الاثنين|الثلاثاء|الاربعاء|how long|when|date", text):
            return tuple("delivery_detail" if topic == "delivery" else topic for topic in topics)
    return topics


def business_answer(info, question, language):
    _, text = split_greeting(question)
    keys = set(re.findall(r"\w+", text)) - _STOP
    matched = []
    for faq in info.faqs:
        other = normalize(faq.question)
        terms = set(re.findall(r"\w+", other)) - _STOP
        if faq.isActive is not False and (text == other or (len(keys) >= 2 and keys <= terms)):
            matched.append(faq.answer)
    if matched:
        unique = list(dict.fromkeys(matched))
        return (unique[0], False) if len(unique) == 1 else (missing_business_answer(language), True)
    topics = business_topics(question)
    settings = info.settings
    output, missing = [], False
    ar = language == "ar"
    for topic in topics:
        value = None
        if topic == "name":
            value = ("اسم المتجر: " if ar else "Store name: ") + info.business.name
        elif topic in {"address", "phone", "description"}:
            value = getattr(info.business, topic)
        elif topic == "returns" and settings:
            value = settings.returnPolicy
        elif topic == "pickup" and settings and settings.pickupEnabled is not None:
            value = (
                ("الاستلام من الفرع متاح." if ar else "Branch pickup is available.")
                if settings.pickupEnabled else
                ("الاستلام من الفرع غير متاح." if ar else "Branch pickup is unavailable.")
            )
        elif topic == "payment" and settings:
            blocks = [settings.paymentNotes] if settings.paymentNotes and settings.paymentNotes.strip() else []
            if settings.acceptsCash is True:
                blocks.append("الدفع النقدي متاح." if ar else "Cash payment is accepted.")
            if settings.acceptsOnlinePayment is True:
                blocks.append("المتجر يقبل الدفع الإلكتروني؛ طريقة الدفع تحتاج تأكيد صاحب المتجر." if ar
                              else "The store accepts online payment; ask the owner to confirm the method.")
            value = "\n".join(blocks) or None
        elif topic in {"delivery", "delivery_detail"} and settings:
            if settings.deliveryEnabled is False:
                value = "التوصيل غير متاح حسب إعدادات المتجر." if ar else "Delivery is disabled in the store settings."
            elif topic == "delivery_detail":
                if settings.deliveryNotes and settings.deliveryNotes.strip():
                    value = settings.deliveryNotes
            elif settings.deliveryEnabled is True:
                blocks = ["التوصيل متاح." if ar else "Delivery is enabled."]
                if settings.deliveryNotes and settings.deliveryNotes.strip():
                    blocks.append(settings.deliveryNotes)
                if settings.deliveryFee is not None:
                    blocks.append(("رسوم التوصيل المسجلة: " if ar else "Recorded delivery fee: ") + f"{settings.deliveryFee:.2f} EGP")
                else:
                    blocks.append("رسوم التوصيل غير محددة." if ar else "The delivery fee is unspecified.")
                    missing |= bool(re.search(r"بكام|رسوم|fee|cost|price", text))
                value = "\n".join(blocks)
        elif topic == "hours" and info.workingHours:
            days = {"MONDAY": "الاثنين", "TUESDAY": "الثلاثاء", "WEDNESDAY": "الأربعاء", "THURSDAY": "الخميس",
                    "FRIDAY": "الجمعة", "SATURDAY": "السبت", "SUNDAY": "الأحد"}
            value = "\n".join(f"{days[day.dayOfWeek] if ar else day.dayOfWeek}: " +
                (f"{day.opensAt}–{day.closesAt}" if day.isOpen else "مغلق" if ar else "closed") for day in info.workingHours)
        if isinstance(value, str) and value.strip():
            output.append(value)
        else:
            missing = True
    if not output or missing:
        output.append(missing_business_answer(language))
        missing = True
    return "\n".join(output), missing

"""Auditable knowledge seeds supplement provider categories, never identity."""
import re

# Curated facts with primary-source provenance. Unknown brands remain unknown.
BRAND_FACTS = (
    {"brand": "费大厨辣椒炒肉", "capabilities": ("湘菜", "湖南菜"),
     "source": "https://www.feidachu.com.cn/h-col-103.html", "checked_on": "2026-09-27",
     "expires_on": "2027-09-27"},
)


def brand_capability_evidence(name, keyword):
    from datetime import date
    root = re.split(r"[（(]", str(name))[0].strip()
    for fact in BRAND_FACTS:
        if root == fact["brand"] and keyword in fact["capabilities"] and date.today().isoformat() <= fact["expires_on"]:
            return dict(fact)
    return None


def capability_keyword(keyword, request=None):
    """Legacy query compatibility; new queries supply a separate capability."""
    text = str(keyword or "").strip()
    for part in (request or {}).get("city", ""), (request or {}).get("district", ""):
        if part and text.startswith(part):
            text = text[len(part):].strip()
    if "附近" in text:
        text = text.rsplit("附近", 1)[1].strip()
    return re.sub(r"^(?:高档|高端|精品|安静|附近|一点|一些|的)+", "", text)

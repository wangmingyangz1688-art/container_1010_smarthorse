"""Explainable POI retrieval ranking with model-ready numeric features."""

from __future__ import annotations

from dataclasses import dataclass
from math import asin, cos, isfinite, radians, sin, sqrt
import re
import unicodedata
from typing import Any, Iterable, Optional, Sequence


POI_RANKING_POLICY_VERSION = "poi-rule-ranker-v1"
DEFAULT_RANKING_TOP_K = 8


@dataclass(frozen=True, slots=True)
class POIRetrievalProfile:
    canonical: str
    aliases: tuple[str, ...]
    strong_terms: tuple[str, ...] = ()
    weak_terms: tuple[str, ...] = ()
    type_terms: tuple[str, ...] = ()
    exact_typecodes: tuple[str, ...] = ()
    family_typecode_prefixes: tuple[str, ...] = ()
    broad_typecode_prefixes: tuple[str, ...] = ()
    negative_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class POIRankingContext:
    category: str
    expected_keyword: str
    keyword_source: str = ""
    search_query: str = ""
    city: str = ""
    district: str = ""
    origin_longitude: Optional[float] = None
    origin_latitude: Optional[float] = None
    avoid_places: tuple[str, ...] = ()
    top_k: int = DEFAULT_RANKING_TOP_K


@dataclass(frozen=True, slots=True)
class POIRankingDecision:
    provider_poi_id: str
    poi_name: str
    provider_rank: int
    total_score: int
    relevance_score: int
    name_score: int
    typecode_score: int
    type_score: int
    agreement_score: int
    district_score: int
    distance_score: int
    quality_score: int
    provider_prior_score: int
    distance_m: Optional[int]
    confidence: str
    eligible: bool
    selected: bool = False
    matched_signals: tuple[str, ...] = ()
    penalties: tuple[str, ...] = ()

    def to_trace_metadata(self) -> dict[str, Any]:
        """Flatten features so privacy-safe trace sanitization retains values."""

        return {
            "provider_poi_id": self.provider_poi_id,
            "poi_name": self.poi_name,
            "provider_rank": self.provider_rank,
            "total_score": self.total_score,
            "relevance_score": self.relevance_score,
            "name_score": self.name_score,
            "typecode_score": self.typecode_score,
            "type_score": self.type_score,
            "agreement_score": self.agreement_score,
            "district_score": self.district_score,
            "distance_score": self.distance_score,
            "quality_score": self.quality_score,
            "provider_prior_score": self.provider_prior_score,
            "distance_m": self.distance_m,
            "confidence": self.confidence,
            "eligible": self.eligible,
            "selected": self.selected,
            "matched_signals": list(self.matched_signals),
            "penalties": list(self.penalties),
        }


_PROFILES = (
    POIRetrievalProfile(
        canonical="电影院",
        aliases=("电影院", "影院", "影城", "电影", "imax"),
        strong_terms=("国际影城", "电影城"),
        type_terms=("电影院", "影剧院"),
        exact_typecodes=("080601",),
        family_typecode_prefixes=("0806",),
        negative_terms=("停车场", "售票处", "影城入口"),
    ),
    POIRetrievalProfile(
        canonical="足疗按摩",
        aliases=("足疗按摩", "按摩足疗", "足疗", "足浴", "足道", "按摩", "推拿"),
        strong_terms=("足疗馆", "足浴店", "足道会所", "推拿中心", "按摩中心"),
        weak_terms=("养生", "水会", "spa", "康体"),
        type_terms=("洗浴推拿场所", "足疗", "按摩", "推拿"),
        exact_typecodes=("071400",),
        family_typecode_prefixes=("0714",),
        negative_terms=("培训", "学校", "用品", "设备"),
    ),
    POIRetrievalProfile(
        canonical="爬山",
        aliases=("爬山", "登山", "徒步", "登高"),
        strong_terms=("登山步道", "登山口", "徒步路线", "健身步道", "国家森林公园"),
        weak_terms=("森林公园", "郊野公园", "风景区", "景区", "山", "岭", "峰"),
        type_terms=("风景名胜", "森林公园", "国家级景点", "省级景点"),
        family_typecode_prefixes=("1102",),
        broad_typecode_prefixes=("11",),
        negative_terms=("用品", "装备", "培训", "旅行社", "停车场"),
    ),
    POIRetrievalProfile(
        canonical="展览馆",
        aliases=("展览馆", "美术馆", "艺术馆", "博物馆", "展览", "看展"),
        strong_terms=("文化艺术中心", "展览中心"),
        weak_terms=("文化馆", "艺术中心"),
        type_terms=("博物馆", "美术馆", "展览馆", "科教文化服务"),
        family_typecode_prefixes=("1401", "1402", "1404"),
        broad_typecode_prefixes=("14",),
        negative_terms=("培训", "画材", "商店"),
    ),
    POIRetrievalProfile(
        canonical="公园",
        aliases=("公园", "公园散步", "城市公园", "逛公园", "散步", "户外散步"),
        strong_terms=("滨江公园", "湿地公园", "森林公园", "郊野公园"),
        weak_terms=("绿地", "广场"),
        type_terms=("公园", "公园广场"),
        exact_typecodes=("110101",),
        family_typecode_prefixes=("1101",),
        broad_typecode_prefixes=("11",),
        negative_terms=("停车场", "管理处"),
    ),
    POIRetrievalProfile(
        canonical="火锅",
        aliases=("火锅", "涮锅", "毛肚火锅", "牛肉火锅"),
        strong_terms=("火锅店", "火锅馆"),
        type_terms=("火锅店", "中餐厅", "餐饮服务"),
        broad_typecode_prefixes=("05",),
    ),
    POIRetrievalProfile(
        canonical="烧烤",
        aliases=("烧烤", "烤肉", "烤串"),
        strong_terms=("烧烤店", "烤肉店"),
        type_terms=("烧烤", "餐饮服务"),
        broad_typecode_prefixes=("05",),
    ),
    POIRetrievalProfile(
        canonical="咖啡馆",
        aliases=("咖啡馆", "咖啡厅", "咖啡", "cafe"),
        strong_terms=("咖啡店",),
        type_terms=("咖啡厅", "餐饮服务"),
        broad_typecode_prefixes=("05",),
    ),
    POIRetrievalProfile(
        canonical="ktv",
        aliases=("ktv", "量贩ktv", "唱歌", "k歌"),
        strong_terms=("量贩式ktv",),
        type_terms=("ktv", "娱乐场所"),
        broad_typecode_prefixes=("08",),
    ),
)

_GLOBAL_NEGATIVE_TERMS = (
    "停车场",
    "公共厕所",
    "卫生间",
    "售票处",
    "游客中心",
    "服务中心",
    "管理处",
    "公司",
    "住宅",
)


def _normalize(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s,，。;；:：·・\-()（）【】\[\]/|]+", "", text)


def _contains_any(text: str, values: Iterable[str]) -> Optional[str]:
    normalized_values = sorted(
        {_normalize(value) for value in values if _normalize(value)},
        key=len,
        reverse=True,
    )
    return next((value for value in normalized_values if value in text), None)


def resolve_retrieval_profile(keyword: str) -> POIRetrievalProfile:
    normalized = _normalize(keyword)
    for profile in _PROFILES:
        profile_terms = (profile.canonical, *profile.aliases)
        if normalized in {_normalize(value) for value in profile_terms}:
            return profile
    fallback = str(keyword or "").strip()
    return POIRetrievalProfile(
        canonical=fallback,
        aliases=(fallback,) if fallback else (),
        type_terms=(fallback,) if fallback else (),
    )


def _coordinates(candidate: Any) -> tuple[float, float]:
    location = getattr(candidate, "location", None)
    if isinstance(location, dict):
        longitude = location.get("longitude", location.get("lng", 0))
        latitude = location.get("latitude", location.get("lat", 0))
    else:
        longitude = getattr(location, "longitude", 0)
        latitude = getattr(location, "latitude", 0)
    try:
        return float(longitude or 0), float(latitude or 0)
    except (TypeError, ValueError):
        return 0.0, 0.0


def _valid_coordinates(longitude: float, latitude: float) -> bool:
    return bool(
        isfinite(longitude)
        and isfinite(latitude)
        and -180 <= longitude <= 180
        and -90 <= latitude <= 90
        and not (longitude == 0 and latitude == 0)
    )


def _distance_m(
    origin_longitude: float,
    origin_latitude: float,
    longitude: float,
    latitude: float,
) -> int:
    radius = 6_371_000.0
    lat1 = radians(origin_latitude)
    lat2 = radians(latitude)
    delta_lat = lat2 - lat1
    delta_lng = radians(longitude - origin_longitude)
    value = (
        sin(delta_lat / 2) ** 2
        + cos(lat1) * cos(lat2) * sin(delta_lng / 2) ** 2
    )
    return round(2 * radius * asin(min(1.0, sqrt(value))))


def _distance_score(distance_m: Optional[int]) -> int:
    if distance_m is None:
        return 0
    if distance_m <= 2_000:
        return 15
    if distance_m <= 5_000:
        return 12
    if distance_m <= 10_000:
        return 8
    if distance_m <= 20_000:
        return 3
    return 0


def _provider_prior_score(provider_rank: int) -> int:
    if provider_rank <= 4:
        return 5
    if provider_rank <= 8:
        return 4
    if provider_rank <= 12:
        return 3
    if provider_rank <= 16:
        return 2
    return 1


def _rating_score(value: Any) -> int:
    try:
        rating = float(value)
    except (TypeError, ValueError):
        return 0
    if rating >= 4.7:
        return 6
    if rating >= 4.4:
        return 5
    if rating >= 4.0:
        return 4
    if rating > 0:
        return 2
    return 0


def _name_score(
    name: str,
    profile: POIRetrievalProfile,
    *,
    taxonomy_supports: bool,
) -> tuple[int, list[str]]:
    normalized = _normalize(name)
    alias = _contains_any(normalized, profile.aliases)
    if alias:
        return 25, [f"name_alias:{alias}"]
    strong = _contains_any(normalized, profile.strong_terms)
    if strong:
        return 18, [f"name_strong:{strong}"]
    weak = _contains_any(normalized, profile.weak_terms)
    if weak:
        return (
            8 if taxonomy_supports else 3,
            [f"name_weak:{weak}"],
        )
    return 0, []


def _typecode_score(
    typecode: str,
    profile: POIRetrievalProfile,
) -> tuple[int, list[str]]:
    codes = [item for item in re.split(r"[|,，;；]", typecode) if item]
    for code in codes:
        if code in profile.exact_typecodes:
            return 20, [f"typecode_exact:{code}"]
    for code in codes:
        prefix = next(
            (
                value
                for value in profile.family_typecode_prefixes
                if code.startswith(value)
            ),
            None,
        )
        if prefix:
            return 12, [f"typecode_family:{prefix}"]
    for code in codes:
        prefix = next(
            (
                value
                for value in profile.broad_typecode_prefixes
                if code.startswith(value)
            ),
            None,
        )
        if prefix:
            return 5, [f"typecode_broad:{prefix}"]
    return 0, []


def _type_score(
    poi_type: str,
    profile: POIRetrievalProfile,
) -> tuple[int, list[str]]:
    normalized = _normalize(poi_type)
    direct = _contains_any(normalized, (*profile.aliases, *profile.type_terms))
    if direct:
        return 10, [f"type_match:{direct}"]
    weak = _contains_any(normalized, profile.weak_terms)
    if weak:
        return 6, [f"type_related:{weak}"]
    if any(value in normalized for value in ("风景名胜", "餐饮服务", "体育休闲服务", "生活服务")):
        return 2, ["type_broad"]
    return 0, []


def _same_scope(left: str, right: str) -> bool:
    left_key = _normalize(left).removesuffix("市").removesuffix("区")
    right_key = _normalize(right).removesuffix("市").removesuffix("区")
    return bool(
        left_key
        and right_key
        and (left_key in right_key or right_key in left_key)
    )


def rank_poi_candidates(
    candidates: Sequence[Any],
    context: POIRankingContext,
) -> tuple[tuple[Any, ...], tuple[POIRankingDecision, ...]]:
    """Rank all candidates and return top-K POIs plus full feature decisions."""

    profile = resolve_retrieval_profile(context.expected_keyword)
    scored: list[tuple[Any, POIRankingDecision]] = []
    for index, candidate in enumerate(candidates):
        provider_rank = index + 1
        provider_poi_id = str(getattr(candidate, "id", "") or "").strip()
        name = str(getattr(candidate, "name", "") or "").strip()
        address = str(getattr(candidate, "address", "") or "").strip()
        poi_type = str(getattr(candidate, "type", "") or "").strip()
        typecode = str(getattr(candidate, "typecode", "") or "").strip()
        candidate_city = str(getattr(candidate, "city", "") or "").strip()
        candidate_district = str(
            getattr(candidate, "district", "") or ""
        ).strip()
        longitude, latitude = _coordinates(candidate)
        penalties: list[str] = []
        signals: list[str] = []
        eligible = True

        if not provider_poi_id:
            eligible = False
            penalties.append("missing_provider_id")
        if not name:
            eligible = False
            penalties.append("missing_name")
        if not address:
            eligible = False
            penalties.append("missing_address")
        if not _valid_coordinates(longitude, latitude):
            eligible = False
            penalties.append("invalid_coordinates")
        if context.city and candidate_city and not _same_scope(
            context.city,
            candidate_city,
        ):
            eligible = False
            penalties.append("cross_city")
        normalized_name = _normalize(name)
        if any(
            _normalize(value) and _normalize(value) in normalized_name
            for value in context.avoid_places
        ):
            eligible = False
            penalties.append("avoided_place")

        negative = _contains_any(
            _normalize(f"{name} {poi_type}"),
            (*_GLOBAL_NEGATIVE_TERMS, *profile.negative_terms),
        )
        typecode_score, typecode_signals = _typecode_score(
            typecode,
            profile,
        )
        type_score, type_signals = _type_score(poi_type, profile)
        name_score, name_signals = _name_score(
            name,
            profile,
            taxonomy_supports=bool(typecode_score or type_score),
        )
        signals.extend(name_signals)
        signals.extend(typecode_signals)
        signals.extend(type_signals)
        agreement_score = (
            5
            if name_score >= 18
            and (typecode_score >= 12 or type_score >= 6)
            else 0
        )
        if agreement_score:
            signals.append("name_taxonomy_agreement")

        conflict_penalty = 0
        if negative:
            conflict_penalty = 30
            penalties.append(f"negative_term:{negative}")
        relevance_score = max(
            0,
            name_score
            + typecode_score
            + type_score
            + agreement_score
            - conflict_penalty,
        )

        district_score = 0
        if context.district and (
            _same_scope(context.district, candidate_district)
            or _normalize(context.district) in _normalize(address)
        ):
            district_score = 10
            signals.append("district_match")

        distance_m = None
        if (
            context.origin_longitude is not None
            and context.origin_latitude is not None
            and _valid_coordinates(
                float(context.origin_longitude),
                float(context.origin_latitude),
            )
            and _valid_coordinates(longitude, latitude)
        ):
            distance_m = _distance_m(
                float(context.origin_longitude),
                float(context.origin_latitude),
                longitude,
                latitude,
            )
        distance_score = _distance_score(distance_m)
        quality_score = _rating_score(getattr(candidate, "rating", None))
        if str(getattr(candidate, "business_area", "") or "").strip():
            quality_score += 2
        if str(getattr(candidate, "tel", "") or "").strip():
            quality_score += 2
        quality_score = min(10, quality_score)
        provider_prior_score = _provider_prior_score(provider_rank)
        total_score = max(
            0,
            min(
                100,
                relevance_score
                + district_score
                + distance_score
                + quality_score
                + provider_prior_score,
            ),
        )
        confidence = (
            "high"
            if relevance_score >= 45
            else "medium" if relevance_score >= 28 else "low"
        )
        decision = POIRankingDecision(
            provider_poi_id=provider_poi_id,
            poi_name=name,
            provider_rank=provider_rank,
            total_score=total_score,
            relevance_score=relevance_score,
            name_score=name_score,
            typecode_score=typecode_score,
            type_score=type_score,
            agreement_score=agreement_score,
            district_score=district_score,
            distance_score=distance_score,
            quality_score=quality_score,
            provider_prior_score=provider_prior_score,
            distance_m=distance_m,
            confidence=confidence,
            eligible=eligible,
            matched_signals=tuple(signals),
            penalties=tuple(penalties),
        )
        scored.append((candidate, decision))

    scored.sort(
        key=lambda item: (
            0 if item[1].eligible else 1,
            -item[1].total_score,
            item[1].provider_rank,
        )
    )
    selected: list[Any] = []
    decisions: list[POIRankingDecision] = []
    for candidate, decision in scored:
        is_selected = (
            decision.eligible
            and len(selected) < max(1, context.top_k)
        )
        if is_selected:
            selected.append(candidate)
        decisions.append(
            POIRankingDecision(
                provider_poi_id=decision.provider_poi_id,
                poi_name=decision.poi_name,
                provider_rank=decision.provider_rank,
                total_score=decision.total_score,
                relevance_score=decision.relevance_score,
                name_score=decision.name_score,
                typecode_score=decision.typecode_score,
                type_score=decision.type_score,
                agreement_score=decision.agreement_score,
                district_score=decision.district_score,
                distance_score=decision.distance_score,
                quality_score=decision.quality_score,
                provider_prior_score=decision.provider_prior_score,
                distance_m=decision.distance_m,
                confidence=decision.confidence,
                eligible=decision.eligible,
                selected=is_selected,
                matched_signals=decision.matched_signals,
                penalties=decision.penalties,
            )
        )
    return tuple(selected), tuple(decisions)

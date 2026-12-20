"""Deterministic evidence assessment for provider-backed place candidates."""

from __future__ import annotations

from math import asin, cos, isfinite, radians, sin, sqrt
import re
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


MISSING_PROVIDER_ID = "MISSING_PROVIDER_ID"
GENERIC_NAME = "GENERIC_NAME"
MISSING_ADDRESS = "MISSING_ADDRESS"
INVALID_COORDINATES = "INVALID_COORDINATES"
KEYWORD_MISMATCH = "KEYWORD_MISMATCH"
AVOIDED_PLACE = "AVOIDED_PLACE"
OUTSIDE_RADIUS = "OUTSIDE_RADIUS"
DUPLICATE_PROVIDER_RECORD = "DUPLICATE_PROVIDER_RECORD"

PROVIDER_IDENTIFIED = "PROVIDER_IDENTIFIED"
PROVIDER_RECORD_ID_PRESENT = "PROVIDER_RECORD_ID_PRESENT"
SPECIFIC_NAME_PRESENT = "SPECIFIC_NAME_PRESENT"
ADDRESS_PRESENT = "ADDRESS_PRESENT"
COORDINATES_VALID = "COORDINATES_VALID"
REQUIRED_KEYWORD_MATCHED = "REQUIRED_KEYWORD_MATCHED"
CITY_SCOPE_MATCHED = "CITY_SCOPE_MATCHED"
DISTRICT_SCOPE_MATCHED = "DISTRICT_SCOPE_MATCHED"
WITHIN_RADIUS = "WITHIN_RADIUS"

PLACE_EVIDENCE_POLICY_VERSION = "place-evidence-v1"
MAX_PLACE_CANDIDATES = 20

ShortText = Annotated[str, Field(max_length=160)]


class _ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )


class PlaceOrigin(_ContractModel):
    """Trusted request origin used only for deterministic radius checks."""

    longitude: float
    latitude: float

    @model_validator(mode="after")
    def validate_coordinates(self) -> "PlaceOrigin":
        if not place_coordinates_valid(self.longitude, self.latitude):
            raise ValueError("origin coordinates must be valid and non-zero")
        return self


class PlaceCandidate(_ContractModel):
    """Provider record presented to the project-owned evidence policy."""

    provider: Annotated[str, Field(min_length=1, max_length=50)]
    provider_poi_id: ShortText = ""
    name: ShortText = ""
    poi_type: ShortText = ""
    address: Annotated[str, Field(max_length=240)] = ""
    longitude: float = 0.0
    latitude: float = 0.0


class PlaceEvidenceRequest(_ContractModel):
    """Batch request accepted by the nearby-life evidence tool."""

    required_keyword: Annotated[str, Field(min_length=1, max_length=80)]
    city: Annotated[str, Field(max_length=80)] = ""
    district: Annotated[str, Field(max_length=80)] = ""
    origin: Optional[PlaceOrigin] = None
    radius_m: int = Field(default=5000, ge=100, le=50000)
    avoid_places: list[ShortText] = Field(default_factory=list, max_length=20)
    candidates: list[PlaceCandidate] = Field(
        min_length=1,
        max_length=MAX_PLACE_CANDIDATES,
    )


class PlaceEvidenceAssessment(_ContractModel):
    """One explainable accept/reject decision without fake confidence."""

    candidate: PlaceCandidate
    accepted: bool
    evidence_codes: list[str]
    reason_codes: list[str]
    distance_m: Optional[float] = None


class PlaceEvidenceBatchResult(_ContractModel):
    """Stable structured result returned by the MCP domain tool."""

    policy_version: str = PLACE_EVIDENCE_POLICY_VERSION
    total_count: int
    accepted_count: int
    accepted: list[PlaceEvidenceAssessment]
    rejected: list[PlaceEvidenceAssessment]


_GENERIC_EXACT_NAMES = {
    "地点",
    "待确认地点",
    "附近地点",
    "餐厅",
    "附近餐厅",
    "可预约餐厅",
    "电影院",
    "附近电影院",
    "影院",
    "影城",
    "景点",
    "附近景点",
    "公园",
    "附近公园",
    "商场",
    "附近商场",
    "商圈",
    "附近商圈",
    "休闲场所",
}

_GENERIC_MARKERS = (
    "待确认",
    "具体地点",
    "具体餐厅",
    "具体影院",
    "某餐厅",
    "某地点",
    "xx餐厅",
    "xx地点",
)

_KEYWORD_GROUPS = (
    (
        "棋牌室",
        ("棋牌室", "棋牌馆", "棋牌", "麻将馆", "麻将", "打麻将"),
    ),
    ("电影院", ("电影院", "影院", "影城", "电影", "imax")),
    ("ktv", ("ktv", "量贩", "唱歌", "k歌")),
    ("火锅", ("火锅", "涮锅")),
    ("烧烤", ("烧烤", "烤肉", "烤串")),
    ("酒吧", ("酒吧", "清吧", "小酒馆", "喝酒")),
    ("咖啡", ("咖啡", "咖啡馆", "咖啡厅", "coffee", "cafe", "café")),
    ("足疗按摩", ("足疗按摩", "足疗", "足道", "按摩", "推拿")),
    ("桌游", ("桌游", "桌游吧")),
    ("台球", ("台球", "台球厅")),
    ("电玩城", ("电玩城", "电玩", "游戏厅")),
    ("密室", ("密室", "密室逃脱")),
    ("剧本杀", ("剧本杀", "剧本")),
    ("餐厅", ("餐厅", "美食", "料理", "饭店", "火锅", "烧烤")),
    (
        "展览馆",
        (
            "展览馆",
            "美术馆",
            "艺术馆",
            "博物馆",
            "展览",
            "看展",
        ),
    ),
    ("景点", ("景点", "景区", "风景名胜", "公园", "博物馆", "展览")),
)


def assess_place_candidates(
    request: PlaceEvidenceRequest,
) -> PlaceEvidenceBatchResult:
    """Apply stable evidence gates while preserving provider candidate order."""

    accepted: list[PlaceEvidenceAssessment] = []
    rejected: list[PlaceEvidenceAssessment] = []
    seen_records: set[tuple[str, str]] = set()

    for candidate in request.candidates:
        evidence_codes = [PROVIDER_IDENTIFIED]
        reason_codes: list[str] = []
        distance_m: Optional[float] = None

        record_id = candidate.provider_poi_id.strip()
        if record_id:
            evidence_codes.append(PROVIDER_RECORD_ID_PRESENT)
        else:
            reason_codes.append(MISSING_PROVIDER_ID)

        if is_specific_place_name(candidate.name):
            evidence_codes.append(SPECIFIC_NAME_PRESENT)
        else:
            reason_codes.append(GENERIC_NAME)

        if candidate.address.strip():
            evidence_codes.append(ADDRESS_PRESENT)
        else:
            reason_codes.append(MISSING_ADDRESS)

        coordinates_valid = place_coordinates_valid(
            candidate.longitude,
            candidate.latitude,
        )
        if coordinates_valid:
            evidence_codes.append(COORDINATES_VALID)
        else:
            reason_codes.append(INVALID_COORDINATES)

        if place_candidate_matches_keyword(
            candidate,
            request.required_keyword,
        ):
            evidence_codes.append(REQUIRED_KEYWORD_MATCHED)
        else:
            reason_codes.append(KEYWORD_MISMATCH)

        if is_avoided_place_name(candidate.name, request.avoid_places):
            reason_codes.append(AVOIDED_PLACE)

        if request.city and _scope_matches(candidate.address, request.city):
            evidence_codes.append(CITY_SCOPE_MATCHED)
        if request.district and _scope_matches(
            candidate.address,
            request.district,
        ):
            evidence_codes.append(DISTRICT_SCOPE_MATCHED)

        if request.origin is not None and coordinates_valid:
            distance_m = round(
                _haversine_m(
                    request.origin.longitude,
                    request.origin.latitude,
                    candidate.longitude,
                    candidate.latitude,
                ),
                1,
            )
            if distance_m <= request.radius_m:
                evidence_codes.append(WITHIN_RADIUS)
            else:
                reason_codes.append(OUTSIDE_RADIUS)

        if record_id:
            record_key = (candidate.provider.lower(), record_id.lower())
            if record_key in seen_records:
                reason_codes.append(DUPLICATE_PROVIDER_RECORD)
            else:
                seen_records.add(record_key)

        assessment = PlaceEvidenceAssessment(
            candidate=candidate,
            accepted=not reason_codes,
            evidence_codes=evidence_codes,
            reason_codes=reason_codes,
            distance_m=distance_m,
        )
        (accepted if assessment.accepted else rejected).append(assessment)

    return PlaceEvidenceBatchResult(
        total_count=len(request.candidates),
        accepted_count=len(accepted),
        accepted=accepted,
        rejected=rejected,
    )


def place_coordinates_valid(longitude: float, latitude: float) -> bool:
    """Return whether coordinates are finite, in range, and non-zero."""

    return bool(
        isfinite(longitude)
        and isfinite(latitude)
        and -180 <= longitude <= 180
        and -90 <= latitude <= 90
        and not (longitude == 0 and latitude == 0)
    )


def place_distance_m(
    origin_longitude: float,
    origin_latitude: float,
    longitude: float,
    latitude: float,
) -> int:
    """Return a rounded straight-line distance for two valid coordinates."""

    if not place_coordinates_valid(origin_longitude, origin_latitude):
        raise ValueError("origin coordinates must be valid")
    if not place_coordinates_valid(longitude, latitude):
        raise ValueError("candidate coordinates must be valid")
    return round(
        _haversine_m(
            origin_longitude,
            origin_latitude,
            longitude,
            latitude,
        )
    )


def _normalize_text(value: str) -> str:
    return re.sub(
        r"[\s,，。;；:：·・\-()（）【】\[\]]+",
        "",
        str(value or "").lower(),
    )


def is_specific_place_name(name: str) -> bool:
    """Reject generic placeholders without rejecting short real brand names."""

    text = str(name or "").strip()
    normalized = _normalize_text(text)
    if len(normalized) < 2 or text in _GENERIC_EXACT_NAMES:
        return False
    return not any(marker in text.lower() for marker in _GENERIC_MARKERS)


def place_keyword_aliases(keyword: str) -> tuple[str, ...]:
    """Return canonical nearby-life aliases owned by the domain layer."""

    normalized = _normalize_text(keyword)
    for canonical, aliases in _KEYWORD_GROUPS:
        normalized_aliases = tuple(_normalize_text(alias) for alias in aliases)
        if normalized == _normalize_text(canonical) or normalized in normalized_aliases:
            return normalized_aliases
    return (normalized,) if normalized else ()


def place_fields_match_keyword(
    *,
    name: str,
    poi_type: str,
    address: str,
    required_keyword: str,
) -> bool:
    """Match a hard requirement only against actual provider fields."""

    from .capability_evidence import brand_capability_evidence
    if brand_capability_evidence(name, required_keyword):
        return True
    # Address proves location, not cuisine or activity capability.
    actual = _normalize_text(" ".join([name, poi_type]))
    return any(
        alias and alias in actual
        for alias in place_keyword_aliases(required_keyword)
    )


def place_candidate_matches_keyword(
    candidate: PlaceCandidate,
    required_keyword: str,
) -> bool:
    """Typed candidate façade over the shared provider-field matcher."""

    return place_fields_match_keyword(
        name=candidate.name,
        poi_type=candidate.poi_type,
        address=candidate.address,
        required_keyword=required_keyword,
    )


def is_avoided_place_name(name: str, avoid_places: list[str]) -> bool:
    """Match explicit avoided places, including equivalent business suffixes."""

    candidate_key = _normalize_text(name)
    if not candidate_key:
        return False
    for avoided in avoid_places:
        avoided_key = _normalize_text(avoided)
        if avoided_key and (
            avoided_key in candidate_key or candidate_key in avoided_key
        ):
            return True
        candidate_base = _normalized_place_identity(candidate_key)
        avoided_base = _normalized_place_identity(avoided_key)
        if (
            candidate_base is not None
            and avoided_base is not None
            and candidate_base == avoided_base
        ):
            return True
    return False


_PLACE_IDENTITY_SUFFIX_GROUPS = (
    ("棋牌室", "棋牌馆", "麻将馆"),
    ("电影院", "影院", "影城"),
    ("餐厅", "饭店"),
    ("酒吧", "清吧", "小酒馆"),
)


def _normalized_place_identity(value: str) -> Optional[tuple[str, int]]:
    for group_index, suffixes in enumerate(_PLACE_IDENTITY_SUFFIX_GROUPS):
        for suffix in suffixes:
            suffix_key = _normalize_text(suffix)
            if value.endswith(suffix_key) and len(value) > len(suffix_key):
                return value[: -len(suffix_key)], group_index
    return None


def _scope_matches(address: str, scope: str) -> bool:
    address_key = _normalize_text(address)
    scope_key = _normalize_text(scope).removesuffix("市").removesuffix("区")
    return bool(scope_key and scope_key in address_key)


def _haversine_m(
    origin_longitude: float,
    origin_latitude: float,
    longitude: float,
    latitude: float,
) -> float:
    earth_radius_m = 6_371_008.8
    origin_latitude_radians = radians(origin_latitude)
    latitude_radians = radians(latitude)
    delta_latitude = latitude_radians - origin_latitude_radians
    delta_longitude = radians(longitude - origin_longitude)
    value = (
        sin(delta_latitude / 2) ** 2
        + cos(origin_latitude_radians)
        * cos(latitude_radians)
        * sin(delta_longitude / 2) ** 2
    )
    return 2 * earth_radius_m * asin(sqrt(value))

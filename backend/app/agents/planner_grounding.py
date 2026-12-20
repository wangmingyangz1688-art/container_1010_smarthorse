"""Real-POI grounding for generated activity plans."""

from collections import Counter
import re
from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from app.domain.place_evidence import (
    PlaceCandidate,
    PlaceEvidenceRequest,
    PlaceOrigin,
)
from app.domain.grounding_evidence import GroundingPlaceReceipt
from app.domain.planning_problem import CoordinateSource, PlanningLocation

from ..models.schemas import Location
from .planner_poi_rules import (
    _apply_candidate_to_plan_item,
    _candidate_actual_text,
    _candidate_matches_keyword,
    _expected_hard_keyword_for_item,
    _has_valid_location,
    _is_avoided_place,
    _is_generic_place_name,
    _location_to_dict,
    _poi_to_candidate,
    _recalculate_plan_budget,
)
from .planner_quality import annotate_timeline_hard_expectations


@dataclass(frozen=True, slots=True)
class PlannerGroundingServices:
    """External service factories used by real-POI grounding."""

    get_amap_service: Callable[[], Any]
    get_place_authenticity_skill: Optional[Callable[[], Any]] = None


class PlannerGroundingRuntime:
    """Ground plans without retaining request-scoped mutable state."""

    def __init__(
        self,
        *,
        services: PlannerGroundingServices,
    ) -> None:
        self._services = services

    @staticmethod
    def lock_plan_locations_to_candidates(
        plan: dict,
        poi_candidates: dict,
    ) -> None:
        """Backfill real POI fields from an existing candidate pool."""
        all_candidates = [
            *poi_candidates.get("venues", []),
            *poi_candidates.get("restaurants", []),
        ]
        if not all_candidates:
            return

        def normalize(value: str) -> str:
            return re.sub(
                r"[\s·・\-()（）【】\[\]]",
                "",
                value or "",
            ).lower()

        for item in plan.get("timeline", []):
            if (
                not isinstance(item, dict)
                or item.get("activity_type") == "transport"
            ):
                continue
            title_key = normalize(item.get("title", ""))
            venue_key = normalize(item.get("venue_name", ""))
            best = None
            for candidate in all_candidates:
                candidate_name = normalize(candidate.get("name", ""))
                if not candidate_name:
                    continue
                if (
                    candidate_name in title_key
                    or candidate_name in venue_key
                    or title_key in candidate_name
                    or venue_key in candidate_name
                ):
                    best = candidate
                    break
            if not best:
                desired = (
                    "restaurant"
                    if item.get("activity_type") == "eat"
                    else "venue"
                )
                best = next(
                    (
                        candidate
                        for candidate in all_candidates
                        if candidate.get("category") == desired
                    ),
                    None,
                )
            if not best:
                continue
            _apply_candidate_to_plan_item(item, best)
        _recalculate_plan_budget(plan)

    @staticmethod
    def _normalize_candidate_identity(value: Any) -> str:
        """Normalize punctuation without erasing meaningful business suffixes."""

        return re.sub(
            r"[\s·・\-()（）【】\[\]]",
            "",
            str(value or ""),
        ).casefold()

    @staticmethod
    def _is_provider_grounded_candidate(
        candidate: dict,
        avoid_places: Optional[List[str]] = None,
    ) -> bool:
        """Validate provider identity independently from requirement semantics."""

        return bool(
            str(candidate.get("id") or "").strip()
            and not _is_generic_place_name(str(candidate.get("name") or ""))
            and str(candidate.get("address") or "").strip()
            and _has_valid_location(candidate.get("location"))
            and not _is_avoided_place(
                str(candidate.get("name") or ""),
                avoid_places,
            )
        )

    @classmethod
    def _context_candidate_for_item(
        cls,
        item: dict,
        poi_candidates: Optional[dict],
        avoid_places: Optional[List[str]] = None,
    ) -> Optional[dict]:
        """Resolve a plan selection against the same-call provider catalog."""

        if not isinstance(poi_candidates, dict):
            return None
        group = (
            "restaurants"
            if item.get("activity_type") == "eat"
            else "venues"
        )
        category = "restaurant" if group == "restaurants" else "venue"
        candidates = []
        for raw_candidate in poi_candidates.get(group, []) or []:
            if not isinstance(raw_candidate, dict):
                continue
            candidate = dict(raw_candidate)
            candidate.setdefault("provider", "amap")
            candidate.setdefault("category", category)
            if cls._is_provider_grounded_candidate(candidate, avoid_places):
                candidates.append(candidate)
        if not candidates:
            return None

        requested_id = str(item.get("poi_id") or "").removeprefix("amap:")
        if requested_id:
            for candidate in candidates:
                candidate_id = str(candidate.get("id") or "").removeprefix(
                    "amap:"
                )
                if candidate_id == requested_id:
                    return candidate

        identity_keys = [
            cls._normalize_candidate_identity(value)
            for value in (item.get("venue_name"), item.get("title"))
            if value and not _is_generic_place_name(str(value))
        ]
        for candidate in candidates:
            candidate_key = cls._normalize_candidate_identity(
                candidate.get("name")
            )
            if candidate_key and candidate_key in identity_keys:
                return candidate
        for candidate in candidates:
            candidate_key = cls._normalize_candidate_identity(
                candidate.get("name")
            )
            if candidate_key and any(
                len(key) >= 3
                and (candidate_key in key or key in candidate_key)
                for key in identity_keys
            ):
                return candidate
        return None

    def lock_agent_plan_to_real_pois(
        self,
        plan: dict,
        request: dict,
        parsed_intent: dict,
        *,
        poi_candidates: Optional[dict] = None,
        receipt_sink: Optional[Callable[[GroundingPlaceReceipt], None]] = None,
    ) -> None:
        """Bind every non-transport agent plan item to a real Amap POI."""
        city = request.get("city", "")
        district = request.get("district", "")
        home_location = request.get("home_location")
        avoid_places = request.get("avoid_places", []) or []
        rest_location = None
        if home_location:
            try:
                loc = _location_to_dict(home_location)
                rest_location = Location(
                    longitude=loc["longitude"],
                    latitude=loc["latitude"],
                )
            except Exception:
                rest_location = None

        lock_report = {"locked": 0, "failed": []}
        annotate_timeline_hard_expectations(plan, parsed_intent)

        for item in plan.get("timeline", []):
            if (
                not isinstance(item, dict)
                or item.get("activity_type") == "transport"
            ):
                continue
            expected_keyword = _expected_hard_keyword_for_item(
                item,
                parsed_intent,
            )
            candidate = self._context_candidate_for_item(
                item,
                poi_candidates,
                avoid_places,
            )
            from_context = candidate is not None
            if candidate is None:
                candidate = self.resolve_real_poi_for_plan_item(
                    item=item,
                    city=city,
                    district=district,
                    parsed_intent=parsed_intent,
                    rest_location=rest_location,
                    avoid_places=avoid_places,
                    receipt_sink=receipt_sink,
                )
            if not candidate:
                item["poi_lock_failed"] = True
                item["poi_grounding_status"] = "unlocked"
                item["requirement_match_status"] = "unresolved"
                item["requirement_match_evidence"] = "no_provider_candidate"
                lock_report["failed"].append(
                    item.get("title")
                    or item.get("venue_name")
                    or "未命名节点"
                )
                continue

            _apply_candidate_to_plan_item(
                item,
                candidate,
                parsed_intent.get("group_size") or request.get("group_size"),
            )
            item.pop("poi_lock_failed", None)
            item["poi_grounding_status"] = "locked"
            item["poi_grounding_source"] = (
                "same_call_candidate_catalog"
                if from_context
                else "amap_rest_grounding"
            )
            if not expected_keyword:
                item["requirement_match_status"] = "not_required"
                item["requirement_match_evidence"] = ""
            elif _candidate_matches_keyword(candidate, expected_keyword):
                item["requirement_match_status"] = "matched"
                from app.domain.capability_evidence import brand_capability_evidence
                brand = brand_capability_evidence(candidate.get("name", ""), expected_keyword)
                item["requirement_match_evidence"] = ("brand_primary_source:" + brand["source"]) if brand else "provider_fields"
            else:
                item["requirement_match_status"] = "uncertain"
                item["requirement_match_evidence"] = "provider_identity_only"
            if from_context and receipt_sink is not None:
                receipt = self._grounding_receipt(
                    candidate,
                    source="amap_context_candidate",
                )
                if receipt is not None:
                    receipt_sink(receipt)
            lock_report["locked"] += 1

        plan["poi_lock_report"] = lock_report
        _recalculate_plan_budget(plan)

    def resolve_real_poi_for_plan_item(
        self,
        item: dict,
        city: str,
        district: str,
        parsed_intent: dict,
        rest_location: Optional[Location],
        avoid_places: Optional[List[str]] = None,
        receipt_sink: Optional[Callable[[GroundingPlaceReceipt], None]] = None,
    ) -> Optional[dict]:
        """Resolve one agent-generated timeline item to a real POI."""
        current_name = item.get("venue_name") or item.get("title") or ""
        current_addr = item.get("venue_address") or ""
        expected_keyword = _expected_hard_keyword_for_item(
            item,
            parsed_intent,
        )
        identity_fallback = None
        skill_failed = False
        if (
            item.get("poi_grounding_status") == "locked"
            and item.get("poi_provider") == "amap"
            and item.get("poi_id")
            and current_name
            and current_addr
            and _has_valid_location(item.get("venue_location"))
            and not _is_generic_place_name(current_name)
            and not _is_avoided_place(current_name, avoid_places)
        ):
            current_candidate = {
                "id": item.get("poi_id", ""),
                "name": current_name,
                "address": current_addr,
                "location": _location_to_dict(
                    item.get("venue_location")
                ),
                "category": (
                    "restaurant"
                    if item.get("activity_type") == "eat"
                    else "venue"
                ),
                "type": (
                    item.get("venue_type")
                    or item.get("poi_type")
                    or ""
                ),
                "keyword": (
                    item.get("poi_keyword")
                    or item.get("source_keyword")
                    or ""
                ),
                "average_cost": (
                    item.get("reference_unit_price")
                    if item.get("price_source") == "amap_reference"
                    else None
                ),
            }
            current_candidate["provider"] = item.get("poi_provider") or "amap"
            if not expected_keyword or _candidate_matches_keyword(
                current_candidate,
                expected_keyword,
            ):
                return current_candidate
            identity_fallback = current_candidate

        keywords = self.build_agent_poi_lock_keywords(
            item,
            parsed_intent,
        )
        amap_service = self._services.get_amap_service()
        category = (
            "restaurant"
            if item.get("activity_type") == "eat"
            else "venue"
        )
        for keyword in keywords:
            for full_keyword in self.build_agent_poi_search_queries(
                keyword,
                district,
            ):
                pois = amap_service.search_poi_rest(
                    full_keyword,
                    city,
                    citylimit=bool(city),
                    offset=5,
                    location=rest_location,
                    radius=5000,
                )
                candidates = [
                    _poi_to_candidate(poi, full_keyword, category)
                    for poi in pois
                ]
                candidates = [
                    candidate
                    for candidate in candidates
                    if self._is_provider_grounded_candidate(
                        candidate,
                        avoid_places,
                    )
                ]
                if not candidates:
                    continue

                current_key = self._normalize_candidate_identity(current_name)
                exact_identity = next(
                    (
                        candidate
                        for candidate in candidates
                        if current_key
                        and not _is_generic_place_name(str(current_name))
                        and self._normalize_candidate_identity(
                            candidate.get("name")
                        ) == current_key
                    ),
                    None,
                )
                if exact_identity is not None and not expected_keyword:
                    if receipt_sink is not None:
                        receipt = self._grounding_receipt(exact_identity)
                        if receipt is not None:
                            receipt_sink(receipt)
                    return exact_identity
                if exact_identity is not None and identity_fallback is None:
                    identity_fallback = exact_identity

                if expected_keyword and not skill_failed:
                    assessed, current_failure = self._assess_candidates(
                        candidates,
                        required_keyword=expected_keyword,
                        city=city,
                        district=district,
                        rest_location=rest_location,
                        avoid_places=avoid_places,
                    )
                    if current_failure:
                        skill_failed = True
                    elif assessed:
                        selected = self.rank_agent_poi_candidates(
                            item,
                            assessed,
                            parsed_intent,
                        )
                        if receipt_sink is not None:
                            receipt = self._grounding_receipt(selected)
                            if receipt is not None:
                                receipt_sink(receipt)
                        return selected

                if expected_keyword and skill_failed:
                    matching_candidates = [
                        candidate
                        for candidate in candidates
                        if _candidate_matches_keyword(
                            candidate,
                            expected_keyword,
                        )
                    ]
                    if not matching_candidates:
                        continue
                    candidates = matching_candidates

                if not expected_keyword or skill_failed:
                    selected = self.rank_agent_poi_candidates(
                        item,
                        candidates,
                        parsed_intent,
                    )
                    if receipt_sink is not None:
                        receipt = self._grounding_receipt(selected)
                        if receipt is not None:
                            receipt_sink(receipt)
                    return selected

        if identity_fallback is not None:
            if receipt_sink is not None and not item.get("poi_id"):
                receipt = self._grounding_receipt(identity_fallback)
                if receipt is not None:
                    receipt_sink(receipt)
            return identity_fallback
        return None

    @staticmethod
    def _grounding_receipt(
        candidate: dict,
        *,
        source: str = "amap_rest_grounding",
    ) -> Optional[GroundingPlaceReceipt]:
        provider_id = str(candidate.get("id") or "").strip()
        category = str(candidate.get("category") or "").strip()
        location = _location_to_dict(candidate.get("location"))
        if (
            not provider_id
            or category not in {"venue", "restaurant"}
            or not _has_valid_location(location)
        ):
            return None
        try:
            return GroundingPlaceReceipt(
                candidate_id=(
                    provider_id
                    if provider_id.startswith("amap:")
                    else f"amap:{provider_id}"
                ),
                category=category,
                location=PlanningLocation(
                    longitude=location["longitude"],
                    latitude=location["latitude"],
                    source=CoordinateSource.PROVIDER_FACT,
                ),
                source=source,
            )
        except (TypeError, ValueError):
            return None

    def _assess_candidates(
        self,
        candidates: List[dict],
        *,
        required_keyword: str,
        city: str,
        district: str,
        rest_location: Optional[Location],
        avoid_places: Optional[List[str]],
    ) -> tuple[Optional[List[dict]], bool]:
        """Return accepted originals, or signal one compatibility fallback."""

        skill_factory = self._services.get_place_authenticity_skill
        if not candidates:
            return [], False
        if skill_factory is None:
            return None, True

        typed_candidates = [
            self._to_place_candidate(candidate)
            for candidate in candidates
        ]
        origin = None
        if rest_location is not None:
            try:
                origin = PlaceOrigin(
                    longitude=float(rest_location.longitude),
                    latitude=float(rest_location.latitude),
                )
            except (TypeError, ValueError):
                origin = None

        result = skill_factory().assess(
            PlaceEvidenceRequest(
                required_keyword=required_keyword,
                city=city,
                district=district,
                origin=origin,
                radius_m=5000,
                avoid_places=[str(value) for value in avoid_places or []],
                candidates=typed_candidates,
            )
        )
        if not result.success or result.data is None:
            return None, True

        accepted_counts = Counter(
            self._place_candidate_key(item.candidate)
            for item in result.data.accepted
        )
        accepted_originals: List[dict] = []
        for candidate, typed in zip(candidates, typed_candidates):
            key = self._place_candidate_key(typed)
            if accepted_counts[key] <= 0:
                continue
            accepted_counts[key] -= 1
            accepted_originals.append(candidate)
        return accepted_originals, False

    @staticmethod
    def _to_place_candidate(candidate: dict) -> PlaceCandidate:
        location = _location_to_dict(candidate.get("location"))
        return PlaceCandidate(
            provider=str(candidate.get("provider") or "amap"),
            provider_poi_id=str(candidate.get("id") or ""),
            name=str(candidate.get("name") or ""),
            poi_type=str(candidate.get("type") or ""),
            address=str(candidate.get("address") or ""),
            longitude=location.get("longitude", 0.0),
            latitude=location.get("latitude", 0.0),
        )

    @staticmethod
    def _place_candidate_key(candidate: PlaceCandidate) -> tuple:
        return (
            candidate.provider,
            candidate.provider_poi_id,
            candidate.name,
            candidate.poi_type,
            candidate.address,
            candidate.longitude,
            candidate.latitude,
        )

    @staticmethod
    def build_agent_poi_lock_keywords(
        item: dict,
        parsed_intent: dict,
    ) -> List[str]:
        """Build grounding search terms with explicit hard needs first."""
        activity_type = item.get("activity_type")
        hard_activity = [
            str(value)
            for value in parsed_intent.get(
                "hard_activity_keywords",
                [],
            )
            if value
        ]
        hard_food = [
            str(value)
            for value in parsed_intent.get("hard_food_keywords", [])
            if value
        ]
        expected_keyword = _expected_hard_keyword_for_item(
            item,
            parsed_intent,
        )
        venue_name = str(item.get("venue_name", "")).strip()
        title = re.sub(
            (
                r"(?:慢走散步|户外散步|休闲散步|水边散步|"
                r"散步|漫步|慢走|走一走|走走|遛弯|citywalk)$"
            ),
            "",
            str(item.get("title", "")).strip(),
            flags=re.IGNORECASE,
        ).strip()
        raw_names = [venue_name, title]
        keywords: List[str] = []
        # A specific venue name is a stronger identity hint than a behavioral
        # title such as "长青公园慢走散步".
        if venue_name and not _is_generic_place_name(venue_name):
            keywords.append(venue_name)
        if activity_type == "eat":
            if expected_keyword:
                keywords.append(expected_keyword)
            else:
                keywords.extend(hard_food)
            keywords.extend(raw_names)
            keywords.append("餐厅")
        else:
            if expected_keyword:
                keywords.append(expected_keyword)
            else:
                keywords.extend(hard_activity)
            keywords.extend(raw_names)
            keyword_context = (
                [expected_keyword]
                if expected_keyword
                else hard_activity
            ) + raw_names
            if any(
                "电影" in value
                or "影院" in value
                or "影城" in value
                for value in keyword_context
            ):
                keywords.extend(["电影院", "影城"])
            if any(
                "KTV" in value or "唱歌" in value
                for value in keyword_context
            ):
                keywords.extend(["KTV", "量贩KTV"])
            if any(
                "麻将" in value or "棋牌" in value
                for value in keyword_context
            ):
                keywords.extend(["棋牌室", "麻将馆"])
            keywords.append(
                "商场" if activity_type == "extra" else "景点"
            )

        clean: List[str] = []
        for keyword in keywords:
            keyword = re.sub(
                (
                    r"(游玩|用餐|晚餐|午餐|收尾|前往|看一场|"
                    r"看场|一起|待确认|具体)"
                ),
                "",
                keyword,
            ).strip()
            if not keyword or keyword in clean:
                continue
            clean.append(keyword)
        return clean[:5]

    @staticmethod
    def build_agent_poi_search_queries(
        keyword: str,
        district: str,
    ) -> List[str]:
        """Expand compound districts without sending separators to Amap."""
        keyword = str(keyword or "").strip()
        if not keyword:
            return []
        scopes = [
            value.strip()
            for value in re.split(r"[/、,，;；|]", district or "")
            if value.strip()
        ]
        queries: List[str] = []
        for scope in scopes:
            query = keyword if scope in keyword else f"{scope}{keyword}"
            if query not in queries:
                queries.append(query)
        if keyword not in queries:
            queries.append(keyword)
        return queries

    @staticmethod
    def rank_agent_poi_candidates(
        item: dict,
        candidates: List[dict],
        parsed_intent: dict,
    ) -> dict:
        """Rank real candidates with explicit hard needs first."""
        hard_activity = [
            str(value)
            for value in parsed_intent.get(
                "hard_activity_keywords",
                [],
            )
            if value
        ]
        hard_food = [
            str(value)
            for value in parsed_intent.get("hard_food_keywords", [])
            if value
        ]
        expected_keyword = _expected_hard_keyword_for_item(
            item,
            parsed_intent,
        )
        target_keywords = (
            [expected_keyword]
            if expected_keyword
            else (
                hard_food
                if item.get("activity_type") == "eat"
                else hard_activity
            )
        )

        def score(candidate: dict) -> int:
            text = _candidate_actual_text(candidate)
            value = 0
            for keyword in target_keywords:
                if (
                    keyword
                    and _candidate_matches_keyword(candidate, keyword)
                ):
                    value += 80
            if (
                expected_keyword
                and not _candidate_matches_keyword(
                    candidate,
                    expected_keyword,
                )
            ):
                value -= 100
            if (
                item.get("activity_type") == "eat"
                and any(
                    word in text
                    for word in [
                        "餐厅",
                        "美食",
                        "烧烤",
                        "火锅",
                        "料理",
                        "咖啡",
                    ]
                )
            ):
                value += 8
            if (
                item.get("activity_type") != "eat"
                and any(
                    word in text
                    for word in [
                        "影院",
                        "影城",
                        "电影",
                        "公园",
                        "商场",
                        "展览",
                        "景区",
                        "棋牌",
                        "麻将",
                        "KTV",
                        "量贩",
                    ]
                )
            ):
                value += 8
            if any(
                word in text
                for word in ["停车场", "卫生间", "公司", "银行", "住宅"]
            ):
                value -= 20
            return value

        return sorted(candidates, key=score, reverse=True)[0]

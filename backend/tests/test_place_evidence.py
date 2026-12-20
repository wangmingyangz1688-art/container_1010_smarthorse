import unittest

from pydantic import ValidationError

from app.domain.place_evidence import (
    ADDRESS_PRESENT,
    AVOIDED_PLACE,
    CITY_SCOPE_MATCHED,
    COORDINATES_VALID,
    DUPLICATE_PROVIDER_RECORD,
    GENERIC_NAME,
    INVALID_COORDINATES,
    KEYWORD_MISMATCH,
    MISSING_ADDRESS,
    MISSING_PROVIDER_ID,
    OUTSIDE_RADIUS,
    REQUIRED_KEYWORD_MATCHED,
    WITHIN_RADIUS,
    PlaceCandidate,
    PlaceEvidenceRequest,
    PlaceOrigin,
    assess_place_candidates,
    is_avoided_place_name,
    is_specific_place_name,
    place_fields_match_keyword,
)


def _candidate(**overrides):
    values = {
        "provider": "amap",
        "provider_poi_id": "poi-1",
        "name": "朝阳大悦城金逸影城",
        "poi_type": "电影院",
        "address": "北京市朝阳区朝阳北路101号",
        "longitude": 116.517,
        "latitude": 39.924,
    }
    values.update(overrides)
    return PlaceCandidate(**values)


def _request(candidates, **overrides):
    values = {
        "required_keyword": "电影院",
        "city": "北京",
        "district": "朝阳区",
        "candidates": candidates,
    }
    values.update(overrides)
    return PlaceEvidenceRequest(**values)


class PlaceEvidenceTests(unittest.TestCase):
    def test_accepts_complete_provider_record_with_explainable_evidence(self):
        result = assess_place_candidates(_request([_candidate()]))

        self.assertEqual(result.policy_version, "place-evidence-v1")
        self.assertEqual(result.total_count, 1)
        self.assertEqual(result.accepted_count, 1)
        self.assertEqual(result.rejected, [])
        assessment = result.accepted[0]
        self.assertTrue(assessment.accepted)
        self.assertEqual(assessment.reason_codes, [])
        self.assertIn(ADDRESS_PRESENT, assessment.evidence_codes)
        self.assertIn(COORDINATES_VALID, assessment.evidence_codes)
        self.assertIn(REQUIRED_KEYWORD_MATCHED, assessment.evidence_codes)
        self.assertIn(CITY_SCOPE_MATCHED, assessment.evidence_codes)

    def test_rejects_missing_identity_generic_name_address_and_coordinates(self):
        result = assess_place_candidates(
            _request(
                [
                    _candidate(
                        provider_poi_id="",
                        name="附近电影院",
                        address="",
                        longitude=0,
                        latitude=0,
                    )
                ]
            )
        )

        self.assertEqual(result.accepted_count, 0)
        self.assertEqual(
            result.rejected[0].reason_codes,
            [
                MISSING_PROVIDER_ID,
                GENERIC_NAME,
                MISSING_ADDRESS,
                INVALID_COORDINATES,
            ],
        )

    def test_keyword_is_matched_against_actual_provider_fields(self):
        result = assess_place_candidates(
            _request(
                [
                    _candidate(
                        name="朝阳大悦城购物中心",
                        poi_type="购物服务",
                    )
                ]
            )
        )

        self.assertIn(KEYWORD_MISMATCH, result.rejected[0].reason_codes)

    def test_keyword_aliases_accept_real_domain_type(self):
        result = assess_place_candidates(
            _request(
                [
                    _candidate(
                        name="星光量贩",
                        poi_type="K歌娱乐场所",
                    )
                ],
                required_keyword="KTV",
            )
        )

        self.assertEqual(result.accepted_count, 1)

    def test_public_rules_cover_legacy_aliases_and_short_real_names(self):
        self.assertTrue(is_specific_place_name("百老汇"))
        self.assertTrue(
            place_fields_match_keyword(
                name="星光麻将馆",
                poi_type="休闲娱乐",
                address="北京市朝阳区测试路",
                required_keyword="打麻将",
            )
        )
        self.assertTrue(
            place_fields_match_keyword(
                name="月色清吧",
                poi_type="酒吧",
                address="北京市朝阳区测试路",
                required_keyword="喝酒",
            )
        )

    def test_gallery_family_aliases_match_real_art_museum_fields(self):
        for requirement in ("博物馆", "展览馆", "美术馆", "艺术馆"):
            with self.subTest(requirement=requirement):
                self.assertTrue(
                    place_fields_match_keyword(
                        name="江苏省工艺美术馆",
                        poi_type="科教文化服务;美术馆",
                        address="南京市江宁区天元西路199号",
                        required_keyword=requirement,
                    )
                )

    def test_avoid_rule_recognizes_equivalent_business_suffixes(self):
        self.assertTrue(
            is_avoided_place_name(
                "星光棋牌室",
                ["星光麻将馆"],
            )
        )

    def test_avoid_list_uses_normalized_name_matching(self):
        result = assess_place_candidates(
            _request(
                [_candidate(name="朝阳·大悦城（金逸影城）")],
                avoid_places=["朝阳大悦城金逸影城"],
            )
        )

        self.assertIn(AVOIDED_PLACE, result.rejected[0].reason_codes)

    def test_origin_adds_distance_and_enforces_radius(self):
        near = _candidate(provider_poi_id="near")
        far = _candidate(
            provider_poi_id="far",
            name="顺义华联影城",
            address="北京市顺义区新顺南大街",
            longitude=116.65,
            latitude=40.13,
        )
        result = assess_place_candidates(
            _request(
                [near, far],
                origin=PlaceOrigin(longitude=116.516, latitude=39.923),
                radius_m=5000,
            )
        )

        self.assertEqual(
            [item.candidate.provider_poi_id for item in result.accepted],
            ["near"],
        )
        self.assertIn(WITHIN_RADIUS, result.accepted[0].evidence_codes)
        self.assertIsNotNone(result.accepted[0].distance_m)
        self.assertIn(OUTSIDE_RADIUS, result.rejected[0].reason_codes)

    def test_duplicate_provider_record_rejects_only_later_occurrence(self):
        first = _candidate()
        second = _candidate(name="朝阳大悦城金逸影城二号厅")
        result = assess_place_candidates(_request([first, second]))

        self.assertEqual(result.accepted_count, 1)
        self.assertEqual(result.accepted[0].candidate.name, first.name)
        self.assertIn(
            DUPLICATE_PROVIDER_RECORD,
            result.rejected[0].reason_codes,
        )

    def test_missing_scope_text_is_not_overclaimed_as_rejection(self):
        result = assess_place_candidates(
            _request(
                [_candidate(address="朝阳北路101号")],
            )
        )

        self.assertEqual(result.accepted_count, 1)
        self.assertNotIn(CITY_SCOPE_MATCHED, result.accepted[0].evidence_codes)

    def test_request_contract_limits_origin_radius_candidates_and_extra_fields(self):
        with self.assertRaises(ValidationError):
            PlaceOrigin(longitude=0, latitude=0)
        PlaceOrigin(longitude=0, latitude=39.9)
        for longitude, latitude in (
            (181, 39.9),
            (116.4, 91),
            (float("nan"), 39.9),
        ):
            with self.subTest(longitude=longitude, latitude=latitude):
                with self.assertRaises(ValidationError):
                    PlaceOrigin(longitude=longitude, latitude=latitude)
        with self.assertRaises(ValidationError):
            _request([_candidate()], radius_m=99)
        with self.assertRaises(ValidationError):
            _request(
                [
                    _candidate(provider_poi_id=str(index))
                    for index in range(21)
                ]
            )
        with self.assertRaises(ValidationError):
            PlaceCandidate(
                provider="amap",
                provider_poi_id="poi",
                name="name",
                address="address",
                longitude=116.4,
                latitude=39.9,
                secret="not-allowed",
            )


if __name__ == "__main__":
    unittest.main()

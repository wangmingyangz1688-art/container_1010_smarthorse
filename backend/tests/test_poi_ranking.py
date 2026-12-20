import unittest

from app.domain.poi_ranking import (
    POIRankingContext,
    POI_RANKING_POLICY_VERSION,
    rank_poi_candidates,
)
from app.models.schemas import Location, POIInfo
from app.services.poi_evidence_capture import (
    AgentPOIEvidenceCollector,
    bind_poi_evidence_capture,
    capture_agent_poi_response,
)


def _poi(
    poi_id: str,
    name: str,
    poi_type: str,
    typecode: str,
    *,
    longitude: float = 118.80,
    latitude: float = 32.00,
    district: str = "玄武区",
    address: str = "测试路1号",
    rating: str | None = None,
    business_area: str | None = None,
    tel: str | None = None,
) -> POIInfo:
    return POIInfo(
        id=poi_id,
        name=name,
        type=poi_type,
        typecode=typecode,
        address=address,
        location=Location(longitude=longitude, latitude=latitude),
        city="南京市",
        district=district,
        rating=rating,
        business_area=business_area,
        tel=tel,
    )


class POIRankingTests(unittest.TestCase):
    def test_cinema_relevance_overrides_provider_order(self):
        candidates = (
            _poi(
                "parking",
                "江宁万达广场停车场",
                "交通设施服务;停车场",
                "150900",
            ),
            _poi(
                "cinema",
                "万达影城(江宁万达广场店)",
                "体育休闲服务;影剧院;电影院",
                "080601",
            ),
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="电影院",
                city="南京",
            ),
        )

        self.assertEqual(selected[0].id, "cinema")
        self.assertGreater(decisions[0].relevance_score, 45)
        self.assertEqual(decisions[0].provider_rank, 2)

    def test_foot_massage_alias_and_taxonomy_beat_weak_water_club(self):
        candidates = (
            _poi(
                "water-club",
                "海韵之星邮轮水会",
                "生活服务;洗浴推拿场所;洗浴推拿场所",
                "071400",
            ),
            _poi(
                "foot-massage",
                "月宫足道",
                "生活服务;洗浴推拿场所;洗浴推拿场所",
                "071400",
            ),
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="足疗按摩",
                city="南京",
            ),
        )

        self.assertEqual(selected[0].id, "foot-massage")
        self.assertEqual(decisions[0].name_score, 25)
        self.assertEqual(decisions[0].typecode_score, 20)
        self.assertEqual(decisions[0].agreement_score, 5)

    def test_climbing_evidence_beats_generic_scenic_area(self):
        candidates = (
            _poi(
                "zhongshan",
                "钟山风景名胜区",
                "风景名胜;风景名胜;国家级景点",
                "110202",
            ),
            _poi(
                "laoshan",
                "老山国家森林公园",
                "风景名胜;公园广场;森林公园",
                "110200",
            ),
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="爬山",
                city="南京",
            ),
        )

        self.assertEqual(selected[0].id, "laoshan")
        self.assertGreater(
            decisions[0].relevance_score,
            decisions[1].relevance_score,
        )

    def test_negative_commercial_intent_penalizes_equipment_store(self):
        candidates = (
            _poi(
                "equipment",
                "山野登山用品店",
                "购物服务;体育用品店",
                "060400",
            ),
            _poi(
                "trail",
                "紫金山登山步道",
                "风景名胜;风景名胜",
                "110200",
            ),
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="爬山",
                city="南京",
            ),
        )

        self.assertEqual(selected[0].id, "trail")
        equipment = next(
            item for item in decisions if item.provider_poi_id == "equipment"
        )
        self.assertTrue(
            any(
                value.startswith("negative_term:")
                for value in equipment.penalties
            )
        )

    def test_district_distance_and_quality_are_independent_features(self):
        candidates = (
            _poi(
                "far",
                "远方影城",
                "体育休闲服务;影剧院;电影院",
                "080601",
                longitude=119.20,
                latitude=32.00,
                district="栖霞区",
            ),
            _poi(
                "near",
                "万达影城",
                "体育休闲服务;影剧院;电影院",
                "080601",
                longitude=118.801,
                latitude=32.001,
                district="玄武区",
                rating="4.8",
                business_area="新街口",
                tel="025-12345678",
            ),
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="电影院",
                city="南京",
                district="玄武区",
                origin_longitude=118.80,
                origin_latitude=32.00,
            ),
        )

        self.assertEqual(selected[0].id, "near")
        self.assertEqual(decisions[0].district_score, 10)
        self.assertEqual(decisions[0].distance_score, 15)
        self.assertEqual(decisions[0].quality_score, 10)

    def test_top_eight_selected_while_all_feature_rows_are_retained(self):
        candidates = tuple(
            _poi(
                f"cinema-{index}",
                f"测试影城{index}",
                "体育休闲服务;影剧院;电影院",
                "080601",
            )
            for index in range(20)
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="电影院",
                city="南京",
            ),
        )

        self.assertEqual(len(selected), 8)
        self.assertEqual(len(decisions), 20)
        self.assertEqual(sum(item.selected for item in decisions), 8)

    def test_invalid_identity_or_coordinates_are_not_selected(self):
        candidates = (
            _poi(
                "",
                "无编号影城",
                "体育休闲服务;影剧院;电影院",
                "080601",
            ),
            _poi(
                "invalid-location",
                "无坐标影城",
                "体育休闲服务;影剧院;电影院",
                "080601",
                longitude=0,
                latitude=0,
            ),
            _poi(
                "valid",
                "有效影城",
                "体育休闲服务;影剧院;电影院",
                "080601",
            ),
        )

        selected, decisions = rank_poi_candidates(
            candidates,
            POIRankingContext(
                category="venue",
                expected_keyword="电影院",
                city="南京",
            ),
        )

        self.assertEqual([item.id for item in selected], ["valid"])
        self.assertEqual(sum(not item.eligible for item in decisions), 2)

    def test_capture_applies_ranking_and_keeps_model_ready_rows(self):
        collector = AgentPOIEvidenceCollector()
        candidates = tuple(
            _poi(
                f"cinema-{index}",
                f"测试影城{index}",
                "体育休闲服务;影剧院;电影院",
                "080601",
            )
            for index in range(12)
        )
        context = POIRankingContext(
            category="venue",
            expected_keyword="电影院",
            keyword_source="hard_requirement",
            search_query="江宁区电影院",
            city="南京",
            district="江宁区",
        )

        with bind_poi_evidence_capture(
            collector,
            category="venue",
            ranking_context=context,
        ):
            capture_agent_poi_response(
                keyword="江宁区电影院",
                parsed=True,
                pois=candidates,
            )

        record = collector.snapshot()[0]
        self.assertEqual(len(record.pois), 8)
        self.assertEqual(len(record.ranking_decisions), 12)
        self.assertEqual(record.ranking_context, context)
        self.assertEqual(POI_RANKING_POLICY_VERSION, "poi-rule-ranker-v1")


if __name__ == "__main__":
    unittest.main()

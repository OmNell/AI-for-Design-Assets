"""带颜色别名的主色在候选、核验与离线排除时使用同一标准。"""
import pytest

from app.schemas.search import Requirement
from app.services.search.evidence import conflict, direct_check, evidence, exact, proof
from app.services.search.plan import literal_groups
from app.services.search.scoring import Candidate


@pytest.mark.parametrize(("value", "family", "shade", "other"), [
    ("深蓝色（品牌蓝）", "蓝色", "深蓝色", "浅蓝色"),
    ("白色、深蓝 ( 品牌蓝 )", "蓝", "深蓝", "天蓝"),
    ("蓝色（深蓝）", "蓝色", "深蓝", "浅蓝"),
    ("酒红色（宝石红）/金色", "红色", "酒红", "浅红"),
    ("墨绿色(松石绿)", "绿色", "墨绿", "浅绿"),
])
def test_color_family_accepts_annotated_shade_without_broadening_specific_requests(value, family, shade, other):
    for match in (family, shade):
        assert exact("color", match, value)
        rule = Requirement(id=1, field="color", span=match)
        assert not conflict(rule, {"color": value}, False)
        assert conflict(rule, {"color": value}, True)
    assert not exact("color", other, value)
    assert conflict(Requirement(id=1, field="color", span=other), {"color": value}, False)


@pytest.mark.parametrize("value", [
    "蓝绿色（孔雀绿）", "非蓝色（品牌蓝）", "蓝色（非主色）", "蓝色（仅包装）",
    "白色（背景蓝色）", "白色（图案为红色、蓝色、黑色）", "深蓝色（白色）", "蓝色（品牌蓝", "浅蓝（深蓝）",
])
def test_unclear_color_cannot_establish_presence_or_absence(value):
    assert not exact("color", "蓝色", value)
    rows = [[0, "kind", "单品"], [0, "category", "旅行背包"], [0, "color", value]]
    for query in ("蓝色的背包", "背包不要蓝色"):
        assert direct_check(1, rows, literal_groups(query, set())).decision == "unknown"


def test_packaging_color_does_not_hide_an_independent_product_color():
    value = "红色（仅包装）、深蓝色（经典蓝）"
    assert exact("color", "蓝色", value)
    assert not exact("color", "红色", value)
    assert not conflict(Requirement(id=1, field="color", span="红色"), {"color": value}, False)


def test_offline_verification_preserves_label_and_separates_product_from_color():
    tags = {"category": "运动毛巾、浴巾", "color": "深蓝色（品牌蓝）"}
    candidate = Candidate(1, "样品", "", tags, {})
    rows = evidence(candidate, "item", str)
    group, = literal_groups("蓝色的毛巾", set())
    check = direct_check(1, rows, [group])
    assert check.decision == "pass"
    assert "主色「深蓝色（品牌蓝）」" in proof(check, group, rows)
    assert direct_check(1, rows, literal_groups("毛巾不要红色", set())).decision == "pass"
    for query in ("蓝色的水杯", "浅蓝色的毛巾", "红色的毛巾", "毛巾不要蓝色"):
        assert direct_check(1, rows, literal_groups(query, set())).decision == "unknown"
